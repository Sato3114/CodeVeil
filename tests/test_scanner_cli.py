import csv
import io
import json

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
