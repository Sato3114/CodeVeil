"""Prepare, verify, and apply filesystem exchanges."""
import difflib
import json
import os
import shutil
import stat
import tempfile
import uuid
from functools import wraps
from pathlib import Path

from .config import DEFAULT_CONFIG
from .dictionary import CodeVeilError
from .review import Review
from .transformer import checked_reverse, decode
from .verifier import (
    SESSION_MARKER, absolute_path, check_layout, digest, inspect, is_link, isolated, portable_key,
    read_file, relative_parts, residual_findings,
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
    if state.get("version") != 3:
        raise CodeVeilError("Old session format; create a new export with --replace-session")
    if state["settings"] != settings_digest(config):
        raise CodeVeilError("Configuration or dictionary changed since export")
    return state


def verify_session(edited, session_id):
    try:
        marker = json.loads(read_file(edited / SESSION_MARKER).decode("utf-8"))
        if (
            not isinstance(marker, dict) or set(marker) != {"version", "session_id"}
            or type(marker["version"]) is not int or marker["version"] != 1
            or str(uuid.UUID(marker["session_id"])) != marker["session_id"]
        ):
            raise ValueError("Invalid marker")
    except (OSError, ValueError, AttributeError, TypeError) as error:
        raise CodeVeilError(f"Missing or invalid export session marker: {edited / SESSION_MARKER}") from error
    if marker["session_id"] != session_id:
        raise CodeVeilError("Edited tree belongs to a different export session")


def restore_path(path, config):
    parts = relative_parts(path)
    converted = [
        checked_reverse(part, config.dictionary, word_matches=config.word_matches) if config.flags.get(
            "file_names" if index == len(parts) - 1 else "directory_names"
        ) else part
        for index, part in enumerate(parts)
    ]
    for part in converted:
        validate_component(part)
    result = "/".join(converted)
    relative_parts(result)
    return result


def export_path(source, config, review):
    parts = relative_parts(source)
    output, kept = [], set()
    source_offset = output_offset = 0
    for index, part in enumerate(parts):
        final = index == len(parts) - 1
        enabled = config.flags.get("file_names" if final else "directory_names")
        location = "path:" + "/".join(parts[:index + 1])
        result, positions = review.convert(part, location, enabled, column_offset=source_offset)
        output.append(validate_component(result))
        kept.update((term, output_offset + position) for term, position in positions)
        source_offset += len(part) + 1
        output_offset += len(result) + 1
    name = "/".join(output)
    relative_parts(name)
    return name, kept


def write_files(root, files, *, session_id=None):
    root.mkdir(mode=0o700)
    try:
        fill_files(root, files)
        if session_id is not None:
            marker = {"version": 1, "session_id": session_id}
            with (root / SESSION_MARKER).open("xb") as handle:
                handle.write(json.dumps(marker).encode("utf-8") + b"\n")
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


def prepare_export(config, review, *, warn=None):
    selected = config.selected_files()
    if not selected:
        raise CodeVeilError("The export allow list selects no files")
    check_layout(selected)
    root_name = validate_component(config.original.name)
    root_name, kept = review.convert(root_name, "root", config.flags.get("root_name"))
    validate_component(root_name)
    relative_parts(root_name)
    findings = list(residual_findings(root_name, config.dictionary, config.approvals, "root", kept))

    baseline = {}
    files, manifest = {}, {}
    names = {source: export_path(source, config, review) for source in selected}
    exported_paths = {source: name for source, (name, _) in names.items()} if config.word_matches else None

    for source in selected:
        path = absolute_path(config.original.joinpath(*relative_parts(source)))
        raw = read_file(path)
        baseline[source] = digest(raw)
        try:
            text, codec = decode(raw, config.encoding_for(source))
        except (CodeVeilError, UnicodeError) as error:
            raise CodeVeilError(f"{source}: {error}") from error
        enabled = config.flags["content"] and not config.keeps_content(source)
        output, kept = review.convert(text, f"content:{source}", enabled)
        if warn is not None and source.lower().endswith((".c", ".h")):
            from .scanner import include_warnings

            for warning in include_warnings(
                text, output, config, source, content_enabled=enabled,
                exported_paths=exported_paths,
            ):
                warn(warning)
        try:
            encoded = output.encode(codec)
        except UnicodeEncodeError as error:
            raise CodeVeilError(f"{source}: replacement cannot be encoded as {codec}: {error}") from error
        decoded, _ = decode(encoded, codec)
        reversed_text = checked_reverse(decoded, config.dictionary, enabled, word_matches=config.word_matches)
        if reversed_text.encode(codec) != raw:
            raise CodeVeilError(f"Round-trip byte mismatch: {source}")

        name, path_kept = names[source]
        if name in files or restore_path(name, config) != source:
            raise CodeVeilError(f"Path transformation collision: {source}")
        findings.extend(residual_findings(name, config.dictionary, config.approvals, f"path:{name}", path_kept))
        findings.extend(residual_findings(output, config.dictionary, config.approvals, f"content:{name}", kept))
        files[name] = encoded
        manifest[name] = {"original": source, "encoding": codec, "transform": enabled,
                          "export_hash": digest(encoded)}

    check_layout(files)
    return root_name, files, manifest, baseline, findings


def review_export(config, *, details=False):
    if not config.word_matches:
        raise CodeVeilError("Set match_mode: words to review dictionary matches")
    review = Review(config)
    _, _, _, _, findings = prepare_export(config, review)
    return "\n".join(filter(None, (review.render(details=details), "\n".join(findings)))) or "No dictionary matches"


@exclusive_session
def export(config, parent, *, replace_session=False, warn=lambda message: None, report=None):
    if not replace_session and inspect(config.home / "state.json", missing=True) is not None:
        raise CodeVeilError("An export session already exists; use --replace-session")
    parent = absolute_path(parent)
    settings = settings_digest(config)
    review = Review(config)
    root_name, files, manifest, baseline, findings = prepare_export(config, review, warn=warn)
    pending = review.render("pending")
    if pending or findings:
        raise CodeVeilError("\n".join(filter(None, (
            f"Review required (run codeveil review):\n{pending}" if pending else "",
            "\n".join(findings),
        ))))
    destination = parent / root_name
    isolated(config.home, config.original, destination)
    if inspect(destination, missing=True) is not None:
        raise CodeVeilError(f"Destination already exists: {destination}")
    verify_original(config, {"original": str(config.original), "baseline": baseline})
    if settings != settings_digest(config):
        raise CodeVeilError("Original or configuration changed while exporting")
    session_id = str(uuid.uuid4())
    write_files(destination, files, session_id=session_id)
    try:
        save_state(config, {"version": 3, "original": str(config.original), "baseline": baseline,
                            "settings": settings, "session_id": session_id, "files": manifest})
    except BaseException:
        shutil.rmtree(destination)
        raise
    if report is not None and review.groups:
        report(review.render())
    return destination


def workspace_files(root, *, session_marker=False):
    paths, seen = {}, {}
    for path, is_dir in walk(root, edited=True, session_marker=session_marker):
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
    verify_session(edited, state["session_id"])
    paths = workspace_files(edited, session_marker=True)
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
        try:
            original = restore_path(name, config)
        except CodeVeilError as error:
            raise CodeVeilError(f"{name}: cannot restore path: {error}") from error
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
        result = checked_reverse(text, config.dictionary, enabled, word_matches=config.word_matches)
        output_codec = codec or detected
        if original in restored:
            raise CodeVeilError(f"Restored path collides: {original}")
        try:
            restored[original] = result.encode(output_codec)
        except UnicodeEncodeError as error:
            raise CodeVeilError(
                f"{name}: restored content cannot be encoded as {output_codec}: {error}"
            ) from error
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
            return decode(raw, explicit)
        text, detected = decode(raw, codec)
        if (entry and codec == "cp932" and digest(raw) != entry["export_hash"]
                and not raw.isascii() and decode(raw)[1] != codec):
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
            read_file(absolute_path(config.original.joinpath(*relative_parts(name))))
            if name in old_entries else b""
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


def fingerprint(content_hash, entry):
    return (content_hash, entry.st_dev, entry.st_ino, entry.st_mode, entry.st_mtime_ns)


def check_file(path, expected):
    absolute_path(path)
    try:
        entry = inspect(path, missing=True)
        if expected is None:
            matches = entry is None
        elif entry is None:
            matches = False
        else:
            content_hash = digest(read_file(path))
            matches = (
                content_hash == expected if isinstance(expected, str)
                else fingerprint(content_hash, entry) == expected
            )
    except FileNotFoundError:
        matches = False
    if not matches:
        raise CodeVeilError(f"Original file changed or destination is occupied: {path}")


def replace_file(path, data, attributes, *, expected, restore_attributes=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        temporary.write_bytes(data)
        if restore_attributes:
            shutil.copystat(attributes, temporary)
        else:
            shutil.copymode(attributes, temporary)
        after = fingerprint(digest(data), temporary.stat())
        check_file(path, expected)
        temporary.replace(path)
        return after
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
            {"original": str(original), **changes, "retired_directories": retiring,
             "before": {name: state["baseline"][name]
                        for name in changes["modified"] + changes["deleted"]},
             "after": {name: digest(actual[name])
                       for name in changes["added"] + changes["modified"]}}, indent=2
        ).encode("utf-8"))
        verify_original(config, state)
        if validate_targets(config, state, actual) != retiring:
            raise CodeVeilError("Original directory layout changed while preparing apply")
    except BaseException:
        remove_backup(backup)
        raise

    touched, written, created_dirs, removed_dirs = {}, {}, {}, {}
    try:
        for name in changes["deleted"]:
            path = absolute_path(original.joinpath(*relative_parts(name)))
            check_file(path, state["baseline"][name])
            path.unlink()
            touched[name] = None
        for name in retiring:
            directory = absolute_path(original.joinpath(*relative_parts(name)))
            mode = stat.S_IMODE(inspect(directory).st_mode)
            directory.rmdir()
            removed_dirs[directory] = mode
        for name in changes["modified"]:
            path = absolute_path(original.joinpath(*relative_parts(name)))
            touched[name] = replace_file(path, actual[name], originals[name],
                                         expected=state["baseline"][name])
        for name in changes["added"]:
            for parent in parents(name):
                directory = absolute_path(original.joinpath(*relative_parts(parent)))
                entry = inspect(directory, missing=True)
                if entry is None:
                    directory.mkdir()
                    info = inspect(directory)
                    created_dirs[directory] = (info.st_dev, info.st_ino)
                elif not stat.S_ISDIR(entry.st_mode):
                    raise CodeVeilError(f"Expected a directory: {directory}")
            path = absolute_path(original.joinpath(*relative_parts(name)))
            with path.open("xb") as handle:
                written[path] = fingerprint(digest(b""), inspect(path))
                handle.write(actual[name])
                handle.flush()
            entry = inspect(path)
            # Compare with the identity of the file created by the exclusive open.
            written[path] = (
                digest(actual[name]), *written[path][1:3], entry.st_mode, entry.st_mtime_ns
            )
            prior = state["restored"]["files"][name][2]
            if prior in originals:
                check_file(path, written[path])
                shutil.copymode(originals[prior], path)
                written[path] = fingerprint(digest(actual[name]), inspect(path))
    except BaseException as error:
        failures = rollback(original, originals, touched, written, created_dirs, removed_dirs)
        if failures:
            raise CodeVeilError(
                f"Apply interrupted: {error}\nRollback failed:\n" + "\n".join(failures)
                + f"\nOriginal files are backed up at {backup}"
            ) from error
        remove_backup(backup)
        raise
    try:
        remove_backup(backup)
    except OSError as error:
        raise CodeVeilError(f"Apply succeeded; backup cleanup failed at {backup}") from error



