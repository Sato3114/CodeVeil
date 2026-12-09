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
    restored = restore(config, edited, base / "restored",
                       include=["VeilCoSrc/VeilCoNew.c", "added.c"])
    assert "+int FictCo = 1;\r\n" in "".join(diff(config, restored))
    assert (source / "delete.c").exists()
    with pytest.raises(CodeVeilError, match="--allow-delete"):
        apply(config, restored)
    apply(config, restored, allow_delete=True)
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
    apply(config, restored)
    original.write_bytes(b"concurrent edit")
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
    apply(config, restored, allow_delete=True)
    assert "FictCosrc" in {path.name for path in source.iterdir()}
    assert "FictCoSrc" not in {path.name for path in source.iterdir()}


def test_apply_rolls_back_partial_changes(project, monkeypatch):
    import codeveil.workspace as workspace

    base, source, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    (edited / "delete.c").unlink()
    (edited / "VeilCoSrc" / "VeilCo.c").write_bytes(b"int VeilCo = 2;\n")
    restored = restore(config, edited, base / "restored")
    replace_file = workspace.replace_file

    def fail_write(path, data, attributes, *, expected, restore_attributes=False):
        if not restore_attributes:
            raise PermissionError("simulated replacement failure")
        return replace_file(path, data, attributes, expected=expected, restore_attributes=restore_attributes)

    monkeypatch.setattr(workspace, "replace_file", fail_write)
    with pytest.raises(PermissionError):
        apply(config, restored, allow_delete=True)
    assert (source / "delete.c").read_bytes() == b"int remove_me;\n"
    assert (source / "FictCoSrc" / "FictCo.c").read_bytes() == b"int FictCo;\r\n"
    assert not list((home / ".codeveil-recovery").iterdir())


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


def update_settings(home, **updates):
    path = home / "codeveil.yaml"
    settings = yaml.safe_load(path.read_text(encoding="utf-8"))
    settings.update(updates)
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    return Config.load(home)


def test_glob_selection_is_shared_and_case_sensitive(project):
    import json

    from codeveil.scanner import scan

    base, source, home = project
    (source / "build").mkdir()
    (source / "build" / "generated.c").write_bytes(b"int GeneratedOnly;")
    (source / ".git" / "private.c").write_bytes(b"int PrivateOnly;")
    (source / "upper.C").write_bytes(b"int UpperOnly;")
    (source / "read1.h").write_bytes(b"int HeaderOnly;")
    config = update_settings(home, allow=["**/*.c", "read?.h"], exclude=["**/build/**"],
                             preserve=["**/FictCo.c", "**/build/**"],
                             approved_residuals={"content:VeilCoSrc/VeilCo.c": ["FictCo"]})
    selected = config.selected_files()
    assert selected == ["FictCoSrc/FictCo.c", "delete.c", "read1.h"]
    report = scan(config)
    assert {row["value"] for row in report["candidates"] if row["category"] == "file_name"} == {
        "FictCo.c", "delete.c", "read1.h",
    }
    edited = export(config, base / "exchange")
    assert (edited / "VeilCoSrc" / "VeilCo.c").read_bytes() == b"int FictCo;\r\n"
    state = json.loads((home / "state.json").read_bytes())
    assert sorted(state["baseline"]) == selected
    assert not (edited / "build").exists()


def test_vcs_ignored_but_private_state_rejected(project):
    base, source, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    (edited / ".git").mkdir()
    (edited / ".git" / "config").write_bytes(b"edited worktree metadata")
    (edited / ".svn").mkdir()
    (edited / ".gitignore").write_bytes(b"build/\n")
    (edited / "state.json").write_bytes(b"{}")
    with pytest.raises(CodeVeilError, match="Private entry"):
        restore(config, edited, base / "restored")
    (edited / "state.json").unlink()
    (edited / "delete.c").write_bytes(b"int changed;\n")
    restored = restore(config, edited, base / "restored")
    for name in (".git", ".svn", ".gitignore"):
        assert not (restored / name).exists()
    root_stat = source.stat()
    unchanged_stat = (source / "FictCoSrc" / "FictCo.c").stat()
    vcs_stat = (source / ".git" / "config").stat()
    (source / "out.txt").write_bytes(b"changed build output")
    apply(config, restored)
    assert os.path.samestat(root_stat, source.stat())
    assert os.path.samestat(unchanged_stat, (source / "FictCoSrc" / "FictCo.c").stat())
    assert os.path.samestat(vcs_stat, (source / ".git" / "config").stat())
    assert (source / "out.txt").read_bytes() == b"changed build output"


