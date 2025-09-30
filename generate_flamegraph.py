#!/usr/bin/env python3
"""Generate a flame graph SVG from a perf.data file.

This script wraps the standard perf -> stackcollapse -> flamegraph pipeline.
You must have Brendan Gregg's FlameGraph toolkit installed (providing
`stackcollapse-perf.pl` and `flamegraph.pl`). Point the script to the
FlameGraph directory via `--flamegraph-dir` or the `FLAMEGRAPH_HOME`
environment variable.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Iterable, List, Optional


def which_or_raise(executable: str) -> str:
    """Return the path to *executable* or raise a RuntimeError."""

    resolved = shutil.which(executable)
    if not resolved:
        raise RuntimeError(f"Required executable '{executable}' not found in PATH")
    return resolved


def resolve_flamegraph_tool(tool_name: str, search_dirs: Iterable[Path]) -> Path:
    """Resolve FlameGraph utility path."""

    for directory in search_dirs:
        candidate = directory / tool_name
        if candidate.is_file():
            return candidate
    raise RuntimeError(
        f"Unable to locate '{tool_name}'. Provide --flamegraph-dir or set FLAMEGRAPH_HOME."
    )


def build_pipeline(
    perf_path: str,
    stackcollapse: Path,
    flamegraph: Path,
    perf_args: List[str],
    stack_args: List[str],
    flame_args: List[str],
    output_path: Path,
) -> None:
    """Run perf -> stackcollapse -> flamegraph pipeline and write SVG."""

    perf_cmd = [perf_path, "script"] + perf_args
    stack_cmd = [str(stackcollapse)] + stack_args
    flame_cmd = [str(flamegraph)] + flame_args

    with output_path.open("wb") as svg_file:
        perf_proc = subprocess.Popen(perf_cmd, stdout=subprocess.PIPE)
        try:
            collapse_proc = subprocess.Popen(
                stack_cmd, stdin=perf_proc.stdout, stdout=subprocess.PIPE
            )
        except Exception:
            perf_proc.kill()
            perf_proc.wait()
            raise
        perf_proc.stdout.close()  # allow perf_proc to receive SIGPIPE if collapse exits

        try:
            flamegraph_proc = subprocess.Popen(
                flame_cmd, stdin=collapse_proc.stdout, stdout=svg_file
            )
        except Exception:
            collapse_proc.kill()
            collapse_proc.wait()
            perf_proc.kill()
            perf_proc.wait()
            raise
        collapse_proc.stdout.close()

        flamegraph_rc = flamegraph_proc.wait()
        collapse_rc = collapse_proc.wait()
        perf_rc = perf_proc.wait()

    if perf_rc != 0:
        raise RuntimeError(f"perf script exited with code {perf_rc}")
    if collapse_rc != 0:
        raise RuntimeError(
            f"stackcollapse-perf.pl exited with code {collapse_rc}. "
            "Check FlameGraph installation and input format."
        )
    if flamegraph_rc != 0:
        raise RuntimeError(f"flamegraph.pl exited with code {flamegraph_rc}")


def sanitize_svg_entities(svg_path: Path) -> None:
    """Ensure SVG contains valid XML entities by escaping stray ampersands."""

    data = svg_path.read_text(encoding="utf-8")
    cleaned = re.sub(
        r"&(?!amp;|lt;|gt;|quot;|apos;|#[0-9]+;|#[xX][0-9a-fA-F]+;)",
        "&amp;",
        data,
    )
    if cleaned != data:
        svg_path.write_text(cleaned, encoding="utf-8")


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate a flame graph SVG from perf.data",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--input",
        "-i",
        default="perf.data",
        help="Path to perf.data file (captured with perf record)",
    )
    parser.add_argument(
        "--output",
        "-o",
        default="flamegraph.svg",
        help="Output SVG path",
    )
    parser.add_argument(
        "--title",
        default="perf Flame Graph",
        help="Title to embed in the flame graph",
    )
    parser.add_argument(
        "--width",
        type=int,
        default=1200,
        help="SVG width in pixels",
    )
    parser.add_argument(
        "--min-threshold",
        type=float,
        default=0.01,
        help="Folded stack samples below this ratio are hidden (flamegraph.pl --min)",
    )
    parser.add_argument(
        "--color",
        default="hot",
        help="FlameGraph color scheme (passed to --color)",
    )
    parser.add_argument(
        "--flamegraph-dir",
        type=Path,
        help="Directory containing stackcollapse-perf.pl and flamegraph.pl",
    )
    parser.add_argument(
        "--perf-extra",
        nargs=argparse.REMAINDER,
        help=(
            "Additional arguments passed to 'perf script'. Use '--perf-extra -- --cpu 0' "
            "to filter specific CPUs, for example."
        ),
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)

    perf_path = which_or_raise("perf")
    input_path = Path(args.input)
    if not input_path.exists():
        raise RuntimeError(f"Input perf data file not found: {input_path}")

    fg_search_paths = []
    if args.flamegraph_dir:
        fg_search_paths.append(args.flamegraph_dir.resolve())
    env_fg = os.environ.get("FLAMEGRAPH_HOME")
    if env_fg:
        fg_search_paths.append(Path(env_fg).resolve())
    fg_search_paths.extend(Path(p).resolve() for p in os.environ.get("PATH", "").split(os.pathsep) if p)

    stackcollapse = resolve_flamegraph_tool("stackcollapse-perf.pl", fg_search_paths)
    flamegraph = resolve_flamegraph_tool("flamegraph.pl", fg_search_paths)

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    perf_args = ["-i", str(input_path)]
    if args.perf_extra:
        if args.perf_extra and args.perf_extra[0] == "--":
            perf_args.extend(args.perf_extra[1:])
        else:
            perf_args.extend(args.perf_extra)

    stack_args: List[str] = []
    flame_args = ["--title", args.title, "--width", str(args.width), "--min", str(args.min_threshold), "--color", args.color]

    try:
        build_pipeline(
            perf_path=perf_path,
            stackcollapse=stackcollapse,
            flamegraph=flamegraph,
            perf_args=perf_args,
            stack_args=stack_args,
            flame_args=flame_args,
            output_path=output_path,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"Command not found while running pipeline: {exc}")

    sanitize_svg_entities(output_path)

    print(f"Flame graph written to {output_path}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    try:
        raise SystemExit(main())
    except RuntimeError as err:
        print(f"Error: {err}", file=sys.stderr)
        raise SystemExit(1)
