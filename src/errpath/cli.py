"""errpath CLI: raises | diagram | machine | review | ir."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from errpath.analyse import analyse_path
from errpath.diagram import render_function
from errpath.ir import Function, to_dict
from errpath.machine import function_to_machine
from errpath.review import review_to_dict
from errpath.review import run as run_review


def _find_function(report_functions: list[Function], name: str) -> Function | None:
    matches = [
        f for f in report_functions if f.name == name or f.id == name or f.id.endswith("." + name)
    ]
    if not matches:
        return None
    if len(matches) > 1:
        # Prefer exact name match in the given file scope
        exact = [f for f in matches if f.name == name]
        return exact[0] if exact else matches[0]
    return matches[0]


def _emit(text: str, output: str | None) -> int:
    if output:
        Path(output).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


def _load_function(args: argparse.Namespace) -> Function | None:
    report = analyse_path(Path(args.path))
    fn = _find_function(report.functions, args.function)
    if fn is None:
        if any(
            f == args.function or f.endswith("." + args.function) for f in report.other_functions
        ):
            print(
                f"errpath: `{args.function}` isn't analysed: errpath sees no error path in it"
                " (no raise, no Result, no @safe, and no call to a function that has one)",
                file=sys.stderr,
            )
            return None
        names = ", ".join(f.name for f in report.functions) or "(none)"
        print(f"function {args.function!r} not found; have: {names}", file=sys.stderr)
        return None
    for u in report.unanalysed:  # say what the output can't show, on stderr
        if u.function == fn.id:
            print(f"errpath: note: {u.file}:{u.line}: {u.reason}: {u.code}", file=sys.stderr)
    return fn


def cmd_ir(args: argparse.Namespace) -> int:
    report = analyse_path(Path(args.path))
    return _emit(json.dumps(to_dict(report), indent=2), args.output)


def cmd_raises(args: argparse.Namespace) -> int:
    report = analyse_path(Path(args.path))
    lines = [f"{fn.id}: {', '.join(fn.raises)}" for fn in report.functions if fn.raises]
    return _emit("\n".join(lines), args.output)


def cmd_machine(args: argparse.Namespace) -> int:
    fn = _load_function(args)
    if fn is None:
        return 1
    return _emit(json.dumps(function_to_machine(fn), indent=2), args.output)


def cmd_diagram(args: argparse.Namespace) -> int:
    fn = _load_function(args)
    if fn is None:
        return 1
    return _emit(render_function(fn), args.output)


def cmd_review(args: argparse.Namespace) -> int:
    review = run_review(
        repo=Path(args.repo or ".").resolve(),
        base=args.base,
        head=args.head,
        paths=args.paths or [],
        diagrams=args.diagrams,
    )
    if args.format == "json":
        text = json.dumps(review_to_dict(review), indent=2)
    else:
        text = review.markdown or review.summary
    return _emit(text, args.output)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="errpath",
        description="See every error path in your Python code",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    ir_p = sub.add_parser("ir", help="Emit versioned IR JSON for a path")
    ir_p.add_argument("path", nargs="?", default=".", help="File or directory")
    ir_p.add_argument("-o", "--output", help="Write to file instead of stdout")
    ir_p.set_defaults(func=cmd_ir)

    raises_p = sub.add_parser("raises", help="List the exceptions each function can raise")
    raises_p.add_argument("path", nargs="?", default=".", help="File or directory")
    raises_p.add_argument("-o", "--output", help="Write to file instead of stdout")
    raises_p.set_defaults(func=cmd_raises)

    machine_p = sub.add_parser("machine", help="Emit XState MachineJSON for a function")
    machine_p.add_argument("path", help="File or directory")
    machine_p.add_argument("function", help="Function name")
    machine_p.add_argument("-o", "--output", help="Write to file instead of stdout")
    machine_p.set_defaults(func=cmd_machine)

    diagram_p = sub.add_parser("diagram", help="Emit Mermaid flowchart for a function")
    diagram_p.add_argument("path", help="File or directory")
    diagram_p.add_argument("function", help="Function name")
    diagram_p.add_argument("-o", "--output", help="Write to file instead of stdout")
    diagram_p.set_defaults(func=cmd_diagram)

    review_p = sub.add_parser("review", help="Compare error paths between git refs")
    review_p.add_argument("paths", nargs="*", help="Optional paths to limit the review")
    review_p.add_argument("--base", required=True, help="Base git ref")
    review_p.add_argument(
        "--head",
        default=None,
        help="Head git ref (default: the working tree, uncommitted changes included)",
    )
    review_p.add_argument("--repo", default=".", help="Git repository root")
    review_p.add_argument(
        "--diagrams",
        choices=("open", "collapsed"),
        default="collapsed",
        help="Mermaid diagrams in markdown",
    )
    review_p.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format",
    )
    review_p.add_argument("-o", "--output", help="Write to file instead of stdout")
    review_p.set_defaults(func=cmd_review)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    code = args.func(args)
    raise SystemExit(code)


if __name__ == "__main__":
    main()
