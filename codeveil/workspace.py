"""Prepare, verify, and apply filesystem exchanges."""
import difflib
import json
import os
import shutil
import stat
import tempfile
from functools import wraps
from pathlib import Path

from .config import DEFAULT_CONFIG
from .dictionary import CodeVeilError
from .transformer import checked_forward, checked_reverse, decode
from .verifier import (
    absolute_path, check_layout, digest, inspect, is_link, isolated, portable_key,
    read_file, relative_parts, require_residual_approval,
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
    if state.get("version") != 2:
        raise CodeVeilError("Old session format; create a new export with --replace-session")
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


def exclusive_session(operation):
    @wraps(operation)
    def run(config, *args, **kwargs):
        lock = config.home / "state.lock"
        try:
            with lock.open("xb"):
                pass
        except FileExistsError as error:
            raise CodeVeilError("A session operation is active or left a state.lock file") from error
        try:
            return operation(config, *args, **kwargs)
        finally:
            lock.unlink()

    return run


@exclusive_session
def export(config, parent, *, replace_session=False, warn=lambda message: None):
    if not replace_session and inspect(config.home / "state.json", missing=True) is not None:
        raise CodeVeilError("An export session already exists; use --replace-session")
    selected = config.selected_files()
    if not selected:
        raise CodeVeilError("The export allow list selects no files")
    check_layout(selected)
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

    baseline = {}
    settings = settings_digest(config)
    files, manifest = {}, {}
    for source in selected:
        path = absolute_path(config.original.joinpath(*relative_parts(source)))
        raw = read_file(path)
        baseline[source] = digest(raw)
        text, codec = decode(raw, config.encoding_for(source))
        enabled = config.flags["content"] and not config.keeps_content(source)
        output = checked_forward(text, config.dictionary, enabled)
        if enabled and source.lower().endswith((".c", ".h")) and not (
            config.flags.get("directory_names") and config.flags.get("file_names")
        ):
            from .scanner import includes_changed

            if includes_changed(text, config.dictionary):
                warn(f"include path changed while name transformation is disabled: {source}")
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
    verify_original(config, {"original": str(config.original), "baseline": baseline})
    if settings != settings_digest(config):
        raise CodeVeilError("Original or configuration changed while exporting")
    write_files(destination, files)
    try:
        save_state(config, {"version": 2, "original": str(config.original), "baseline": baseline,
                            "settings": settings, "root_name": root_name, "files": manifest})
    except BaseException:
        shutil.rmtree(destination)
        raise
    return destination


def workspace_files(root):
    paths, seen = {}, {}
    for path, is_dir in walk(root, edited=True):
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
    if state["original"] != str(config.original):
        raise CodeVeilError("Original root changed since export")
    directory_entries = {}
    for name, expected in state["baseline"].items():
        try:
            path = absolute_path(config.original.joinpath(*relative_parts(name)))
            for directory in (*reversed(path.parents), path):
                if directory == config.original or config.original not in directory.parents:
                    continue
                if directory.parent not in directory_entries:
                    directory_entries[directory.parent] = {item.name for item in directory.parent.iterdir()}
                if directory.name not in directory_entries[directory.parent]:
                    break
            else:
                if digest(read_file(path)) == expected:
                    continue
        except FileNotFoundError:
            pass
        raise CodeVeilError(f"Original tree changed since export: {name}")


def parents(name):
    parts = name.split("/")
    return ("/".join(parts[:end]) for end in range(1, len(parts)))


def validate_targets(config, state, files):
    """Inspect only destination parents and directories that may block a rename."""
    removed = state["baseline"].keys() - files.keys()
    candidate_dirs = {parent for name in removed for parent in parents(name)}
    root = config.original
    listings = {}
    retiring = set()

    def children(directory):
        if directory not in listings:
            grouped = {}
            for path in absolute_path(directory).iterdir():
                grouped.setdefault(portable_key(path.name), []).append(path)
            listings[directory] = grouped
        return listings[directory]

    def retire(directory):
        relative = directory.relative_to(root).as_posix()
        if relative not in candidate_dirs:
            return False
        for paths in children(directory).values():
            for child in paths:
                entry = child.lstat()
                if is_link(entry):
                    return False
                if stat.S_ISDIR(entry.st_mode):
                    if not retire(child):
                        return False
                elif child.relative_to(root).as_posix() not in removed:
                    return False
        retiring.add(relative)
        return True

    for name in sorted(files):
        parts = relative_parts(name)
        directory = root
        for index, part in enumerate(parts):
            leaf = index == len(parts) - 1
            next_directory = None
            for existing in children(directory).get(portable_key(part), ()):
                relative = existing.relative_to(root).as_posix()
                entry = existing.lstat()
                is_dir = not is_link(entry) and stat.S_ISDIR(entry.st_mode)
                if is_dir:
                    if existing.name == part and not leaf:
                        next_directory = existing
                        continue
                    if retire(existing):
                        continue
                elif not is_link(entry) and stat.S_ISREG(entry.st_mode):
                    if relative in removed or (
                        leaf and existing.name == part and relative in state["baseline"]
                    ):
                        continue
                raise CodeVeilError(f"Restored path collides with an existing entry: {name}")
            if next_directory is None:
                break
            directory = next_directory
    return sorted(retiring, key=lambda name: (-name.count("/"), name))


@exclusive_session
def restore(config, edited, parent, include=(), preserve=(), renames=(), *,
            input_encodings=(), warn=lambda message: None):
    state = load_state(config)
    edited, parent = absolute_path(edited), absolute_path(parent)
    destination = parent / validate_component(config.original.name)
    isolated(config.home, config.original, edited, destination)
    if state.get("restored") and edited == Path(state["restored"]["path"]):
        raise CodeVeilError("The restored tree cannot be used as the edited export")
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
    if not permitted <= new_paths:
        raise CodeVeilError("--include and --rename require new paths in the edited tree")
    if not set(preserve) <= set(include):
        raise CodeVeilError("--preserve applies only to paths named by --include")

    translated = {}
    for name in paths:
        original = translate_path(name, config, checked_reverse)
        if name in permitted and config.is_excluded(original):
            raise CodeVeilError(f"An explicitly excluded path cannot be restored: {name}")
        if name in expected or name in permitted or config.matches(original):
            translated[name] = original
        else:
            warn(f"Skipping new path outside the allow list; use --include to opt in: {name}")
    encodings = {}
    for name, codec in input_encodings:
        if name not in translated or name in encodings or codec not in ("utf-8", "utf-8-sig", "cp932"):
            raise CodeVeilError("Invalid or duplicate --input-encoding")
        encodings[name] = codec

    missing_by_hash = {}
    for old in sorted(missing - renamed_sources):
        entry = expected[old]
        missing_by_hash.setdefault(entry["export_hash"], []).append(entry)

    restored, metadata = {}, {}
    for name, original in translated.items():
        raw = read_file(paths[name])
        entry = expected.get(name) or renamed.get(name)
        if not entry and name not in preserve and not config.keeps_content(original):
            candidates = missing_by_hash.get(digest(raw), ())
            options = {(candidate["encoding"], candidate["transform"]) for candidate in candidates}
            if len(options) > 1:
                raise CodeVeilError(f"Ambiguous encoding or content settings; use --rename: {name}")
            if candidates:
                entry = candidates[0]
        codec = entry["encoding"] if entry else config.encoding_for(original)
        enabled = entry["transform"] if entry else (
            config.flags["content"] and name not in preserve and not config.keeps_content(original)
        )
        text, detected = decode_for_restore(raw, name, codec, entry, encodings.get(name))
        result = checked_reverse(text, config.dictionary, enabled)
        output_codec = codec if entry else detected
        if original in restored:
            raise CodeVeilError(f"Restored path collides: {original}")
        restored[original] = result.encode(output_codec)
        metadata[original] = [digest(restored[original]), output_codec,
                              entry["original"] if name in renamed else None]
    check_layout(restored)
    validate_targets(config, state, restored)
    write_files(destination, restored)
    state["restored"] = {"path": str(destination), "files": metadata}
    try:
        save_state(config, state)
    except BaseException:
        shutil.rmtree(destination)
        raise
    return destination


def decode_for_restore(raw, name, codec, entry, explicit):
    try:
        if explicit:
            text, detected = decode(raw, explicit)
            if detected != explicit:
                raise CodeVeilError("The BOM does not match the declared input encoding")
            return text, detected
        text, detected = decode(raw, codec)
        if entry and (detected != codec or (
            codec == "cp932" and digest(raw) != entry["export_hash"]
            and not raw.isascii() and decode(raw)[1] != codec
        )):
            raise CodeVeilError("Edited encoding differs from or is ambiguous with the recorded encoding")
        return text, detected
    except (CodeVeilError, UnicodeError) as error:
        raise CodeVeilError(f"{name}: {error}; declare the input with --input-encoding") from error


def change_list(state, files):
    before = state["baseline"]
    return {
        "added": sorted(files.keys() - before.keys()),
        "modified": sorted(name for name in files.keys() & before.keys()
                           if files[name][0] != before[name]),
        "deleted": sorted(before.keys() - files.keys()),
    }


def restored_changes(config):
    state = load_state(config)
    return change_list(state, state["restored"]["files"])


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
    validate_targets(config, state, actual)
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


def replace_file(path, data, attributes, *, restore_attributes=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        temporary.write_bytes(data)
        if restore_attributes:
            shutil.copystat(attributes, temporary)
        else:
            shutil.copymode(attributes, temporary)
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.chmod(stat.S_IWRITE | stat.S_IREAD)
            temporary.unlink()


def remove_backup(backup):
    def retry_read_only(function, path, error):
        if os.name != "nt" or function not in (os.unlink, os.remove):
            raise error[1]
        Path(path).chmod(stat.S_IWRITE | stat.S_IREAD)
        function(path)

    shutil.rmtree(backup, onerror=retry_read_only)


@exclusive_session
def apply(config, restored, *, allow_delete=False):
    state, _, actual = verified_changes(config, restored)
    changes = change_list(state, state["restored"]["files"])
    if not any(changes.values()):
        return
    if changes["deleted"] and not allow_delete:
        raise CodeVeilError("Review diff and pass --allow-delete to apply deletions (including renamed paths)")
    original = config.original
    retiring = validate_targets(config, state, actual)
    backup_root = config.home / ".codeveil-recovery"
    if inspect(backup_root, missing=True) is None:
        backup_root.mkdir(mode=0o700)
    backup = Path(tempfile.mkdtemp(prefix="apply-", dir=backup_root))
    originals = {}
    try:
        for name in changes["deleted"] + changes["modified"]:
            source = absolute_path(original.joinpath(*relative_parts(name)))
            data = read_file(source)
            if digest(data) != state["baseline"][name]:
                raise CodeVeilError(f"Original tree changed since export: {name}")
            target = (backup / "files").joinpath(*relative_parts(name))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            shutil.copystat(source, target)
            originals[name] = target
        (backup / "plan.json").write_bytes(json.dumps(
            {"original": str(original), **changes, "retired_directories": retiring}, indent=2
        ).encode("utf-8"))
        verify_original(config, state)
        if validate_targets(config, state, actual) != retiring:
            raise CodeVeilError("Original directory layout changed while preparing apply")
    except BaseException:
        remove_backup(backup)
        raise

    touched, written, created_dirs, removed_dirs = [], [], [], []
    try:
        for name in changes["deleted"]:
            path = absolute_path(original.joinpath(*relative_parts(name)))
            path.unlink()
            touched.append(name)
        for name in retiring:
            directory = absolute_path(original.joinpath(*relative_parts(name)))
            mode = stat.S_IMODE(directory.stat().st_mode)
            directory.rmdir()
            removed_dirs.append((directory, mode))
        for name in changes["modified"]:
            path = absolute_path(original.joinpath(*relative_parts(name)))
            replace_file(path, actual[name], originals[name])
            touched.append(name)
        for name in changes["added"]:
            for parent in parents(name):
                directory = absolute_path(original.joinpath(*relative_parts(parent)))
                entry = inspect(directory, missing=True)
                if entry is None:
                    directory.mkdir()
                    created_dirs.append(directory)
                elif not stat.S_ISDIR(entry.st_mode):
                    raise CodeVeilError(f"Expected a directory: {directory}")
            path = absolute_path(original.joinpath(*relative_parts(name)))
            with path.open("xb") as handle:
                written.append(path)
                handle.write(actual[name])
            prior = state["restored"]["files"][name][2]
            if prior in originals:
                shutil.copymode(originals[prior], path)
    except BaseException:
        try:
            for path in reversed(written):
                path = absolute_path(path)
                if os.name == "nt":
                    path.chmod(stat.S_IWRITE | stat.S_IREAD)
                path.unlink()
            for directory in reversed(created_dirs):
                absolute_path(directory).rmdir()
            for directory, mode in reversed(removed_dirs):
                absolute_path(directory).mkdir()
                directory.chmod(mode)
            for name in reversed(touched):
                saved = originals[name]
                path = absolute_path(original.joinpath(*relative_parts(name)))
                replace_file(path, read_file(saved), saved, restore_attributes=True)
        except (OSError, CodeVeilError) as error:
            raise CodeVeilError(f"Rollback failed: {error}. Original files are backed up at {backup}") from error
        remove_backup(backup)
        raise
    try:
        remove_backup(backup)
    except OSError as error:
        raise CodeVeilError(f"Apply succeeded; backup cleanup failed at {backup}") from error
