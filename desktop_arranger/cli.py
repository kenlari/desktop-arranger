"""Command line interface for Desktop Arranger."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from . import __version__
from .desktop_icons import arrange_desktop_icons
from .planner import (
    CONFLICT_MODES,
    ApplyResult,
    Plan,
    UndoResult,
    apply_plan,
    build_plan,
    undo,
)
from .rules import ConfigError, Rules

APP_NAME = "desktop-arranger"


def default_desktop() -> Path:
    """Find the desktop folder, including the common OneDrive redirect."""
    if os.name == "nt":
        one_drive = os.environ.get("OneDrive")
        if one_drive:
            candidate = Path(one_drive) / "Desktop"
            if candidate.is_dir():
                return candidate
        profile = os.environ.get("USERPROFILE")
        if profile:
            candidate = Path(profile) / "Desktop"
            if candidate.is_dir():
                return candidate
    return Path.home() / "Desktop"


def default_journal_dir() -> Path:
    """Platform-appropriate place to keep undo journals."""
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"])
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / APP_NAME / "journals"


def latest_journal(target: Path) -> Path | None:
    """Return the most recent journal recorded for *target*, if any."""
    directory = default_journal_dir()
    if not directory.is_dir():
        return None
    candidates: list[Path] = []
    for path in directory.glob("*.json"):
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(document, dict) and document.get("target") == str(target):
            candidates.append(path)
    return max(candidates, key=lambda path: path.stat().st_mtime) if candidates else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=APP_NAME,
        description="Tidy a desktop by file type and project. Preview first, apply explicitly, undo anytime.",
        epilog=(
            "examples:\n"
            f"  {APP_NAME}                       preview your desktop\n"
            f"  {APP_NAME} --apply              move the files for real\n"
            f"  {APP_NAME} --undo              put everything back\n"
            f"  {APP_NAME} ~/Desktop --files-only --on-conflict rename --apply\n"
            f"  {APP_NAME} --include-shortcuts --apply     also group .lnk/.url shortcuts\n"
            f"  {APP_NAME} --apply --arrange-icons      also sort desktop icons (Windows)\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("path", nargs="?", help="folder to organize (default: your desktop)")
    parser.add_argument("--apply", action="store_true", help="actually move items (default: preview)")
    parser.add_argument("--undo", action="store_true", help="undo the most recent applied run")
    parser.add_argument("--journal", type=Path, help="specific journal file to undo")
    parser.add_argument("--config", type=Path, help="custom JSON rules file")
    parser.add_argument(
        "--files-only", action="store_true", help="leave existing folders where they are"
    )
    parser.add_argument(
        "--skip-shortcuts",
        action="store_true",
        help="leave .lnk/.url shortcuts where they are (default)",
    )
    parser.add_argument(
        "--include-shortcuts",
        action="store_false",
        dest="skip_shortcuts",
        help="also arrange .lnk/.url shortcuts",
    )
    parser.set_defaults(skip_shortcuts=True)
    parser.add_argument(
        "--arrange-icons",
        action="store_true",
        help="sort desktop icons into a neat grid after applying (Windows only)",
    )
    parser.add_argument(
        "--on-conflict",
        choices=CONFLICT_MODES,
        default="skip",
        help="what to do when a destination already exists (default: skip)",
    )
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument("--quiet", action="store_true", help="suppress the plan listing")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        rules = Rules.load(args.config)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    target_arg = Path(args.path).expanduser() if args.path else None
    target = target_arg or default_desktop()
    if not target.is_dir():
        print(f"error: folder does not exist: {target}", file=sys.stderr)
        return 2

    if args.undo:
        journal = args.journal or latest_journal(target)
        if journal is None:
            print(f"No undo journal found for {target}.", file=sys.stderr)
            return 2
        result = undo(journal, target=target_arg)
        return _report_undo(result, args.json, args.quiet)

    try:
        plan = build_plan(
            target,
            rules,
            include_folders=not args.files_only,
            on_conflict=args.on_conflict,
            skip_shortcuts=args.skip_shortcuts,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(_plan_to_dict(plan), indent=2, ensure_ascii=False))
        return 0

    if not args.apply:
        _print_plan(plan)
        return 0

    if not plan.moves:
        print("Nothing to move — nothing changed.")
        return 0

    journal_dir = default_journal_dir()
    journal_path = args.journal or journal_dir / (
        datetime.now().strftime("%Y%m%d-%H%M%S") + ".json"
    )
    result: ApplyResult = apply_plan(
        plan,
        journal_path,
        rules_source=str(args.config) if args.config else "bundled defaults",
        marker=rules.managed_marker,
    )
    if not result.ok:
        print(f"error: {result.error}", file=sys.stderr)
        print(f"Partial run journaled at: {result.journal_path}", file=sys.stderr)
        print(f"Recover with: {APP_NAME} --undo --journal \"{result.journal_path}\"", file=sys.stderr)
        return 3

    print(f"Moved {len(result.moved)} item(s) into place.")
    if args.arrange_icons:
        icons_ok, icon_message = arrange_desktop_icons()
        print(icon_message if icons_ok else f"warning: {icon_message}")
    print(f"Undo journal: {result.journal_path}")
    print(f"To revert: {APP_NAME} --undo")
    return 0


def _plan_to_dict(plan: Plan) -> dict[str, object]:
    return {
        "target": str(plan.target),
        "moves": [
            {
                "source": str(move.source),
                "destination": str(move.destination),
                "relative_destination": str(move.destination.relative_to(plan.target)).replace("\\", "/"),
                "category": move.category,
                "project": move.project,
                "is_directory": move.is_directory,
                "renamed": move.renamed,
            }
            for move in plan.moves
        ],
        "skipped": [
            {"path": str(item.path), "reason": item.reason} for item in plan.skipped
        ],
    }


def _print_plan(plan: Plan) -> None:
    print(f"{APP_NAME} {__version__} — DRY RUN (nothing was moved)")
    print(f"Target: {plan.target}")
    print()
    if plan.moves:
        print(f"  {'ITEM':<40} {'GROUP':<30} DESTINATION")
        print(f"  {'-' * 40} {'-' * 30} {'-' * 40}")
        for move in plan.moves:
            group = f"{move.category}/{move.project}" if move.project else move.category
            destination = str(move.destination.relative_to(plan.target))
            marker = " (renamed)" if move.renamed else ""
            print(f"  {_short(move.source.name, 40):<40} {_short(group, 30):<30} {_short(destination + marker, 50)}")
        print()
        print(f"Planned moves: {len(plan.moves)}")
    else:
        print("Nothing to move — this folder is already organized.")

    if plan.skipped:
        reasons = Counter(item.reason for item in plan.skipped)
        summary = ", ".join(f"{reason}: {count}" for reason, count in sorted(reasons.items()))
        print(f"Skipped: {len(plan.skipped)} ({summary})")
    print("\nRun with --apply to move items, or --undo to reverse a previous run.")


def _report_undo(result: UndoResult, as_json: bool, quiet: bool) -> int:
    if as_json:
        print(
            json.dumps(
                {
                    "journal": str(result.journal_path),
                    "restored": result.restored,
                    "problems": result.problems,
                    "error": result.error,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    elif result.error:
        print(f"error: {result.error}", file=sys.stderr)
    else:
        if not quiet:
            print(f"Restored {len(result.restored)} item(s).")
        if result.problems:
            print("Some items could not be restored:", file=sys.stderr)
            for problem in result.problems:
                print(f"  - {problem}", file=sys.stderr)
    if result.error:
        return 3
    return 1 if result.problems else 0


def _short(value: str, width: int) -> str:
    return value if len(value) <= width else value[: width - 1] + "…"


if __name__ == "__main__":
    raise SystemExit(main())
