import csv
import io
import json

import pytest
import yaml

from codeveil.cli import main


def test_cli_scan_and_restore(tmp_path, capfd):
    base = tmp_path.resolve()
    home = base / "private"
    original = base / "Fictional"
    original.mkdir()
    (original / "sample.c").write_bytes(
        b'#include "FictCo/api.h"\n#define FICT_MACRO 1\n'
        b'// FictCo\nconst char *fictCoName = "FictCo";\n'
        b'int FictCo_value = FICT_MACRO;\nint broken( {\n'
    )
    (base / "exchange").mkdir()
    (base / "restored").mkdir()
    prefix = ["--config-dir", str(home)]
    assert main([*prefix, "init"]) == 0
    (home / "codeveil.yaml").write_text(
        yaml.safe_dump({"original": str(original), "allow": ["sample.c"]}), encoding="utf-8"
    )
    (home / "dictionary.yaml").write_bytes(b"FictCo: VeilCo\n")
    assert main([*prefix, "scan"]) == 0
    report = json.loads(capfd.readouterr().out)
    candidates = {(row["category"], row["value"]): row for row in report["candidates"]}
    assert ("include_path", '"FictCo/api.h"') in candidates
    assert candidates["macro", "FICT_MACRO"]["frequency"] == 2
    assert ("identifier_part", "Name") in candidates
    assert ("comment", "// FictCo") in candidates
    assert ("string_literal", '"FictCo"') in candidates
    assert ("preprocessor", "#define") in candidates
    assert report["diagnostics"][0]["line"] == 6
    assert main([*prefix, "scan", "--format", "csv"]) == 0
    rows = list(csv.DictReader(io.StringIO(capfd.readouterr().out)))
    assert any(row["category"] == "parse_error" for row in rows)

    assert main([*prefix, "export", str(base / "exchange")]) == 0
    edited = base / "exchange" / "Fictional"
    with (edited / "sample.c").open("ab") as handle:
        handle.write(b"// VeilCo edit\n")
    assert main([*prefix, "restore", str(edited), str(base / "restored")]) == 0
    restored = base / "restored" / "Fictional"
    capfd.readouterr()
    assert main([*prefix, "diff", str(restored)]) == 0
    assert "+// FictCo edit" in capfd.readouterr().out
    assert main([*prefix, "apply", str(restored)]) == 0
    assert (original / "sample.c").read_bytes().endswith(b"// FictCo edit\n")


def test_multiline_comments_cross_file_macros_and_optional_text(tmp_path, capfd):
    base = tmp_path.resolve()
    source = base / "code"
    source.mkdir()
    home = base / "private"
    args = ["--config-dir", str(home)]
    assert main([*args, "init"]) == 0
    (home / "codeveil.yaml").write_text(
        yaml.safe_dump({"original": str(source), "allow": ["**/*"]}), encoding="utf-8"
    )
    (source / "headers.h").write_bytes(b"#define COMPANY_MACRO 42\n")
    (source / "source.c").write_bytes(
        "/* 架空社\r\n  AlphaName */\nint value = COMPANY_MACRO;\n".encode("utf-8")
    )
    (source / "+Makefile").write_bytes(b"buildName = demo\n")
    assert main([*args, "scan", "--text"]) == 0
    report = json.loads(capfd.readouterr().out)
    entries = {(row["category"], row["value"]): row for row in report["candidates"]}
    assert entries["comment_part", "Name"]["locations"] == [
        {"path": "source.c", "line": 2, "column": 8},
    ]
    assert entries["macro", "COMPANY_MACRO"]["frequency"] == 2
    assert entries["text", "Name"]["locations"][0]["column"] == 6
    assert main([*args, "scan", "--format", "csv"]) == 0
    rows = list(csv.DictReader(io.StringIO(capfd.readouterr().out)))
    assert any(row["value"] == "'+Makefile" and row["path"] == "'+Makefile" for row in rows)


@pytest.mark.parametrize(("flags", "preserve", "after", "estimate", "warns"), [
    ({"content": True}, [], "VeilCo/VeilCo.h", "FictCo/FictCo.h", True),
    ({"content": False, "file_names": True}, [], "FictCo/FictCo.h", "FictCo/VeilCo.h", True),
    ({"file_names": True}, ["source.c"], "FictCo/FictCo.h", "FictCo/VeilCo.h", True),
    ({"directory_names": True}, [], "VeilCo/VeilCo.h", "VeilCo/FictCo.h", True),
    ({"directory_names": True, "file_names": True}, [], "VeilCo/VeilCo.h", "VeilCo/VeilCo.h", False),
])
def test_include_warning_reports_actual_reference_and_path_estimate(
    tmp_path, capfd, flags, preserve, after, estimate, warns
):
    base = tmp_path.resolve()
    source = base / "code"
    source.mkdir()
    home = base / "private"
    exchange = base / "exchange"
    exchange.mkdir()
    args = ["--config-dir", str(home)]
    assert main([*args, "init"]) == 0
    config = {
        "original": str(source), "allow": ["**/*.c"], "transform": flags,
        "preserve": preserve, "approved_residuals": {"content:source.c": ["FictCo"]},
    }
    (home / "codeveil.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    (home / "dictionary.yaml").write_bytes(b"FictCo: VeilCo\n")
    (source / "source.c").write_bytes(b'// comment\n#include "FictCo/FictCo.h"\n')
    assert main([*args, "export", str(exchange)]) == 0
    diagnostic = capfd.readouterr().err
    assert bool(diagnostic) == warns
    if warns:
        assert "source.c:2: include path" in diagnostic
        assert f"""'"FictCo/FictCo.h"' -> '"{after}"'""" in diagnostic
        assert f"""estimated path: '"{estimate}"'""" in diagnostic
        assert "name" in diagnostic