def test_automatic_added_paths_and_live_collision(project):
    base, source, home = project
    config = update_settings(home, allow=["**/*.c"], exclude=["**/build/**"])
    edited = export(config, base / "exchange")
    (edited / "VeilCoNew.c").write_bytes(b"int VeilCo_new;\n")
    (edited / "notes.txt").write_bytes(b"outside the allow list")
    (edited / "build").mkdir()
    (edited / "build" / "new.c").write_bytes(b"int excluded;")
    with pytest.raises(CodeVeilError, match="explicitly excluded"):
        restore(config, edited, base / "restored", include=["build/new.c"])
    warnings = []
    restored = restore(config, edited, base / "restored", warn=warnings.append)
    assert (restored / "FictCoNew.c").read_bytes() == b"int FictCo_new;\n"
    assert not (restored / "notes.txt").exists()
    assert len(warnings) == 2
    (source / "FICTCONEW.C").write_bytes(b"new independent file")
    with pytest.raises(CodeVeilError, match="collides"):
        apply(config, restored)
    assert (source / "FICTCONEW.C").read_bytes() == b"new independent file"


def test_missing_tree_requires_deletion_approval(project):
    base, source, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    (edited / "VeilCoSrc" / "VeilCo.c").unlink()
    (edited / "delete.c").unlink()
    restored = restore(config, edited, base / "restored")
    with pytest.raises(CodeVeilError, match="--allow-delete"):
        apply(config, restored)
    assert (source / "delete.c").exists()
    assert (source / "FictCoSrc" / "FictCo.c").exists()


def test_encoding_overrides_and_changed_editor_encoding(project):
    base, source, home = project
    (source / "system.hwp").write_bytes("// 架空社\r\n".encode("cp932"))
    (source / "delete.c").write_bytes("// 架空社\n".encode("utf-8"))
    (home / "dictionary.yaml").write_bytes("FictCo: VeilCo\n架空社: VeilOrg\n".encode("utf-8"))
    config = update_settings(
        home, allow=["delete.c", "system.hwp"],
        encoding_overrides={"**/*.hwp": "cp932", "**/*.c": "cp932", "delete.c": "utf-8"},
    )
    edited = export(config, base / "exchange")
    assert (edited / "system.hwp").read_bytes() == b"// VeilOrg\r\n"
    assert (edited / "delete.c").read_bytes() == b"// VeilOrg\n"
    (edited / "system.hwp").write_bytes("// VeilOrg 改訂\r\n".encode("utf-8"))
    with pytest.raises(CodeVeilError, match="--input-encoding"):
        restore(config, edited, base / "restored")
    restored = restore(config, edited, base / "restored",
                       input_encodings=[("system.hwp", "utf-8")])
    assert (restored / "system.hwp").read_bytes() == "// 架空社 改訂\r\n".encode("cp932")
    assert (restored / "delete.c").read_bytes() == (source / "delete.c").read_bytes()
    conflict = update_settings(home, encoding_overrides={"**/*.hwp": "cp932", "sys*.hwp": "utf-8"})
    with pytest.raises(CodeVeilError, match="Conflicting encoding"):
        conflict.encoding_for("system.hwp")


def test_session_cannot_be_replaced_implicitly(project):
    base, _, home = project
    config = Config.load(home)
    export(config, base / "exchange")
    state = (home / "state.json").read_bytes()
    with pytest.raises(CodeVeilError, match="--replace-session"):
        export(config, base / "restored")
    assert (home / "state.json").read_bytes() == state
    assert export(config, base / "restored", replace_session=True).is_dir()
    (home / "dictionary.yaml").write_bytes(b"FictCo: DiffCo\n")
    with pytest.raises(CodeVeilError, match="changed since export"):
        restore(Config.load(home), base / "exchange" / "VeilCo", base / "restored")


