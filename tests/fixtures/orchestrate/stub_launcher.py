"""A stand-in for a launcher prefix such as ``wsl -d Ubuntu --``: it records that it ran, then runs the rest of its command
line with the same stdin and working directory. Used by tests/test_codex_executor.py."""
import os
import subprocess
import sys

if __name__ == "__main__":
    rest = sys.argv[1:]
    if rest and rest[0] == "--":
        rest = rest[1:]
    with open(os.environ["STUB_LAUNCHER_OUT"], "a", encoding="utf-8") as fh:
        fh.write(" ".join(rest[:3]) + "\n")
    sys.exit(subprocess.run(rest, stdin=sys.stdin).returncode)
