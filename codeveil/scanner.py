"""Tree-sitter C candidate inventory with source locations."""
import csv
import io
import json
import posixpath
import re
from collections import defaultdict

import tree_sitter_c
from tree_sitter import Language, Parser

from .selector import pieces
from .transformer import decode
from .verifier import absolute_path, read_file, relative_parts

IDENTIFIERS = {"identifier", "field_identifier", "type_identifier", "statement_identifier"}
MACRO_DEFINITIONS = {"preproc_def", "preproc_function_def"}
def include_references(text, parser):
    pending = [parser.parse(text.encode("utf-8")).root_node]
    while pending:
        node = pending.pop()
        if node.type != "preproc_include":
            pending.extend(reversed(node.named_children))
            continue
        path = node.child_by_field_name("path")
        if path is None or path.type not in {"system_lib_string", "string_literal"}:
            continue
        reference = path.text.decode("utf-8")
        if len(reference) >= 2 and (reference[0], reference[-1]) in {('"', '"'), ("<", ">")}:
            yield path.start_point.row + 1, reference


def include_warnings(text, output, config, source, *, content_enabled, exported_paths=None):
    directory_names = config.flags.get("directory_names")
    file_names = config.flags.get("file_names")
    if not config.dictionary.forward or (text == output and not (directory_names or file_names)):
        return
    parser = Parser(Language(tree_sitter_c.language()))
    before_refs = dict(include_references(text, parser))
    if not before_refs:
        return
    after_refs = before_refs if text == output else dict(include_references(output, parser))
    replace = config.dictionary.replacement() if exported_paths is None else None
    for line, before in before_refs.items():
        after = after_refs.get(line)
        if exported_paths is None:
            parts = re.split(r"([/\\])", before[1:-1])
            if directory_names:
                parts[:-1:2] = [replace(part) for part in parts[:-1:2]]
            if file_names:
                parts[-1] = replace(parts[-1])
            expected = before[0] + "".join(parts) + before[-1]
        else:
            literal = before[1:-1].replace("\\", "/")
            local = posixpath.normpath(posixpath.join(posixpath.dirname(source), literal))
            expected = before
            if before[0] == '"' and local in exported_paths:
                target = posixpath.relpath(exported_paths[local], posixpath.dirname(exported_paths[source]) or ".")
                expected = before[0] + target + before[-1]
            elif literal in exported_paths:
                expected = before[0] + exported_paths[literal] + before[-1]
            if "\\" in before[1:-1] and "/" not in before[1:-1]:
                expected = expected.replace("/", "\\")
        if after == expected:
            continue
        if after is None:
            reason = "the transformed text has no recognized literal include at this line"
            after_display = "<unrecognized>"
        elif content_enabled:
            reason = "directory and file name settings imply a different reference"
            after_display = repr(after)
        else:
            reason = "content is preserved or disabled while path name transformation is enabled"
            after_display = repr(after)
        change = "changed" if before != after else "unchanged"
        yield (f"{source}:{line}: include path {change}: {before!r} -> {after_display}; "
               f"{reason} (estimated path: {expected!r})")


def scan(config, *, scan_text=False):
    parser = Parser(Language(tree_sitter_c.language()))
    occurrences = defaultdict(list)
    diagnostics = []
    macros, identifiers = set(), []

    def collect(value, category, path, line=None, column=None, *, tokens=True):
        if not value:
            return
        location = {"path": path, "line": line, "column": column}
        occurrences[category, value].append(location)
        if tokens:
            for token, offset in pieces(value):
                if token != value:
                    prefix = value[:offset]
                    lines = prefix.count("\n")
                    token_column = (
                        None if column is None else
                        len(prefix.rsplit("\n", 1)[-1]) + 1 if lines else column + offset
                    )
                    occurrences[category + "_part", token].append({
                        **location,
                        "line": None if line is None else line + lines,
                        "column": token_column,
                    })

    collect(config.original.name, "project_name", ".")
    directories = set()
    for source in config.selected_files():
        parts = relative_parts(source)
        path = absolute_path(config.original.joinpath(*parts))
        for index, name in enumerate(parts[:-1], start=1):
            relative = "/".join(parts[:index])
            if relative not in directories:
                collect(name, "directory_name", relative)
                directories.add(relative)
        collect(parts[-1], "file_name", source)
        is_c = path.suffix.lower() in {".c", ".h"}
        if not is_c and not scan_text:
            continue
        text, _ = decode(read_file(path), config.encoding_for(source))
        if not is_c:
            for line, content in enumerate(text.split("\n"), start=1):
                for token, offset in pieces(content):
                    collect(token, "text", source, line, offset + 1, tokens=False)
            continue
        encoded = text.encode("utf-8")
        tree = parser.parse(encoded)
        # Tree-sitter columns are byte offsets. The report uses Unicode code points.
        def position(node):
            line, byte_column = node.start_point
            prefix = encoded[node.start_byte - byte_column:node.start_byte]
            return line + 1, len(prefix.decode("utf-8")) + 1

        pending = [(tree.root_node, None)]
        while pending:
            node, parent = pending.pop()
            kind = node.type
            if node.is_error or node.is_missing:
                line, column = position(node)
                diagnostics.append({"path": source, "line": line, "column": column,
                                    "message": f"{'Missing' if node.is_missing else 'Invalid'} {kind}"})
            if kind in MACRO_DEFINITIONS:
                name = node.child_by_field_name("name")
                if name is not None:
                    macros.add(name.text.decode("utf-8"))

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
                is_macro = parent is not None and (
                    parent.type == "preproc_defined" or
                    (parent.type == "preproc_ifdef" and parent.child_by_field_name("name") == node)
                )
                if is_macro:
                    category = "macro"
                else:
                    identifiers.append((value, source, *position(node)))
            elif kind == "comment":
                category = "comment"
            elif kind in {"string_literal", "system_lib_string"}:
                category = "string_literal"
            elif kind.startswith("#") or kind in {"preproc_arg", "preproc_directive"}:
                category = "preprocessor"
            if category:
                line, column = position(node)
                collect(value, category, source, line, column,
                        tokens=category == "comment" or "\n" not in value)
            # Descend into strings and includes for ERROR and missing nodes only.
            if category in {"include_path", "string_literal", "comment"}:
                if node.has_error:
                    for child in reversed(node.children):
                        if child.has_error or child.is_missing:
                            pending.append((child, node))
            else:
                pending.extend((child, node) for child in reversed(node.children))

    for value, source, line, column in identifiers:
        collect(value, "macro" if value in macros else "identifier", source, line, column)

    return {
        "candidates": [
            {"category": category, "value": value, "frequency": len(locations),
             "locations": locations}
            for (category, value), locations in sorted(occurrences.items())
        ],
        "diagnostics": diagnostics,
    }


def csv_cell(value):
    if isinstance(value, str) and (
        value.startswith(("\t", "\r", "\n"))
        or value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))
    ):
        return "'" + value
    return value


def format_report(report, format_name):
    if format_name == "json":
        return json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(("category", "value", "frequency", "path", "line", "column", "message"))
    for candidate in report["candidates"]:
        for location in candidate["locations"]:
            writer.writerow((candidate["category"], csv_cell(candidate["value"]), candidate["frequency"],
                             csv_cell(location["path"]), location["line"], location["column"], ""))
    for item in report["diagnostics"]:
        writer.writerow(("parse_error", "", "", csv_cell(item["path"]), item["line"], item["column"],
                         csv_cell(item["message"])))
    return buffer.getvalue()