@pytest.mark.parametrize("flags", range(16))
def test_path_transform_flags_are_independent(project, flags):
    base, _, home = project
    transform = {name: bool(flags & (1 << index)) for index, name in enumerate(
        ("content", "root_name", "directory_names", "file_names")
    )}
    root = "VeilCo" if transform["root_name"] else "FictCo"
    directory = "VeilCoSrc" if transform["directory_names"] else "FictCoSrc"
    name = "VeilCo.c" if transform["file_names"] else "FictCo.c"
    path = f"{directory}/{name}"
    config = update_settings(
        home, transform=transform, allow=["FictCoSrc/FictCo.c"],
        approved_residuals={"root": ["FictCo"], f"path:{path}": ["FictCo"],
                            f"content:{path}": ["FictCo"]},
    )
    edited = export(config, base / "exchange")
    assert edited.name == root
    assert (edited / path).read_bytes() == (
        b"int VeilCo;\r\n" if transform["content"] else b"int FictCo;\r\n"
    )
    restored = restore(config, edited, base / "restored")
    assert (restored / "FictCoSrc" / "FictCo.c").read_bytes() == b"int FictCo;\r\n"


def test_selection_does_not_follow_directory_symlinks(project):
    base, source, home = project
    (base / "outside.c").write_bytes(b"int outside;")
    try:
        os.symlink(base, source / "outside", target_is_directory=True)
    except OSError as error:
        pytest.skip(f"Symlinks unavailable: {error}")
    config = update_settings(home, allow=["**/*.c"])
    assert config.selected_files() == ["FictCoSrc/FictCo.c", "delete.c"]


@pytest.mark.skipif(os.name != "nt", reason="Windows directory junction")
def test_windows_junction_is_not_followed(project):
    import subprocess

    base, source, home = project
    (base / "outside.c").write_bytes(b"int outside;")
    config = update_settings(home, allow=["**/*.c"])
    for root in (source, base / "exchange"):
        if root != source:
            root = export(config, root)
        junction = root / "junction"
        subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(junction), str(base)],
                       check=True, capture_output=True)
        try:
            if root == source:
                assert config.selected_files() == ["FictCoSrc/FictCo.c", "delete.c"]
            else:
                with pytest.raises(CodeVeilError, match="reparse point"):
                    restore(config, root, base / "restored")
        finally:
            junction.rmdir()


def test_unselected_file_is_never_read(project, monkeypatch):
    from pathlib import Path

    base, source, home = project
    read_bytes = Path.read_bytes

    def checked_read(path):
        if path == source / "out.txt" or path == source / ".git" / "config":
            raise AssertionError(f"Unselected data read: {path}")
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", checked_read)
    config = Config.load(home)
    edited = export(config, base / "exchange")
    (edited / "delete.c").write_bytes(b"int updated;\n")
    restored = restore(config, edited, base / "restored")
    apply(config, restored)
    assert (source / "delete.c").read_bytes() == b"int updated;\n"


def test_backup_retained_on_rollback_failure(project, monkeypatch):
    import json

    import codeveil.workspace as workspace

    base, source, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    (edited / "delete.c").unlink()
    (edited / "VeilCoSrc" / "VeilCo.c").write_bytes(b"int VeilCo = 2;\n")
    restored = restore(config, edited, base / "restored")

    def fail_all_replacements(*args, **kwargs):
        raise PermissionError("simulated replacement and rollback failures")

    monkeypatch.setattr(workspace, "replace_file", fail_all_replacements)
    with pytest.raises(CodeVeilError, match="Rollback failed:") as failure:
        apply(config, restored, allow_delete=True)
    (backup,) = (home / ".codeveil-recovery").iterdir()
    assert str(backup) in str(failure.value)
    assert (backup / "files" / "delete.c").read_bytes() == b"int remove_me;\n"
    plan = json.loads((backup / "plan.json").read_bytes())
    assert plan["original"] == str(source)
    assert plan["deleted"] == ["delete.c"]


def test_session_marker_allows_relocated_and_renamed_tree(project):
    import json

    from codeveil.verifier import SESSION_MARKER

    base, source, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    marker = json.loads((edited / SESSION_MARKER).read_bytes())
    state = json.loads((home / "state.json").read_bytes())
    assert marker == {"version": 1, "session_id": state["session_id"]}
    moved = edited.rename(base / "relocated")
    (moved / "delete.c").write_bytes(b"int VeilCo_changed;\n")
    restored = restore(config, moved, base / "restored")
    assert not (restored / SESSION_MARKER).exists()
    apply(config, restored)
    assert not (source / SESSION_MARKER).exists()
    assert (source / "delete.c").read_bytes() == b"int FictCo_changed;\n"


