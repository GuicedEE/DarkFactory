"""``python -m darkfactory`` (and the ``darkfactory`` console script): the adoption kit of DarkFactory#16.

    python -m darkfactory adopt init TARGET_DIR [...]      write the caller workflow, issue template and routing policy
    python -m darkfactory adopt check OWNER/REPO [...]     read-only adoption check
    python -m darkfactory init | check ...                 the same, without the word `adopt`

The other tools keep their own module entry points (``python -m darkfactory.queue``, ``.orchestrate``, ``.drive`` ...).
"""
from __future__ import annotations

import sys

USAGE = ("usage: python -m darkfactory [adopt] init TARGET_DIR [options]\n"
         "       python -m darkfactory [adopt] check OWNER/REPO [options]\n"
         "See docs/adopt.md. Other tools: python -m darkfactory.queue | validate | orchestrate | drive | ...")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "adopt":
        args = args[1:]
    if not args or args[0] not in ("init", "check", "-h", "--help"):
        print(USAGE, file=sys.stderr)
        return 2
    from darkfactory import adopt
    return adopt.main(args)


if __name__ == "__main__":
    raise SystemExit(main())
