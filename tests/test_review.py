import json

import pytest
import yaml

from codeveil.cli import main
from codeveil.config import Config
from codeveil.dictionary import CodeVeilError
from codeveil.review import find_matches
from codeveil.verifier import SESSION_MARKER


def decision(term, token, action, **scope):
    return {"location": "content:sample.c", "term": term, "token": token, "action": action, **scope}


def settings(home, **changes):
    path = home / "codeveil.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    path.write_text(yaml.safe_dump({**data, **changes}), encoding="utf-8")


def test_review_and_export_word_matches(tmp_path, capsys):
    base = tmp_path.resolve()
    home = base / "private"
    original = base / "Demo"
    exchange = base / "exchange"
    restored = base / "restored"
    for folder in (original, exchange, restored):
        folder.mkdir()
    args = ["--config-dir", str(home)]
    assert main([*args, "init"]) == 0
    (home / "dictionary.yaml").write_text("NEC: Zeta\n", encoding="utf-8")
    settings(home, original=str(original), allow=["**/*.c"])
    data = b"NEC NEC_DEVICE getNECStatus\r\nCONNECT CONNECT GETNECSTATUS\nnec NecDevice\n"
    (original / "sample.c").write_bytes(data)
    assert main([*args, "review"]) == 0
    report = capsys.readouterr().out
    assert "automatic content:sample.c:1:1 (1): 'NEC' in 'NEC'" in report
    assert "automatic content:sample.c:1:5 (1): 'NEC' in 'NEC_DEVICE'" in report
    assert "automatic content:sample.c:1:19 (1): 'NEC' in 'getNECStatus'" in report
    assert "pending content:sample.c:2:4 (2): 'NEC' in 'CONNECT'" in report
    assert "(case variant 'nec')" in report and "(case variant 'Nec')" in report
    assert main([*args, "export", str(exchange)]) == 1
    assert "Review required" in capsys.readouterr().err
    assert not list(exchange.iterdir())
    assert not (home / "state.json").exists()

    assert main([*args, "review", "--details"]) == 0
    report = capsys.readouterr().out
    entries = [json.loads(line.split("- ", 1)[1]) for line in report.splitlines()
               if line.startswith("  - ")]
    assert any(row.get("context") == "CONNECT CONNECT GETNECSTATUS" for row in entries)
    settings(home, reviewed_matches=[
        decision("NEC", "CONNECT", "keep"),
        decision("NEC", "GETNECSTATUS", "replace"),
        decision("NEC", "nec", "keep", spelling="nec"),
        decision("NEC", "NecDevice", "keep", spelling="Nec"),
    ])
    assert main([*args, "export", str(exchange)]) == 0
    assert "automatic" in capsys.readouterr().err
    exported = exchange / original.name
    assert {p.name for p in exported.iterdir()} == {"sample.c", SESSION_MARKER}
    rendered = b"Zeta Zeta_DEVICE getZetaStatus\r\nCONNECT CONNECT GETZetaSTATUS\nnec NecDevice\n"
    assert (exported / "sample.c").read_bytes() == rendered
    (exported / "added.c").write_bytes(b"ZetaNew\n")
    assert main([*args, "restore", str(exported), str(restored)]) == 0
    assert (restored / original.name / "sample.c").read_bytes() == data
    assert (restored / original.name / "added.c").read_bytes() == b"NECNew\n"


