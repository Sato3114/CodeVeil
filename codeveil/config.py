"""Workspace configuration stored outside projects and exchange trees."""
from dataclasses import dataclass
from pathlib import Path

from .dictionary import CodeVeilError, Dictionary, load_yaml
from .verifier import absolute_path, isolated, read_file, relative_parts

FLAGS = ("content", "root_name", "directory_names", "file_names")
DEFAULT_CONFIG = """# Paths inside the original project use forward slashes.
original: ""
allow: []
exclude: []
preserve: []
# null detects UTF-8 first and falls back to CP932.
encoding: null
transform:
  content: true
  root_name: false
  directory_names: false
  file_names: false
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
    flags: dict
    approvals: dict
    dictionary: Dictionary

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
            "approved_residuals",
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
                relative_parts(value)
            if len(values) != len(set(values)):
                raise CodeVeilError(f"Duplicate file paths in {key}")
            selections[key] = values
        if not set(selections["preserve"]) <= set(selections["allow"]):
            raise CodeVeilError("preserve entries must be on the allow list")
        flags = raw.get("transform", {})
        if (not isinstance(flags, dict) or set(flags) - set(FLAGS)
                or any(type(value) is not bool for value in flags.values())):
            raise CodeVeilError("Invalid transform settings")
        encoding = raw.get("encoding")
        if encoding not in (None, "utf-8", "cp932"):
            raise CodeVeilError("encoding must be null, utf-8, or cp932")
        rules = Dictionary.load(dictionary)
        approvals = raw.get("approved_residuals", {})
        if not isinstance(approvals, dict):
            raise CodeVeilError("Invalid approved_residuals mapping")
        for location, terms in approvals.items():
            kind, separator, path = location.partition(":")
            if location != "root":
                if kind not in ("content", "path") or not separator:
                    raise CodeVeilError("Invalid residual approval location")
                relative_parts(path)
            if not isinstance(terms, list) or any(
                not isinstance(term, str) or term not in rules.forward for term in terms
            ):
                raise CodeVeilError("Residual approvals must list exact dictionary originals")
        return cls(home, original_path, tuple(selections["allow"]),
                   frozenset(selections["exclude"]), frozenset(selections["preserve"]),
                   encoding, {"content": True, **flags}, approvals, rules)

    @property
    def selected(self):
        return tuple(path for path in self.allowed if path not in self.excluded)
