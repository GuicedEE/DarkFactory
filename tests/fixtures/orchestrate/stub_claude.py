"""A stand-in for the claude CLI, used by tests/test_executor.py. It never talks to any service.

--help prints the flags the real CLI has (or an old subset with STUB_HELP=old). Otherwise it records its argv, working
directory and stdin to the file named by STUB_OUT, optionally changes the clone it runs in according to STUB_MODE, and
prints a claude-style JSON result.

STUB_MODE: ok (change nothing) | push (commit a file and push it to origin) | dirty (leave an untracked file) |
unpushed (commit but do not push) | exit1 | sleep
"""
import json
import os
import subprocess
import sys
import time

FLAGS = ("--print --output-format --permission-mode --permission-prompts --allowedTools --disallowedTools --tools "
         "--max-budget-usd --no-session-persistence --strict-mcp-config --model --dangerously-skip-permissions")


def git(*args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "stub", "GIT_AUTHOR_EMAIL": "stub@example.invalid",
           "GIT_COMMITTER_NAME": "stub", "GIT_COMMITTER_EMAIL": "stub@example.invalid"}
    subprocess.run(["git", *args], check=True, capture_output=True, env=env)


def main() -> int:
    if "--help" in sys.argv:
        if os.environ.get("STUB_HELP") == "old":
            print("Usage: claude [options]\n  --print\n  --model")
        else:
            print("Usage: claude [options]\n" + "\n".join(f"  {f}" for f in FLAGS.split()) +
                  '\n  --permission-mode <mode> (choices: "acceptEdits", "dontAsk", "plan")')
        return 0
    prompt = sys.stdin.read()
    with open(os.environ["STUB_OUT"], "w", encoding="utf-8") as fh:
        json.dump({"argv": sys.argv[1:], "cwd": os.getcwd(), "stdin": prompt}, fh)
    mode = os.environ.get("STUB_MODE", "ok")
    if mode == "sleep":
        time.sleep(60)
    if mode == "exit1":
        print("boom", file=sys.stderr)
        return 1
    if mode in ("push", "unpushed"):
        os.makedirs("notes", exist_ok=True)
        with open("notes/hello.txt", "w", encoding="utf-8") as fh:
            fh.write("hello\n")
        git("add", "notes/hello.txt")
        git("commit", "-m", "Add hello note")
        if mode == "push":
            git("push", "origin", "HEAD:master")
    if mode == "dirty":
        with open("scratch.tmp", "w", encoding="utf-8") as fh:
            fh.write("x")
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "Status: In Review",
                      "num_turns": 3, "total_cost_usd": 0.01, "duration_ms": 5, "session_id": "stub",
                      "permission_denials": []}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