def rollback(original, originals, touched, written, created_dirs, removed_dirs):
    failures = []
    for path, expected in reversed(written.items()):
        try:
            check_file(path, expected)
            if os.name == "nt":
                path.chmod(stat.S_IWRITE | stat.S_IREAD)
            path.unlink()
        except (OSError, CodeVeilError) as error:
            failures.append(f"{path}: {error}")
    for directory, identity in reversed(created_dirs.items()):
        try:
            entry = inspect(absolute_path(directory))
            if (entry.st_dev, entry.st_ino) != identity:
                raise CodeVeilError("Directory changed after apply")
            directory.rmdir()
        except (OSError, CodeVeilError) as error:
            failures.append(f"{directory}: {error}")
    for directory, mode in reversed(removed_dirs.items()):
        try:
            absolute_path(directory).mkdir()
            directory.chmod(mode)
        except (OSError, CodeVeilError) as error:
            failures.append(f"{directory}: {error}")
    for name, expected in reversed(touched.items()):
        try:
            saved = originals[name]
            path = absolute_path(original.joinpath(*relative_parts(name)))
            replace_file(path, read_file(saved), saved, expected=expected, restore_attributes=True)
        except (OSError, CodeVeilError) as error:
            failures.append(f"{name}: {error}")
    return failures