def test_session_rejects_same_name_old_export(project):
    base, _, home = project
    config = Config.load(home)
    first = export(config, base / "exchange")
    second_parent = base / "second"
    second_parent.mkdir()
    second = export(config, second_parent, replace_session=True)
    assert first.name == second.name
    with pytest.raises(CodeVeilError, match="different export session"):
        restore(config, first, base / "restored")
    assert restore(config, second, base / "restored").is_dir()


@pytest.mark.parametrize("bad_marker", [None, b"{", b'{"version": 1, "session_id": "invalid"}'])
def test_restore_rejects_missing_or_invalid_marker(project, bad_marker):
    from codeveil.verifier import SESSION_MARKER

    base, _, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    marker = edited / SESSION_MARKER
    if bad_marker is None:
        marker.unlink()
    else:
        marker.write_bytes(bad_marker)
    with pytest.raises(CodeVeilError, match="Missing or invalid export session marker"):
        restore(config, edited, base / "restored")
    assert not list((base / "restored").iterdir())


def test_old_state_requires_reexport(project):
    import json

    base, _, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    (home / "state.json").write_bytes(json.dumps({"version": 2}).encode("utf-8"))
    with pytest.raises(CodeVeilError, match="Old session format.*--replace-session"):
        restore(config, edited, base / "restored")


@pytest.mark.parametrize("operation", ["delete", "modify"])
def test_apply_rechecks_file_at_mutation(project, monkeypatch, operation):
    import codeveil.workspace as workspace

    base, source, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    if operation == "delete":
        (edited / "delete.c").unlink()
    else:
        (edited / "delete.c").write_bytes(b"int tool_change;\n")
    restored = restore(config, edited, base / "restored")
    check = workspace.check_file
    target = source / "delete.c"

    def edit_before_operation(path, expected):
        if path == target:
            target.write_bytes(b"int external_change;\n")
        check(path, expected)

    monkeypatch.setattr(workspace, "check_file", edit_before_operation)
    with pytest.raises(CodeVeilError, match="Original file changed"):
        apply(config, restored, allow_delete=True)
    assert target.read_bytes() == b"int external_change;\n"


@pytest.mark.parametrize("operation", ["delete", "modify", "add"])
def test_rollback_preserves_external_changes_and_backup(project, monkeypatch, operation):
    from pathlib import Path

    base, source, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    (edited / "VeilCoSrc" / "VeilCo.c").write_bytes(b"int VeilCo = 2;\n")
    if operation == "delete":
        (edited / "delete.c").unlink()
        target = source / "delete.c"
    elif operation == "modify":
        target = source / "FictCoSrc" / "FictCo.c"
    else:
        (edited / "added.c").write_bytes(b"int added;\n")
        target = source / "added.c"
    (edited / "last.c").write_bytes(b"int last;\n")
    restored = restore(config, edited, base / "restored",
                       include=["added.c", "last.c"] if operation == "add" else ["last.c"])
    open_file = Path.open

    def fail_last(path, mode="r", *args, **kwargs):
        if path == source / "last.c" and mode == "xb":
            target.write_bytes(b"int external_change;\n")
            raise PermissionError("simulated final write failure")
        return open_file(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_last)
    with pytest.raises(CodeVeilError, match="Rollback failed") as failure:
        apply(config, restored, allow_delete=True)
    assert target.read_bytes() == b"int external_change;\n"
    (backup,) = (home / ".codeveil-recovery").iterdir()
    assert str(backup) in str(failure.value)
    assert target.name in str(failure.value)
    if operation != "modify":
        assert (source / "FictCoSrc" / "FictCo.c").read_bytes() == b"int FictCo;\r\n"