def test_review_context_and_path_scope(tmp_path, capsys):
    base = tmp_path.resolve()
    home = base / "private"
    original = base / "NEC_Project"
    exchange = base / "exchange"
    restored = base / "restored"
    for folder in (original / "NEC_dir", exchange, restored):
        folder.mkdir(parents=True)
    args = ["--config-dir", str(home)]
    assert main([*args, "init"]) == 0
    (home / "dictionary.yaml").write_text("NEC: Zeta\n", encoding="utf-8")
    settings(home, original=str(original), allow=["**/*.c"], transform={
        "root_name": True, "directory_names": True, "file_names": True,
    }, reviewed_matches=[
        {"location": "path:NEC_dir/CONNECT.c", "term": "NEC", "token": "CONNECT", "action": "keep"},
        {"location": "content:NEC_dir/CONNECT.c", "term": "NEC", "token": "CONNECT",
         "context": "// CONNECT networking", "action": "keep"},
        {"location": "content:NEC_dir/CONNECT.c", "term": "NEC", "token": "CONNECT",
         "context": "// CONNECT customer", "action": "replace"},
    ])
    data = b"// CONNECT networking\n// CONNECT customer\n"
    (original / "NEC_dir" / "CONNECT.c").write_bytes(data)
    assert main([*args, "export", str(exchange)]) == 0
    exported = exchange / "Zeta_Project"
    assert (exported / "Zeta_dir" / "CONNECT.c").read_bytes() == b"// CONNECT networking\n// CONZetaT customer\n"
    assert main([*args, "restore", str(exported), str(restored)]) == 0
    assert (restored / "NEC_Project" / "NEC_dir" / "CONNECT.c").read_bytes() == data

    (original / "NEC_dir" / "CONNECT.c").write_bytes(data + b"// CONNECT new\n")
    assert main([*args, "review"]) == 0
    assert "pending content:NEC_dir/CONNECT.c:3:7" in capsys.readouterr().out


def test_case_review_in_preserved_content_and_validation(tmp_path, capsys):
    base = tmp_path.resolve()
    home = base / "private"
    original = base / "Demo"
    original.mkdir()
    (original / "sample.c").write_bytes(b"nec\n")
    args = ["--config-dir", str(home)]
    assert main([*args, "init"]) == 0
    (home / "dictionary.yaml").write_text("NEC: Zeta\n", encoding="utf-8")
    settings(home, original=str(original), allow=["sample.c"], preserve=["sample.c"])
    assert main([*args, "review"]) == 0
    assert "(case variant 'nec')" in capsys.readouterr().out
    settings(home, reviewed_matches=[decision("NEC", "nec", "replace", spelling="nec")])
    with pytest.raises(CodeVeilError, match="exact spelling"):
        Config.load(home)
    settings(home, reviewed_matches=[], preserve=[])
    (home / "dictionary.yaml").write_text("NEC: Zeta\nnec: Tau\n", encoding="utf-8")
    assert main([*args, "review"]) == 0
    report = capsys.readouterr().out
    assert "automatic" in report and "case variant" not in report


def test_unicode_case_folding_preserves_spelling_and_boundaries():
    assert list(find_matches("Straße STRASSE", {"Straße": "Name"})) == [
        (0, 6, "Straße", "Straße"), (7, 14, "Straße", "STRASSE"),
    ]
    assert list(find_matches("ß", {"s": "Name"})) == []


@pytest.mark.parametrize("encoding", ["utf-8-sig", "cp932"])
def test_word_mode_preserves_encoding_and_detects_new_residual(tmp_path, capsys, encoding):
    base = tmp_path.resolve()
    home, original = base / "private", base / "Demo"
    exchange, restored = base / "exchange", base / "restored"
    for path in (original, exchange, restored):
        path.mkdir()
    args = ["--config-dir", str(home)]
    assert main([*args, "init"]) == 0
    settings(home, original=str(original), allow=["sample.c"], encoding=encoding)
    dictionary = home / "dictionary.yaml"
    dictionary.write_text("NEC: XYW\nC_XY: Foo\n", encoding="utf-8")
    source = original / "sample.c"
    source.write_bytes("架空 C_NEC\r\n".encode(encoding))
    assert main([*args, "export", str(exchange)]) == 1
    assert "Unapproved original term remains" in capsys.readouterr().err
    assert not list(exchange.iterdir())

    dictionary.write_text("NEC: XYW\n", encoding="utf-8")
    assert main([*args, "export", str(exchange)]) == 0
    exported = exchange / original.name
    assert (exported / "sample.c").read_bytes() == "架空 C_XYW\r\n".encode(encoding)
    assert main([*args, "restore", str(exported), str(restored)]) == 0
    assert (restored / original.name / "sample.c").read_bytes() == source.read_bytes()
