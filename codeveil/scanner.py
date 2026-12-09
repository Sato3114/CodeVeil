"""Tree-sitter C candidate inventory with source locations."""
import csv
import io
import json
import re
from collections import defaultdict

import tree_sitter_c
from tree_sitter import Language, Parser

from .transformer import decode
from .verifier import absolute_path, read_file, relative_parts

IDENTIFIERS = {"identifier", "field_identifier", "type_identifier", "statement_identifier"}
MACRO_DEFINITIONS = {"preproc_def", "preproc_function_def"}
WORDS = re.compile(r"[^\W_]+", re.UNICODE)
CASE_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def pieces(value):
    for match in WORDS.finditer(value):
        offset = match.start()
        for part in CASE_BOUNDARY.split(match[0]):
            yield part, offset
            offset += len(part)


def scan(config):
    parser = Parser(Language(tree_sitter_c.language()))
    occurrences = defaultdict(list)
    diagnostics = []

    def collect(value, category, path, line=None, column=None, *, tokens=True):
        if not value:
            return
        location = {"path": path, "line": line, "column": column}
        occurrences[category, value].append(location)
        if tokens:
            for token, offset in pieces(value):
                if token != value:
                    occurrences[category + "_part", token].append({
                        **location, "column": None if column is None else column + offset,
                    })

    collect(config.original.name, "project_name", ".")
    directories = set()
    for source in sorted(config.selected):
        parts = relative_parts(source)
        path = absolute_path(config.original.joinpath(*parts))
        data = read_file(path)
        for index, name in enumerate(parts[:-1], start=1):
            relative = "/".join(parts[:index])
            if relative not in directories:
                collect(name, "directory_name", relative)
                directories.add(relative)
        collect(parts[-1], "file_name", source)
        if path.suffix.lower() not in {".c", ".h"}:
            continue

        text, _ = decode(data, config.encoding)
        encoded = text.encode("utf-8")
        tree = parser.parse(encoded)
        # Tree-sitter columns are byte offsets. The report uses Unicode code points.
        def position(node):
            line, byte_column = node.start_point
            prefix = encoded[node.start_byte - byte_column:node.start_byte]
            return line + 1, len(prefix.decode("utf-8")) + 1

        macros = set()
        pending = [tree.root_node]
        while pending:
            node = pending.pop()
            if node.type in MACRO_DEFINITIONS:
                name = node.child_by_field_name("name")
                if name is not None:
                    macros.add(name.text.decode("utf-8"))
            pending.extend(reversed(node.children))

        pending = [(tree.root_node, None)]
        while pending:
            node, parent = pending.pop()
            kind = node.type
            if node.is_error or node.is_missing:
                line, column = position(node)
                diagnostics.append({"path": source, "line": line, "column": column,
                                    "message": f"{'Missing' if node.is_missing else 'Invalid'} {kind}"})
            category = None
            value = node.text.decode("utf-8") if not node.child_count or kind in (
                "string_literal", "system_lib_string", "comment"
            ) else ""
            if parent is not None and parent.type == "preproc_include" and (
                parent.child_by_field_name("path") == node
            ):
                category = "include_path"
                value = node.text.decode("utf-8")
            elif kind in IDENTIFIERS:
                is_macro = value in macros or (
                    parent is not None and (
                        parent.type == "preproc_defined" or
                        (parent.type == "preproc_ifdef" and parent.child_by_field_name("name") == node)
                    )
                )
                category = "macro" if is_macro else "identifier"
            elif kind == "comment":
                category = "comment"
            elif kind in {"string_literal", "system_lib_string"}:
                category = "string_literal"
            elif kind.startswith("#") or kind in {"preproc_arg", "preproc_directive"}:
                category = "preprocessor"
            if category:
                line, column = position(node)
                collect(value, category, source, line, column,
                        tokens="\n" not in value and "\r" not in value)
            # Descend into strings and includes for ERROR and missing nodes only.
            if category in {"include_path", "string_literal", "comment"}:
                if node.has_error:
                    for child in reversed(node.children):
                        if child.has_error or child.is_missing:
                            pending.append((child, node))
            else:
                pending.extend((child, node) for child in reversed(node.children))

    return {
        "candidates": [
            {"category": category, "value": value, "frequency": len(locations),
             "locations": locations}
            for (category, value), locations in sorted(occurrences.items())
        ],
        "diagnostics": diagnostics,
    }


def format_report(report, format_name):
    if format_name == "json":
        return json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(("category", "value", "frequency", "path", "line", "column", "message"))
    for candidate in report["candidates"]:
        for location in candidate["locations"]:
            writer.writerow((candidate["category"], candidate["value"], candidate["frequency"],
                             location["path"], location["line"], location["column"], ""))
    for item in report["diagnostics"]:
        writer.writerow(("parse_error", "", "", item["path"], item["line"], item["column"],
                         item["message"]))
    return buffer.getvalue()