def test_new_destination_created_during_apply_is_not_overwritten(project, monkeypatch):
    from pathlib import Path

    base, source, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    (edited / "added.c").write_bytes(b"int added;\n")
    restored = restore(config, edited, base / "restored", include=["added.c"])
    open_file = Path.open

    def create_before_open(path, mode="r", *args, **kwargs):
        if path == source / "added.c" and mode == "xb":
            with open_file(path, "wb") as handle:
                handle.write(b"int unrelated;\n")
        return open_file(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", create_before_open)
    with pytest.raises(FileExistsError):
        apply(config, restored)
    assert (source / "added.c").read_bytes() == b"int unrelated;\n"


def test_export_reports_multiple_residual_locations(project):
    base, source, home = project
    (home / "dictionary.yaml").write_bytes(b"FictCo: VeilCo\nInternal: Disclosed\n")
    config = update_settings(home, transform={"content": False},
                             approved_residuals={"content:delete.c": ["FictCo"]})
    (source / "delete.c").write_bytes(b"// FictCo\r\n// Internal Internal\n")
    with pytest.raises(CodeVeilError) as failure:
        export(config, base / "exchange")
    report = str(failure.value)
    assert "root (line 1, column 1): 'FictCo'" in report
    assert "path:FictCoSrc/FictCo.c" in report
    assert "content:delete.c (line 2, column 4): 'Internal'" in report
    assert "content:delete.c (line 2, column 13): 'Internal'" in report
    assert "content:delete.c (line 1" not in report
    assert not list((base / "exchange").iterdir())


@pytest.mark.parametrize(("source_codec", "edited_codec"), [
    ("utf-8-sig", "utf-8"), ("utf-8", "utf-8-sig"), ("cp932", "utf-8"),
])
def test_explicit_edited_encoding_retains_original_codec(project, source_codec, edited_codec):
    base, source, home = project
    original = source / "delete.c"
    original.write_bytes("// 架空社\r\nint FictCo;\n".encode(source_codec))
    config = update_settings(home, encoding_overrides={"delete.c": source_codec})
    edited = export(config, base / "exchange")
    changed = "// 架空社\r\nint VeilCo = 1;\n"
    (edited / "delete.c").write_bytes(changed.encode(edited_codec))
    restored = restore(config, edited, base / "restored",
                       input_encodings=[("delete.c", edited_codec)])
    expected = changed.replace("VeilCo", "FictCo").encode(source_codec)
    assert (restored / "delete.c").read_bytes() == expected


def test_restore_rejects_characters_unrepresentable_in_original_encoding(project):
    base, source, home = project
    (source / "delete.c").write_bytes("// 架空社\r\n".encode("cp932"))
    config = update_settings(home, encoding_overrides={"delete.c": "cp932"})
    edited = export(config, base / "exchange")
    (edited / "delete.c").write_bytes("// 架空社 🐈\r\n".encode("utf-8"))
    with pytest.raises(CodeVeilError, match="delete.c: restored content cannot be encoded as cp932"):
        restore(config, edited, base / "restored", input_encodings=[("delete.c", "utf-8")])
    assert not list((base / "restored").iterdir())


@pytest.mark.parametrize(("codec", "content"), [
    ("utf-8-sig", "// 架空社\n"),
    ("utf-8-sig", ""),
    ("utf-8", ""),
    ("cp932", "// 架空社\r\n"),
    ("utf-8", "int count;"),
])
@pytest.mark.parametrize("added", [True, False], ids=["add", "delete"])
def test_diff_distinguishes_absent_and_empty_files(project, codec, content, added):
    base, source, home = project
    name = "edge.c"
    original = source / name
    data = content.encode(codec)
    if not added:
        original.write_bytes(data)
    config = update_settings(home, allow=["**/*.c"], encoding_overrides={name: codec})
    edited = export(config, base / "exchange")
    if added:
        (edited / name).write_bytes(data)
    else:
        (edited / name).unlink()
    restored = restore(config, edited, base / "restored")
    old_label, new_label = ("/dev/null", f"b/{name}") if added else (f"a/{name}", "/dev/null")
    expected = f"--- {old_label}\n+++ {new_label}\n"
    if content:
        hunk = "-0,0 +1" if added else "-1 +0,0"
        sign = "+" if added else "-"
        expected += f"@@ {hunk} @@\n{sign}{content}"
        if not content.endswith("\n"):
            expected += "\n\\ No newline at end of file\n"
    # Compare the full result, including BOM-free headers and retained CRLF.
    assert "".join(diff(config, restored)) == expected


def test_restore_explains_reverse_path_failure_before_allow_check(project):
    base, _, home = project
    config = Config.load(home)
    edited = export(config, base / "exchange")
    (edited / "unlisted").mkdir()
    (edited / "unlisted" / "FictCo.c").write_bytes(b"int new_file;\n")
    with pytest.raises(CodeVeilError, match=r"unlisted/FictCo\.c: .*cannot be reversed unambiguously"):
        restore(config, edited, base / "restored")
    assert not list((base / "restored").iterdir())
