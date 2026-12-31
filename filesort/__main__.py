"""Command line entry points for preview and the native window."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict

from . import __version__
from .core.planner import FolderMode, Status, build_plan
from .core.config import read_config
from .core.profiles import load_profiles
from .core.rules import parse_rules


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="filesort", description="Local file sorting")
    parser.add_argument("--version", action="version", version=__version__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    gui = subcommands.add_parser("gui", help="Edit rules, preview, apply and undo")
    gui.add_argument("--rules", help="Version 1 rules JSON (default: user configuration)")
    gui.add_argument("--no-layer-shell", action="store_true", help="Use a normal drop window")
    preview = subcommands.add_parser("preview", help="Plan operations without changing any files")
    preview.add_argument("--rules", required=True, help="Version 1 rules JSON")
    preview.add_argument("--folders", choices=list(FolderMode), help="How to handle selected folders")
    preview.add_argument("sources", nargs="+", help="Local files or folders")
    args = parser.parse_args(argv)
    try:
        profiles = load_profiles() if args.rules is None else None
        path = profiles.path if profiles else args.rules
        document = profiles.document if profiles else read_config(path)
        rules = parse_rules(document)
        if args.command == "gui":
            try:
                from .ui.zone import load_layer_shell
                shell = None if args.no_layer_shell else load_layer_shell()
                from .ui.window import run
            except ImportError as exc:
                raise RuntimeError(f"GUI requires PyGObject, GTK 4.10+ and libadwaita 1.5+: {exc}") from exc
            return run(rules, path, document, shell, profiles)
        plan = build_plan(args.sources, rules, args.folders)
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"filesort: {exc}", file=sys.stderr)
        return 2
    print(json.dumps([asdict(entry) for entry in plan], ensure_ascii=True, indent=2))
    return 2 if any(entry.status in (Status.NEEDS_CHOICE, Status.ERROR) for entry in plan) else 0


if __name__ == "__main__":
    raise SystemExit(main())
