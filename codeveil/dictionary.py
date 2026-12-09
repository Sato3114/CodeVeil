"""Read and validate explicit, case-sensitive replacement pairs."""
import re
from dataclasses import dataclass
from pathlib import Path

import yaml


class CodeVeilError(ValueError):
    pass


class UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        keys = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in keys:
                raise CodeVeilError("YAML mapping keys must be unique strings")
            keys.add(key)
        return super().construct_mapping(node, deep=deep)


def load_yaml(path: Path):
    return yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueLoader)


@dataclass(frozen=True)
class Dictionary:
    forward: dict[str, str]

    @classmethod
    def load(cls, path: Path):
        pairs = load_yaml(path)
        if not isinstance(pairs, dict):
            raise CodeVeilError("Dictionary must be a mapping")
        for source, target in pairs.items():
            for term in (source, target):
                if not isinstance(term, str) or not term or any(c in term for c in "\r\n\0"):
                    raise CodeVeilError("Dictionary terms must be nonempty single-line strings")
        targets = list(pairs.values())
        if len(set(targets)) != len(targets):
            raise CodeVeilError("Dictionary has duplicate pseudonyms")
        if any(a in b or b in a for a in pairs for b in targets):
            raise CodeVeilError("Original terms and pseudonyms must not contain one another")
        return cls(pairs)

    def replacement(self, reverse=False):
        pairs = {v: k for k, v in self.forward.items()} if reverse else self.forward
        if not pairs:
            return lambda text: text
        regex = re.compile("|".join(map(re.escape, sorted(pairs, key=lambda x: (-len(x), x)))))
        return lambda text: regex.sub(lambda match: pairs[match[0]], text)
