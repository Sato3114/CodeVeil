"""Choose content spans independently of replacement."""
import re

WORDS = re.compile(r"[^\W_]+")
CASE_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def pieces(value):
    for match in WORDS.finditer(value):
        offset = match.start()
        for part in CASE_BOUNDARY.split(match[0]):
            yield part, offset
            offset += len(part)


def spans(text: str, enabled: bool):
    if enabled:
        yield 0, len(text)
