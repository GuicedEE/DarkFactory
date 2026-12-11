"""A stand-in for the codex CLI, used by tests/test_codex_executor.py. It never talks to any service.

``--version`` and ``login status`` and ``exec --help`` answer like the real CLI (``STUB_LOGIN=out`` makes the login check
fail, ``STUB_HELP=old`` drops the flags the executor needs). ``exec`` records its argv, working directory, stdin and
whether CODEX_API_KEY was visible to the file named by STUB_OUT, then acts according to STUB_MODE:

ok (print a final message) | exit1 | model_refused | quota | not_logged_in | sleep | push (commit a file and push it)
| edit (DarkFactory#19: edit the files named by STUB_FILES, a JSON object of path -> text, null deleting the file, "{sdir}"
  standing for DARKFACTORY_SCENARIO_DIR; it never runs git, like a Codex subagent in the workspace-write sandbox)
"""
import json
import os
import subprocess
import sys
import time

FLAGS = "--sandbox --model --config --color --skip-git-repo-check --ephemeral --output-last-message --json"


def git(*args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "stub", "GIT_AUTHOR_EMAIL": "stub@example.invalid",
           "GIT_COMMITTER_NAME": "stub", "GIT_COMMITTER_EMAIL": "stub@example.invalid"}
    subprocess.run(["git", *args], check=True, capture_output=True, env=env)


def main() -> int:
    args = sys.argv[1:]
    if args == ["--version"]:
        print("codex-cli 9.9.9-stub")
        return 0
    if args[:2] == ["login", "status"]:
        mode = os.environ.get("STUB_LOGIN")
        if mode == "out":
            print("Not logged in", file=sys.stderr)
            return 1
        if mode == "apikey":        # `codex login --with-api-key`: the CLI masks the key itself
            print("API key configured - sk-proj-***abcde", file=sys.stderr)
            return 0
        if mode == "apikey-fail":
            print("API key configured - sk-proj-***abcde", file=sys.stderr)
            return 1
        if mode == "empty":
            return 0
        if mode == "leak":          # a made-up unmasked value, to prove the report masks it
            print("Not logged in: sk-proj-FAKE1234567890abcdef was rejected", file=sys.stderr)
            return 1
        print("Logged in using ChatGPT", file=sys.stderr)
        return 0
    if args[:2] == ["exec", "--help"]:
        print("Run Codex non-interactively\n" + "\n".join(f"  {f}" for f in FLAGS.split()
                                                          if os.environ.get("STUB_HELP") != "old" or f in ("--model",)))
        return 0
    prompt = sys.stdin.read()
    with open(os.environ["STUB_OUT"], "w", encoding="utf-8") as fh:
        json.dump({"argv": args, "cwd": os.getcwd(), "stdin": prompt, "saw_codex_api_key": "CODEX_API_KEY" in os.environ}, fh)
    mode = os.environ.get("STUB_MODE", "ok")
    print("model: stub-model\nsandbox: stub", file=sys.stderr)
    if mode == "sleep":
        time.sleep(60)
    if mode == "exit1":
        print("boom", file=sys.stderr)
        return 1
    if mode == "model_refused":
        print("ERROR: unexpected status 400 Bad Request: {\"error\": {\"message\": \"The 'gpt-x' model is not supported when "
              "using Codex with a ChatGPT account.\", \"code\": \"model_not_found\", "
              "\"subreason\": \"model_not_in_accessible_catalog\"}}", file=sys.stderr)
        return 1
    if mode == "quota":
        print("ERROR: You've hit your usage limit. Try again later.", file=sys.stderr)
        return 1
    if mode == "not_logged_in":
        print("Not logged in. Please run `codex login`.", file=sys.stderr)
        return 1
    if mode == "edit":
        sdir = os.environ.get("DARKFACTORY_SCENARIO_DIR", "")
        for path, text in json.loads(os.environ.get("STUB_FILES", "{}")).items():
            path = path.replace("{sdir}", sdir)
            if text is None:
                os.remove(path)
                continue
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text.replace("{sdir}", sdir))
    if mode == "push":
        os.makedirs("notes", exist_ok=True)
        with open("notes/hello.txt", "w", encoding="utf-8") as fh:
            fh.write("hello\n")
        git("add", "notes/hello.txt")
        git("commit", "-m", "Add hello note")
        git("push", "origin", "HEAD:master")
    if "--json" in args:
        events = [{"type": "thread.started", "thread_id": "stub-thread"}, {"type": "turn.started"},
                  {"type": "item.completed", "item": {"id": "item_0", "type": "reasoning", "text": "thinking"}},
                  {"type": "item.completed", "item": {"id": "item_1", "type": "agent_message", "text": "Status: In Review"}}]
        usage = os.environ.get("STUB_USAGE", "")
        if usage == "none":
            events.append({"type": "turn.completed"})
        else:
            u = {"input_tokens": 24763, "cached_input_tokens": 24448, "output_tokens": 122, "reasoning_output_tokens": 0}
            if usage == "missing-cached":
                del u["cached_input_tokens"]
            elif usage == "bad":
                u["cached_input_tokens"] = 99999
            elif usage.startswith("{"):
                u = json.loads(usage)
            events.append({"type": "turn.completed", "usage": u})
        for ev in events:
            print(json.dumps(ev))
        print("tokens used\n1,234", file=sys.stderr)
        return 0
    print("Status: In Review")
    print("tokens used\n1,234", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
