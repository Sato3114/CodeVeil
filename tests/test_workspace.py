import os

import pytest
import yaml

from codeveil.config import Config
from codeveil.dictionary import CodeVeilError
from codeveil.workspace import apply, diff, export, init, restore


@pytest.fixture
def project(tmp_path):
    base = tmp_path.resolve()
    source = base / "FictCo"
    (source / "FictCoSrc").mkdir(parents=True)
    (source / ".git").mkdir()
    (source / ".git" / "config").write_bytes(b"private VCS metadata")
    (source / "FictCoSrc" / "FictCo.c").write_bytes(b"int FictCo;\r\n")
    (source / "delete.c").write_bytes(b"int remove_me;\n")
    (source / "out.txt").write_bytes(b"untouched")
    for name in ("exchange", "restored"):
        (base / name).mkdir()
    home = base / "private"
    init(home)
    (home / "dictionary.yaml").write_bytes(b"FictCo: VeilCo\n")
    settings = {
        "original": str(source),
        "allow": ["FictCoSrc/FictCo.c", "delete.c"],
        "transform": {"root_name": True, "directory_names": True, "file_names": True},
    }
    (home / "codeveil.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    return base, source, home


def test_full_edit_cycle(project):
    base, source, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    assert edited.name == "VeilCo"
    assert not (edited / ".git").exists()
    assert not (edited / "out.txt").exists()
    assert not (edited / "dictionary.yaml").exists()
    path = edited / "VeilCoSrc" / "VeilCo.c"
    assert path.read_bytes() == b"int VeilCo;\r\n"
    path.rename(path.with_name("VeilCoNew.c"))
    path.with_name("VeilCoNew.c").write_bytes(b"int VeilCo = 1;\r\n")
    (edited / "delete.c").unlink()
    (edited / "added.c").write_bytes(b"int VeilCo_added;\n")
    with pytest.raises(CodeVeilError, match="--include"):
        restore(config, edited, base / "restored")
    restored = restore(config, edited, base / "restored",
                       include=["VeilCoSrc/VeilCoNew.c", "added.c"])
    assert "+int FictCo = 1;\r\n" in "".join(diff(config, restored))
    assert (source / "delete.c").exists()
    apply(config, restored)
    assert (source / "FictCoSrc" / "FictCoNew.c").read_bytes() == b"int FictCo = 1;\r\n"
    assert (source / "added.c").read_bytes() == b"int FictCo_added;\n"
    assert not (source / "delete.c").exists()
    assert (source / ".git" / "config").read_bytes() == b"private VCS metadata"
    assert (source / "out.txt").read_bytes() == b"untouched"


def test_unedited_bytes_and_stale_original(project):
    base, source, home = project
    original = source / "FictCoSrc" / "FictCo.c"
    original.write_bytes("// 架空\r\nint FictCo;\r\n".encode("cp932"))
    config = Config.load(home)
    edited = export(config, base / "exchange")
    restored = restore(config, edited, base / "restored")
    assert (restored / "FictCoSrc" / "FictCo.c").read_bytes() == original.read_bytes()
    assert not list(diff(config, restored))
    (source / "out.txt").write_bytes(b"changed independently")
    with pytest.raises(CodeVeilError, match="Original tree changed"):
        apply(config, restored)
    assert (source / "out.txt").read_bytes() == b"changed independently"


def test_preserve_residual_requires_explicit_approval(project):
    base, _, home = project
    path = home / "codeveil.yaml"
    settings = yaml.safe_load(path.read_text(encoding="utf-8"))
    settings["preserve"] = ["FictCoSrc/FictCo.c"]
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    with pytest.raises(CodeVeilError, match="Unapproved original"):
        export(Config.load(home), base / "exchange")
    assert not list((base / "exchange").iterdir())
    settings["approved_residuals"] = {"content:VeilCoSrc/VeilCo.c": ["FictCo"]}
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    edited = export(Config.load(home), base / "exchange")
    assert (edited / "VeilCoSrc" / "VeilCo.c").read_bytes() == b"int FictCo;\r\n"


@pytest.mark.parametrize("name", ["../escape.c", "C:escape.c", "NUL.c", ".svn/entries",
                                  "bad\\name.c"])
def test_unsafe_include(project, name):
    base, _, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    with pytest.raises(CodeVeilError):
        restore(config, edited, base / "restored", include=[name])


def test_symlink_rejected(project):
    base, source, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    try:
        os.symlink(source / "out.txt", edited / "link.txt")
    except OSError as error:
        pytest.skip(f"Symlinks unavailable: {error}")
    with pytest.raises(CodeVeilError, match="Link or reparse point"):
        restore(config, edited, base / "restored")


def test_portable_collisions():
    from codeveil.verifier import check_layout

    for paths in (["É/a.c", "e\u0301/b.c"], ["DIR/a.c", "dir/b.c"], ["dir", "dir/b.c"]):
        with pytest.raises(CodeVeilError, match="collision"):
            check_layout(paths)


def test_apply_directory_case_rename(project):
    base, source, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    directory = edited / "VeilCoSrc"
    # Use an intermediate name on case-insensitive filesystems.
    directory.rename(edited / "intermediate")
    (edited / "intermediate").rename(edited / "VeilCosrc")
    restored = restore(config, edited, base / "restored", include=["VeilCosrc/VeilCo.c"])
    apply(config, restored)
    assert "FictCosrc" in {path.name for path in source.iterdir()}
    assert "FictCoSrc" not in {path.name for path in source.iterdir()}


def test_apply_rolls_back_failed_swap(project, monkeypatch):
    from pathlib import Path

    base, source, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    (edited / "delete.c").write_bytes(b"int edited;\n")
    restored = restore(config, edited, base / "restored")
    rename = Path.rename

    def fail_stage(path, target):
        if path.name == "stage":
            raise PermissionError("simulated rename failure")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", fail_stage)
    with pytest.raises(PermissionError):
        apply(config, restored)
    assert (source / "delete.c").read_bytes() == b"int remove_me;\n"
    assert not list(base.glob(".codeveil-*"))


def test_apply_rejects_tampered_restored_tree(project):
    base, source, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    restored = restore(config, edited, base / "restored")
    (restored / "delete.c").write_bytes(b"int tampered;\n")
    with pytest.raises(CodeVeilError, match="Restored tree changed"):
        apply(config, restored)
    assert (source / "delete.c").read_bytes() == b"int remove_me;\n"


def test_exclusions_and_untransformed_paths(project):
    base, source, home = project
    path = home / "codeveil.yaml"
    settings = yaml.safe_load(path.read_text(encoding="utf-8"))
    settings["allow"].append("out.txt")
    settings["exclude"] = ["out.txt"]
    settings["transform"]["directory_names"] = False
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    with pytest.raises(CodeVeilError, match="Unapproved original term remains at path:"):
        export(Config.load(home), base / "exchange")
    settings["approved_residuals"] = {"path:FictCoSrc/VeilCo.c": ["FictCo"]}
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    edited = export(Config.load(home), base / "exchange")
    assert (edited / "FictCoSrc" / "VeilCo.c").read_bytes() == b"int VeilCo;\r\n"
    assert not (edited / "out.txt").exists()
    assert (source / "out.txt").read_bytes() == b"untouched"


@pytest.mark.parametrize("edit_content", [False, True])
def test_renamed_cp932_file_keeps_encoding(project, edit_content):
    base, source, home = project
    original = source / "FictCoSrc" / "FictCo.c"
    original.write_bytes("// 架空社\r\n".encode("cp932"))
    (home / "dictionary.yaml").write_bytes("FictCo: VeilCo\n架空社: VeilOrg\n".encode("utf-8"))
    config = Config.load(home)
    edited = export(config, base / "exchange")
    old, new = "VeilCoSrc/VeilCo.c", "VeilCoSrc/renamed.c"
    (edited / old).rename(edited / new)
    if edit_content:
        (edited / new).write_bytes(b"// VeilOrg edit\r\n")
        restored = restore(config, edited, base / "restored", renames=[(old, new)])
        expected = "// 架空社 edit\r\n".encode("cp932")
    else:
        restored = restore(config, edited, base / "restored", include=[new])
        expected = original.read_bytes()
    assert (restored / "FictCoSrc" / "renamed.c").read_bytes() == expected
