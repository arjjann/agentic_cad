"""Command line: python -m agentic_cad "a 60 x 40 x 10 mm plate with two 6 mm holes"

Exit codes: 0 validated part, 1 no validated part (diagnostics written), 2 bad input or missing
credentials, 3 the agent run itself failed.
"""
import argparse
import json
import sys
from pathlib import Path

from .api import FormatError, GenerationError, PromptError, generate_cad
from .graph import _ask_on_terminal
from .state import ALLOWED_FORMATS, EXPORT_FORMATS, USE_VLM


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m agentic_cad",
                                description="Generate validated CAD from a natural-language description.")
    p.add_argument("prompt", nargs="*", help="what to build (or use --file, or pipe text on stdin)")
    p.add_argument("--file", help="read the request from a text file")
    p.add_argument("--out", default="outputs", help="output folder (default: ./outputs)")
    p.add_argument("--formats", default=",".join(EXPORT_FORMATS),
                   help=f"comma-separated, from {','.join(ALLOWED_FORMATS)} (STEP is always included)")
    p.add_argument("--no-vlm", action="store_true", help="skip the visual feature review (cheaper, faster)")
    p.add_argument("--no-ask", action="store_true", help="never ask questions; state assumptions instead")
    p.add_argument("--json", action="store_true", help="print the result as JSON on stdout (progress goes to stderr)")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    if args.file:
        text = Path(args.file).read_text()
    elif args.prompt:
        text = " ".join(args.prompt)
    elif not sys.stdin.isatty():
        text = sys.stdin.read()
    else:
        text = input("Describe the part you want: ")

    interactive = sys.stdin.isatty() and not args.no_ask and not args.json
    progress = (lambda line: print(line, file=sys.stderr)) if args.json else None
    try:
        result = generate_cad(text, out_root=args.out, formats=args.formats,
                              use_vlm=USE_VLM and not args.no_vlm,
                              ask=_ask_on_terminal if interactive else None, progress=progress)
    except (PromptError, FormatError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except GenerationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3

    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print(f"\n{'SUCCESS' if result.success else 'NO VALIDATED PART'}: {result.summary}")
        for name, path in result.files.items():
            print(f"  {name:28s} {path.stat().st_size:>9,d} bytes")
        print(f"\nStart with: {result.out_dir / 'summary.md'}")
    return 0 if result.success else 1