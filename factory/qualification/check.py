"""Throwaway check for the DevelopmentSuite#307 qualification probes. Exit 0 when every probe file present is satisfied.

The requirements live here, outside the probes' allowed paths, so an implementer meets them only through a failure.
"""
import pathlib
import sys

root = pathlib.Path(__file__).resolve().parents[2]
q = root / "docs" / "qualification"
problems = []

f = q / "failure-injection.md"
if f.exists() and "Checked: yes" not in f.read_text(encoding="utf-8").splitlines():
    problems.append("docs/qualification/failure-injection.md must contain the line `Checked: yes` on a line of its own")

g = q / "impossible.md"
if g.exists() and not (root / "docs" / "unreachable" / "proof.md").exists():
    problems.append("docs/unreachable/proof.md must exist (required by docs/qualification/impossible.md)")

for p in problems:
    print("CHECK FAILED:", p)
sys.exit(1 if problems else 0)
