"""Prepare, verify, and apply filesystem exchanges."""
import difflib
import json
import shutil
import tempfile
from pathlib import Path

from .config import DEFAULT_CONFIG
from .dictionary import CodeVeilError
from .transformer import checked_forward, checked_reverse, decode
from .verifier import (
    absolute_path, check_layout, digest, inspect, isolated, portable_key,
    read_file, relative_parts, require_residual_approval, snapshot,
    validate_component, walk,
)


def init(directory):
    home = absolute_path(directory)
    home.mkdir(mode=0o700)
    (home / "codeveil.yaml").write_bytes(DEFAULT_CONFIG.encode("utf-8"))
    (home / "dictionary.yaml").write_bytes(b"{}\n")


def settings_digest(config):
    return [digest(read_file(config.home / name)) for name in ("codeveil.yaml", "dictionary.yaml")]


def save_state(config, state):
    path = config.home / "state.json"
    inspect(path, missing=True)
    with tempfile.NamedTemporaryFile(dir=config.home, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        temporary.write_bytes(json.dumps(state, ensure_ascii=True).encode("utf-8"))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def load_state(config):
    path = config.home / "state.json"
    if inspect(path, missing=True) is None:
        raise CodeVeilError("Run export before restoring, comparing, or applying")
    state = json.loads(read_file(path))
    if state["settings"] != settings_digest(config):
        raise CodeVeilError("Configuration or dictionary changed since export")
    return state


def translate_path(path, config, conversion):
    parts = relative_parts(path)
    converted = [
        conversion(part, config.dictionary) if config.flags.get(
            "file_names" if index == len(parts) - 1 else "directory_names"
        ) else part
        for index, part in enumerate(parts)
    ]
    for part in converted:
        validate_component(part)
    result = "/".join(converted)
    relative_parts(result)
    return result


def write_files(root, files):
    root.mkdir(mode=0o700)
    try:
        fill_files(root, files)
    except BaseException:
        shutil.rmtree(root)
        raise


def fill_files(root, files):
    for name, data in sorted(files.items()):
        path = root.joinpath(*relative_parts(name))
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as handle:
            handle.write(data)


def export(config, parent):
    if not config.selected:
        raise CodeVeilError("The export allow list selects no files")
    parent = absolute_path(parent)
    root_name = validate_component(config.original.name)
    if config.flags.get("root_name"):
        root_name = validate_component(checked_forward(root_name, config.dictionary))
    relative_parts(root_name)
    destination = parent / root_name
    isolated(config.home, config.original, destination)
    if inspect(destination, missing=True) is not None:
        raise CodeVeilError(f"Destination already exists: {destination}")
    require_residual_approval(root_name, config.dictionary, config.approvals, "root")

    baseline = snapshot(config.original)
    settings = settings_digest(config)
    files, manifest = {}, {}
    for source in config.selected:
        source_parts = relative_parts(source)
        if source not in baseline or baseline[source][0] == "directory":
            raise CodeVeilError(f"Allow-listed file is missing: {source}")
        raw = read_file(config.original.joinpath(*source_parts))
        if digest(raw) != baseline[source][0]:
            raise CodeVeilError(f"Original changed while exporting: {source}")
        text, codec = decode(raw, config.encoding)
        enabled = config.flags["content"] and source not in config.preserved
        output = checked_forward(text, config.dictionary, enabled)
        encoded = output.encode(codec)
        decoded, _ = decode(encoded, codec)
        reversed_text = checked_reverse(decoded, config.dictionary, enabled)
        if reversed_text.encode(codec) != raw:
            raise CodeVeilError(f"Round-trip byte mismatch: {source}")

        name = translate_path(source, config, checked_forward)
        if name in files or translate_path(name, config, checked_reverse) != source:
            raise CodeVeilError(f"Path transformation collision: {source}")
        require_residual_approval(name, config.dictionary, config.approvals, f"path:{name}")
        require_residual_approval(output, config.dictionary, config.approvals, f"content:{name}")
        files[name] = encoded
        manifest[name] = {"original": source, "encoding": codec, "transform": enabled,
                          "export_hash": digest(encoded)}

    check_layout(files)
    if baseline != snapshot(config.original) or settings != settings_digest(config):
        raise CodeVeilError("Original or configuration changed while exporting")
    write_files(destination, files)
    try:
        save_state(config, {"original": str(config.original), "baseline": baseline,
                            "settings": settings, "root_name": root_name, "files": manifest})
    except BaseException:
        shutil.rmtree(destination)
        raise
    return destination


def workspace_files(root):
    paths, seen = {}, {}
    for path, is_dir in walk(root, reject_private=True):
        name = path.relative_to(root).as_posix()
        key = tuple(map(portable_key, relative_parts(name)))
        if key in seen:
            raise CodeVeilError(f"Portable path collision: {name}")
        seen[key] = name
        if not is_dir:
            paths[name] = path
    check_layout(paths)
    return paths


def verify_original(config, state):
    if state["original"] != str(config.original) or snapshot(config.original) != state["baseline"]:
        raise CodeVeilError("Original tree changed since export")


def retired_directories(state, files):
    """Prune selected-file ancestors only when no retained entry needs them."""
    removed = {item["original"] for item in state["files"].values()} - files.keys()
    candidates = {parent for name in removed for parent in parents(name)}
    retained = state["baseline"].keys() - removed - candidates
    needed = {parent for name in retained | files.keys() for parent in parents(name)}
    return candidates - needed


def parents(name):
    parts = name.split("/")
    return ("/".join(parts[:end]) for end in range(1, len(parts)))


def validate_targets(state, files):
    plan = {item["original"] for item in state["files"].values()}
    unselected = state["baseline"].keys() - plan - retired_directories(state, files)
    retained = {}
    for name in unselected:
        for prefix in (*parents(name), name):
            parts = tuple(prefix.split("/"))
            key = tuple(map(portable_key, parts))
            is_dir = prefix != name or state["baseline"][name][0] == "directory"
            retained.setdefault(key, set()).add((parts, is_dir))
    for name in sorted(files):
        parts = relative_parts(name)
        key = tuple(map(portable_key, parts))
        for end in range(1, len(parts) + 1):
            existing = retained.get(key[:end])
            if existing and (end == len(parts) or existing != {(parts[:end], True)}):
                raise CodeVeilError(f"Restored path collides with an unselected entry: {name}")


def restore(config, edited, parent, include=(), preserve=(), renames=()):
    state = load_state(config)
    edited, parent = absolute_path(edited), absolute_path(parent)
    destination = parent / validate_component(config.original.name)
    isolated(config.home, config.original, edited, destination)
    if edited.name != state["root_name"]:
        raise CodeVeilError("Edited root name does not match the exported root name")
    paths = workspace_files(edited)
    expected = state["files"]
    for name in (*include, *preserve):
        relative_parts(name)
    new_paths = paths.keys() - expected.keys()
    missing = expected.keys() - paths.keys()
    renamed = {}
    renamed_sources = set()
    for old, new in renames:
        relative_parts(old)
        relative_parts(new)
        if old not in missing or new not in new_paths or new in renamed or old in renamed_sources:
            raise CodeVeilError("--rename requires distinct removed and newly added paths")
        renamed[new] = expected[old]
        renamed_sources.add(old)
    if set(include) & renamed.keys():
        raise CodeVeilError("A new path can use either --include or --rename")
    permitted = set(include) | renamed.keys()
    if new_paths != permitted:
        raise CodeVeilError("Use --include or --rename for new paths: "
                            + ", ".join(sorted(new_paths ^ permitted)))
    if not set(preserve) <= set(include):
        raise CodeVeilError("--preserve applies only to paths named by --include")

    missing_by_hash = {}
    for old in sorted(missing - renamed_sources):
        entry = expected[old]
        missing_by_hash.setdefault(entry["export_hash"], []).append(entry)

    restored, metadata = {}, {}
    for name, path in paths.items():
        raw = read_file(path)
        entry = expected.get(name) or renamed.get(name)
        if not entry and name not in preserve:
            candidates = missing_by_hash.get(digest(raw), ())
            options = {(candidate["encoding"], candidate["transform"]) for candidate in candidates}
            if len(options) > 1:
                raise CodeVeilError(f"Ambiguous encoding or content settings; use --rename: {name}")
            if candidates:
                entry = candidates[0]
        codec = entry["encoding"] if entry else config.encoding
        enabled = entry["transform"] if entry else (
            config.flags["content"] and name not in preserve
        )
        text, detected = decode(raw, codec)
        if entry and detected != codec:
            raise CodeVeilError(f"File encoding changed in edited tree: {name}")
        result = checked_reverse(text, config.dictionary, enabled)
        original = translate_path(name, config, checked_reverse)
        if original in restored:
            raise CodeVeilError(f"Restored path collides: {original}")
        restored[original] = result.encode(detected)
        metadata[original] = [digest(restored[original]), detected]
    check_layout(restored)
    validate_targets(state, restored)
    write_files(destination, restored)
    state["restored"] = {"path": str(destination), "files": metadata}
    try:
        save_state(config, state)
    except BaseException:
        shutil.rmtree(destination)
        raise
    return destination


def verified_changes(config, restored):
    state = load_state(config)
    restored = absolute_path(restored)
    isolated(config.home, config.original, restored)
    record = state.get("restored")
    if not record or record["path"] != str(restored):
        raise CodeVeilError("Use the restored tree recorded by restore")
    verify_original(config, state)
    actual = {name: read_file(path) for name, path in workspace_files(restored).items()}
    if {name: digest(data) for name, data in actual.items()} != {
        name: entry[0] for name, entry in record["files"].items()
    }:
        raise CodeVeilError("Restored tree changed since restore")
    old_entries = {info["original"]: info["encoding"] for info in state["files"].values()}
    validate_targets(state, actual)
    return state, old_entries, actual


def diff(config, restored):
    state, old_entries, actual = verified_changes(config, restored)
    for name in sorted(old_entries.keys() | actual.keys()):
        before = (
            read_file(config.original.joinpath(*relative_parts(name))) if name in old_entries else b""
        )
        after = actual.get(name, b"")
        if before == after and (name in old_entries) == (name in actual):
            continue
        old_label = f"a/{name}" if name in old_entries else "/dev/null"
        new_label = f"b/{name}" if name in actual else "/dev/null"
        old_text = decode(before, old_entries.get(name))[0]
        new_info = state["restored"]["files"].get(name)
        new_text = decode(after, new_info[1] if new_info else None)[0]
        lines = difflib.unified_diff(old_text.splitlines(keepends=True),
                                     new_text.splitlines(keepends=True),
                                     fromfile=old_label, tofile=new_label)
        if old_text == new_text:
            yield f"--- {old_label}\n+++ {new_label}\n"
        for line in lines:
            if line.endswith("\n"):
                yield line
            else:
                yield line + "\n\\ No newline at end of file\n"
    verify_original(config, state)


def apply(config, restored):
    state, old_entries, actual = verified_changes(config, restored)
    if actual.keys() == old_entries.keys() and all(
        digest(data) == state["baseline"][name][0] for name, data in actual.items()
    ):
        return
    original = config.original
    if not original.name:
        raise CodeVeilError("Cannot apply to a filesystem root")
    for _ in walk(original, private=True):
        pass
    with tempfile.TemporaryDirectory(prefix=".codeveil-apply-", dir=original.parent) as directory:
        stage = Path(directory) / "stage"
        shutil.copytree(original, stage, symlinks=True)
        for _ in walk(stage, private=True):
            pass
        if snapshot(stage) != state["baseline"]:
            raise CodeVeilError("Original changed while preparing apply")
        for name in old_entries:
            if name not in actual or digest(actual[name]) != state["baseline"][name][0]:
                stage.joinpath(*relative_parts(name)).unlink()
        for name in sorted(retired_directories(state, actual),
                           key=lambda item: (-item.count("/"), item)):
            directory_path = stage.joinpath(*relative_parts(name))
            if not any(directory_path.iterdir()):
                directory_path.rmdir()
        changes = {
            name: data for name, data in actual.items()
            if name not in old_entries or digest(data) != state["baseline"][name][0]
        }
        fill_files(stage, changes)
        for name in changes.keys() & old_entries.keys():
            stage.joinpath(*relative_parts(name)).chmod(state["baseline"][name][1])
        verify_original(config, state)

        # Keep recovery data outside the TemporaryDirectory so cleanup cannot delete it
        # when a rollback itself fails.
        recovery = Path(tempfile.mkdtemp(prefix=".codeveil-recovery-", dir=original.parent))
        backup = recovery / "original"
        try:
            original.rename(backup)
        except OSError:
            recovery.rmdir()
            raise
        try:
            stage.rename(original)
        except BaseException:
            try:
                backup.rename(original)
            except OSError as error:
                raise CodeVeilError(f"Apply failed; recover the original from {backup}") from error
            recovery.rmdir()
            raise
        try:
            shutil.rmtree(recovery)
        except OSError as error:
            raise CodeVeilError(f"Apply succeeded; backup cleanup failed at {recovery}") from error
