"""Classify literal dictionary matches and report the decisions locally."""
import json
import re
import unicodedata
from bisect import bisect_right
from collections import defaultdict

from .dictionary import CodeVeilError
from .selector import pieces
from .transformer import checked_forward


def find_matches(text, terms):
    folded = text.casefold()
    # Case folding can expand one character. Accept only spans that start and
    # end at an original character boundary, and keep the original spelling.
    offsets = None
    if not text.isascii():
        offsets = {0: 0}
        position = 0
        for index, character in enumerate(text, 1):
            position += len(character.casefold())
            offsets[position] = index
    by_fold = defaultdict(list)
    for term in sorted(terms):
        by_fold[term.casefold()].append(term)
    for needle, originals in by_fold.items():
        start = folded.find(needle)
        while start >= 0:
            end = start + len(needle)
            if offsets is None or (start in offsets and end in offsets):
                left, right = (start, end) if offsets is None else (offsets[start], offsets[end])
                spelling = text[left:right]
                yield left, right, spelling if spelling in originals else originals[0], spelling
            start = folded.find(needle, start + 1)


def token_character(character):
    return character.isalnum() or character == "_" or unicodedata.category(character).startswith("M")


class Review:
    def __init__(self, config):
        self.config = config
        self.groups = defaultdict(dict)

    def convert(self, text, location, enabled=True, *, column_offset=0):
        dictionary = self.config.dictionary
        if not self.config.word_matches:
            return checked_forward(text, dictionary, enabled), set()
        pairs = dictionary.forward
        if not pairs:
            return text, set()
        if enabled and any(alias in text for alias in pairs.values()):
            raise CodeVeilError(f"{location}: existing text collides with a pseudonym")
        matches = sorted(find_matches(text, pairs), key=lambda hit: (hit[0], -hit[1], hit[2]))
        if not matches:
            return text, set()

        words = list(pieces(text))
        starts = {offset for _, offset in words}
        ends = {offset + len(word) for word, offset in words}
        lines = [0, *(m.end() for m in re.finditer(r"\r\n?|\n", text))]
        output, decisions, accounted = [], [], set()
        replacement_starts, replacement_ends = [], []
        cursor = delta = 0
        for start, end, term, spelling in matches:
            if start < cursor or (not enabled and spelling == term):
                continue
            left = start
            while left and token_character(text[left - 1]):
                left -= 1
            right = end
            while right < len(text) and token_character(text[right]):
                right += 1
            token = text[left:right]
            line = bisect_right(lines, start)
            line_start = lines[line - 1]
            line_end = lines[line] if line < len(lines) else len(text)
            context = text[line_start:line_end].rstrip("\r\n")
            column = start - line_start + 1 + column_offset
            at_start = start == left or text[start] == "_" or (
                start in starts and not unicodedata.category(text[start - 1]).startswith("M")
            )
            at_end = end == right or text[end - 1] == "_" or (
                end in ends and not unicodedata.category(text[end]).startswith("M")
            )
            automatic = spelling == term and at_start and at_end
            key = (location, term, token, spelling)
            action = "automatic" if automatic else self.config.reviewed.get(
                (*key, context), self.config.reviewed.get((*key, None), "pending")
            )
            decisions.append((start, end, key, action, line, column, context, delta))
            if action in ("automatic", "replace"):
                output.extend((text[cursor:start], pairs[term]))
                replacement_starts.append(start)
                replacement_ends.append(end)
                cursor = end
                delta += len(pairs[term]) - len(spelling)

        result = "".join(output) + text[cursor:]
        if enabled and dictionary.replacement(reverse=True)(result) != text:
            raise CodeVeilError(f"{location}: replacement cannot be reversed")
        # Pending matches already block export and appear in the review report.
        # Exempt only unchanged spans here, so newly formed matches still block.
        for start, end, key, action, line, column, context, delta in decisions:
            if action in ("pending", "keep"):
                index = bisect_right(replacement_ends, start)
                if index < len(replacement_starts) and replacement_starts[index] < end:
                    if replacement_starts[index] <= start and end <= replacement_ends[index]:
                        continue
                elif key[1] == key[3]:
                    accounted.add((key[1], start + delta))
            self.groups[(*key, action)][(line, column)] = context
        return result, accounted

    def render(self, action=None, *, details=False):
        rows = []
        for (location, term, token, spelling, status), positions in sorted(self.groups.items()):
            if action is not None and status != action:
                continue
            first = next(iter(positions))
            reason = f" (case variant {spelling!r})" if spelling != term else ""
            if status in ("automatic", "replace"):
                reason = f" -> {self.config.dictionary.forward[term]!r}"
            rows.append(f"{status} {location}:{first[0]}:{first[1]} ({len(positions)}): "
                        f"{term!r} in {token!r}{reason}")
            entry = {"location": location, "term": term, "token": token, "action": "pending"}
            if spelling != term:
                entry["spelling"] = spelling
            if status == "pending" and not details:
                rows.append(f"  - {json.dumps(entry, ensure_ascii=False)}")
            shown = set()
            for (line, column), context in (positions.items() if details else list(positions.items())[:3]):
                preview = context if details else context[max(0, column - 37):column + 36] or context
                rows.append(f"  {line}:{column} {preview!r}")
                if status == "pending" and details and context not in shown:
                    scoped = {**entry, "context": context}
                    rows.append(f"  - {json.dumps(scoped, ensure_ascii=False)}")
                    shown.add(context)
        return "\n".join(rows)
