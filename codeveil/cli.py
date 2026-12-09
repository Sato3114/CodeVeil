"""CodeVeil command-line entry point."""
import argparse
import sys

import yaml

from . import scanner, workspace
from .config import Config
from .dictionary import CodeVeilError
from .verifier import absolute_path, isolated


def parser():
    root = argparse.ArgumentParser(prog="codeveil")
    root.add_argument("--config-dir", default=".codeveil", help="private configuration directory")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="create private settings and an empty dictionary")

    scan = commands.add_parser("scan", help="report C candidates and parser diagnostics")
    scan.add_argument("--format", choices=("json", "csv"), default="json")
    scan.add_argument("--output", help="new report file outside the source tree")

    export = commands.add_parser("export", help="create a pseudonymized tree")
    export.add_argument("parent", help="existing parent directory for the exported tree")

    restore = commands.add_parser("restore", help="restore the edited tree to a new location")
    restore.add_argument("edited", help="edited export root")
    restore.add_argument("parent", help="existing parent directory for the restored tree")
    restore.add_argument("--include", action="append", default=[], metavar="PATH",
                         help="permit an added or renamed path in the edited tree; repeatable")
    restore.add_argument("--rename", action="append", nargs=2, default=[],
                         metavar=("OLD", "NEW"),
                         help="permit a renamed path and carry over its content settings")
    restore.add_argument("--preserve", action="append", default=[], metavar="PATH",
                         help="preserve content of an added path; repeatable")

    for name, help_text in (("diff", "show changes against the original"),
                            ("apply", "explicitly apply verified changes to the original")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("restored", help="root produced by restore")
    return root


def main(argv=None):
    arguments = parser()
    args = arguments.parse_args(argv)
    try:
        if args.command == "init":
            workspace.init(args.config_dir)
            return 0
        config = Config.load(args.config_dir)
        if args.command == "scan":
            report = scanner.format_report(scanner.scan(config), args.format)
            if args.output:
                path = absolute_path(args.output)
                isolated(path, config.original)
                with path.open("xb") as handle:
                    handle.write(report.encode("utf-8"))
            else:
                write_utf8(report)
        elif args.command == "export":
            print(workspace.export(config, args.parent))
        elif args.command == "restore":
            print(workspace.restore(config, args.edited, args.parent, args.include, args.preserve,
                                    args.rename))
        elif args.command == "diff":
            write_utf8("".join(workspace.diff(config, args.restored)))
        elif args.command == "apply":
            workspace.apply(config, args.restored)
        return 0
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError) as error:
        print(f"codeveil: {error}", file=sys.stderr)
        return 1


def write_utf8(text):
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(text.encode("utf-8"))
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    sys.exit(main())
