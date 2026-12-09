"""Portable path rules, link checks, and tree fingerprints."""
import hashlib
import os
import re
import stat
import unicodedata
from pathlib import Path

from .dictionary import CodeVeilError

RESERVED = {".git", ".svn", ".hg", ".bzr", "_svn", ".gitignore", ".gitattributes",
            ".gitmodules", ".hgignore", ".codeveil", "codeveil.yaml", "dictionary.yaml",
            "state.json"}


def portable_key(component):
    return unicodedata.normalize("NFC", component.casefold())


def private_name(component):
    return portable_key(component).rstrip(" .") in RESERVED


def validate_component(component):
    if (
        not component or component in {".", ".."} or component.endswith((" ", "."))
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', component)
        or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])",
                        component.split(".")[0].rstrip(" "))
        or any(unicodedata.category(c) == "Cs" for c in component)
    ):
        raise CodeVeilError(f"Unsafe or nonportable path component: {component!r}")
    return component


def relative_parts(path):
    if not isinstance(path, str):
        raise CodeVeilError("Expected a relative path string")
    parts = tuple(validate_component(item) for item in path.split("/"))
    if any(private_name(item) for item in parts):
        raise CodeVeilError(f"Private path is reserved: {path}")
    return parts


def check_layout(paths):
    seen = {}
    for path in sorted(paths):
        parts = relative_parts(path)
        for end in range(1, len(parts) + 1):
            prefix = parts[:end]
            key = tuple(map(portable_key, prefix))
            entry = prefix, end == len(parts)
            previous = seen.setdefault(key, entry)
            if previous != entry:
                raise CodeVeilError(f"Portable path collision: {path}")


def inspect(path, *, missing=False):
    try:
        entry = path.lstat()
    except FileNotFoundError:
        if missing:
            return None
        raise
    attributes = getattr(entry, "st_file_attributes", 0)
    if stat.S_ISLNK(entry.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise CodeVeilError(f"Link or reparse point is forbidden: {path}")
    if not (stat.S_ISDIR(entry.st_mode) or stat.S_ISREG(entry.st_mode)):
        raise CodeVeilError(f"Unsupported filesystem entry: {path}")
    return entry


def absolute_path(value):
    path = Path(value)
    if ".." in path.parts:
        raise CodeVeilError(f"Parent traversal is forbidden: {path}")
    path = path.absolute()
    for parent in reversed(path.parents):
        entry = inspect(parent)
        if not stat.S_ISDIR(entry.st_mode):
            raise CodeVeilError(f"Expected a directory: {parent}")
    inspect(path, missing=True)
    return path


def isolated(*paths):
    for index, path in enumerate(paths):
        key = tuple(map(portable_key, path.parts))
        for other in paths[:index]:
            other_key = tuple(map(portable_key, other.parts))
            length = min(len(key), len(other_key))
            if key[:length] == other_key[:length]:
                raise CodeVeilError("Workspace paths must be disjoint")


def walk(root, *, private=False, reject_private=False):
    if not stat.S_ISDIR(inspect(root).st_mode):
        raise CodeVeilError(f"Expected a directory: {root}")
    pending = [root]
    while pending:
        for path in sorted(pending.pop().iterdir()):
            if private_name(path.name) and not private:
                if reject_private:
                    raise CodeVeilError(f"Private entry in workspace: {path.relative_to(root)}")
                continue
            entry = inspect(path)
            is_dir = stat.S_ISDIR(entry.st_mode)
            yield path, is_dir
            if is_dir:
                pending.append(path)


def read_file(path):
    entry = inspect(path)
    if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
        raise CodeVeilError(f"Expected a regular file without hard links: {path}")
    return path.read_bytes()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(root):
    entries = {}
    for path, is_dir in walk(root):
        relative = path.relative_to(root).as_posix()
        if is_dir:
            entries[relative] = ["directory", path.stat().st_mode & 0o777]
        else:
            entries[relative] = [digest(read_file(path)), path.stat().st_mode & 0o777]
    return entries


def require_residual_approval(text, dictionary, approved, location):
    for term in dictionary.forward:
        if term in text and term not in approved.get(location, ()):
            raise CodeVeilError(f"Unapproved original term remains at {location}")
