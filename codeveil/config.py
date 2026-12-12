"""Workspace configuration stored outside projects and exchange trees."""
import re
from dataclasses import dataclass
from pathlib import Path

from .dictionary import CodeVeilError, Dictionary, load_yaml
from .verifier import absolute_path, isolated, read_file, relative_parts, walk

FLAGS = ("content", "root_name", "directory_names", "file_names")
DEFAULT_CONFIG = """# Paths inside the original project use forward slashes.
original: ""
allow: []
exclude: []
preserve: []
# null detects UTF-8 first and falls back to CP932.
encoding: null
encoding_overrides: {}
transform:
  content: true
  root_name: false
  directory_names: false
  file_names: false
match_mode: words
reviewed_matches: []
# Keys are output locations such as "content:src/main.c", "path:src/main.c",
# or "root". Values are lists of exact dictionary originals to permit there.
approved_residuals: {}
"""


@dataclass(frozen=True)
class Config:
    home: Path
    original: Path
    allowed: tuple
    excluded: frozenset
    preserved: frozenset
    encoding: str | None
    encoding_overrides: tuple
    flags: dict
    approvals: dict
    dictionary: Dictionary
    word_matches: bool
    reviewed: dict

    @classmethod
    def load(cls, directory):
        home = absolute_path(directory)
        settings = home / "codeveil.yaml"
        dictionary = home / "dictionary.yaml"
        read_file(settings)
        read_file(dictionary)
        raw = load_yaml(settings)
        if not isinstance(raw, dict) or set(raw) - {
            "original", "allow", "exclude", "preserve", "encoding", "transform",
            "approved_residuals", "encoding_overrides", "match_mode", "reviewed_matches",
        }:
            raise CodeVeilError("Invalid configuration keys")
        if not isinstance(raw.get("original"), str) or not raw["original"]:
            raise CodeVeilError("Set original in codeveil.yaml")
        original_path = absolute_path(home / raw["original"])
        isolated(home, original_path)
        selections = {}
        for key in ("allow", "exclude", "preserve"):
            values = raw.get(key, [])
            if not isinstance(values, list):
                raise CodeVeilError(f"{key} must be a list of relative file paths")
            for value in values:
                compile_pattern(value)
            if len(values) != len(set(values)):
                raise CodeVeilError(f"Duplicate file paths in {key}")
            selections[key] = tuple((value, compile_pattern(value)) for value in values)
        flags = raw.get("transform", {})
        if (not isinstance(flags, dict) or set(flags) - set(FLAGS)
                or any(type(value) is not bool for value in flags.values())):
            raise CodeVeilError("Invalid transform settings")
        encoding = raw.get("encoding")
        if encoding not in (None, "utf-8", "utf-8-sig", "cp932"):
            raise CodeVeilError("encoding must be null, utf-8, utf-8-sig, or cp932")
        overrides = raw.get("encoding_overrides", {})
        if not isinstance(overrides, dict) or any(
            value not in ("utf-8", "utf-8-sig", "cp932") for value in overrides.values()
        ):
            raise CodeVeilError("Invalid encoding_overrides mapping")
        encoding_overrides = tuple(
            (pattern, compile_pattern(pattern), codec) for pattern, codec in overrides.items()
        )
        rules = Dictionary.load(dictionary)
        mode = raw.get("match_mode", "substring")
        if mode not in ("words", "substring"):
            raise CodeVeilError("match_mode must be words or substring")
        reviewed = {}
        entries = raw.get("reviewed_matches", [])
        if not isinstance(entries, list) or (entries and mode != "words"):
            raise CodeVeilError("reviewed_matches must be a list and requires match_mode: words")
        for entry in entries:
            required = {"location", "term", "token", "action"}
            if (not isinstance(entry, dict) or not required <= entry.keys()
                    or entry.keys() - required - {"context", "spelling"}
                    or not all(isinstance(value, str) for value in entry.values())):
                raise CodeVeilError("A reviewed match requires location, term, token, and action")
            location, term, token, action = (entry[key] for key in ("location", "term", "token", "action"))
            spelling = entry.get("spelling", term)
            context = entry.get("context")
            validate_location(location)
            key = (location, term, token, spelling, context)
            if spelling != term and action == "replace":
                raise CodeVeilError("Add the exact spelling to the dictionary with its own pseudonym")
            if (term not in rules.forward or spelling.casefold() != term.casefold() or spelling not in token
                    or any(c in token for c in "\r\n\0")
                    or (context is not None and (token not in context or any(c in context for c in "\r\n\0")))
                    or action not in ("pending", "keep", "replace") or key in reviewed):
                raise CodeVeilError("Invalid or duplicate reviewed match")
            reviewed[key] = action
        approvals = raw.get("approved_residuals", {})
        if not isinstance(approvals, dict):
            raise CodeVeilError("Invalid approved_residuals mapping")
        for location, terms in approvals.items():
            validate_location(location)
            if not isinstance(terms, list) or any(
                not isinstance(term, str) or term not in rules.forward for term in terms
            ):
                raise CodeVeilError("Residual approvals must list exact dictionary originals")
        return cls(home, original_path, selections["allow"], selections["exclude"],
                   selections["preserve"], encoding, encoding_overrides,
                   {"content": True, **flags}, approvals, rules, mode == "words", reviewed)

    def matches(self, path):
        return (any(regex.fullmatch(path) for _, regex in self.allowed)
                and not self.is_excluded(path))

    def is_excluded(self, path):
        return any(regex.fullmatch(path) for _, regex in self.excluded)

    def keeps_content(self, path):
        return any(regex.fullmatch(path) for _, regex in self.preserved)

    def encoding_for(self, path):
        matches = [(pattern, codec) for pattern, regex, codec in self.encoding_overrides
                   if regex.fullmatch(path)]
        for pattern, codec in matches:
            if pattern == path:
                return codec
        choices = {codec for _, codec in matches}
        if len(choices) > 1:
            raise CodeVeilError(f"Conflicting encoding overrides: {path}")
        return next(iter(choices), self.encoding)

    def selected_files(self):
        def excluded_tree(path):
            name = path.relative_to(self.original).as_posix()
            return any(pattern.endswith("/**") and regex.fullmatch(name)
                       for pattern, regex in self.excluded)

        names = set()
        for path, is_dir in walk(self.original, selection=True, skip_dir=excluded_tree):
            relative = path.relative_to(self.original).as_posix()
            if not is_dir and self.matches(relative):
                relative_parts(relative)
                names.add(relative)
        for name, _ in self.allowed:
            if "*" not in name and "?" not in name and name not in names and self.matches(name):
                raise CodeVeilError(f"Allow-listed file is missing or unsafe: {name}")
        return sorted(names)


def validate_location(location):
    if location != "root":
        kind, _, path = location.partition(":")
        if kind not in ("content", "path"):
            raise CodeVeilError("Invalid review or residual approval location")
        relative_parts(path)


def compile_pattern(pattern):
    if not isinstance(pattern, str):
        raise CodeVeilError("Expected a relative path pattern")
    relative_parts(pattern.replace("*", "x").replace("?", "x"))
    parts = pattern.split("/")
    if any("**" in part and part != "**" for part in parts):
        raise CodeVeilError("** must be a complete path component")
    # A trailing globstar can match zero components even after a literal directory.
    regex = ""
    for index, part in enumerate(parts):
        if part == "**":
            if index == len(parts) - 1:
                if regex.endswith("/"):
                    regex = regex[:-1] + "(?:/[^/]+)*"
                else:
                    regex += "(?:[^/]+/)*[^/]*"
            else:
                regex += "(?:[^/]+/)*"
        else:
            regex += "".join({"*": "[^/]*", "?": "[^/]"}.get(c, re.escape(c)) for c in part)
            if index < len(parts) - 1:
                regex += "/"
    return re.compile(regex)
