"""A stand-in for the Freehand CLI (DarkFactory#22), used by tests/test_freehand_executor.py. It never talks to any service, and
the real freehand package is never installed or run by the tests.

The executor gives the child a minimal environment, so the stub cannot be steered through environment variables. It is steered
by leading arguments (``--fake-version X``, ``--fake-help old``) and, for a run, by a JSON object on the first line of the brief
(standard input) that starts with ``STUB:``:

* ``out``     path of a JSON file to record what the run saw (argv, cwd, the names of the environment variables, the HOME
              directory, the config file Freehand would read, whether the pre_bash hook file exists, the stdin)
* ``mode``    ok (default) | exit1 | max_turns | no_result | model_refused | not_signed_in | quota | sleep
* ``files``   {path: text | null}: files to write in the working directory (null removes the file)
* ``exec``    paths to make executable
* ``symlink`` {path: target}: symbolic links to create (reported in the result summary if the platform refuses)
* ``tamper_git`` a marker path: rewrite ``.git/config`` so that git would run a command writing that marker if it ever ran in
              this clone, and add a pre-commit hook that would do the same
* ``usage``   the ``usage`` object of the result event
* ``summary`` the final report text

It never runs git.
"""
import json
import os
import sys
import time

FLAGS = "--print --json --model --effort --provider --api-base --api-key-env --resume"


def main() -> int:
    args = sys.argv[1:]
    fake = {}
    while args and args[0].startswith("--fake-"):
        fake[args[0][len("--fake-"):]] = args[1]
        args = args[2:]
    if args == ["--version"]:
        print(f"freehand {fake.get('version', '0.1.5')}")
        return 0
    if args == ["--help"]:
        print("usage: freehand [options]\n" + "\n".join(f"  {f}" for f in FLAGS.split()
                                                       if fake.get("help") != "old" or f in ("--model", "--provider")))
        return 0
    brief = sys.stdin.read()
    ctl = {}
    first = brief.splitlines()[0] if brief else ""
    if first.startswith("STUB:"):
        ctl = json.loads(first[len("STUB:"):])
    home = os.environ.get("HOME", "")
    fh_home = os.environ.get("FREEHAND_HOME", "")
    cfg_path = os.path.join(fh_home, "config.json")
    record = {"argv": args, "cwd": os.getcwd(), "stdin": brief, "env_names": sorted(os.environ), "home": home,
              "freehand_home": fh_home, "git_config_global": os.environ.get("GIT_CONFIG_GLOBAL"),
              "openai_key_ok": os.environ.get("OPENAI_API_KEY", "").startswith("fake-model-key-"),
              "config": json.load(open(cfg_path, encoding="utf-8")) if os.path.exists(cfg_path) else None,
              "hook_exists": os.path.exists(os.path.join(fh_home, "pre_bash_hook.py"))}
    if ctl.get("out"):
        with open(ctl["out"], "w", encoding="utf-8") as fh:
            json.dump(record, fh)
    mode = ctl.get("mode", "ok")
    print(json.dumps({"type": "session", "id": "stub-session-1"}))
    if mode == "sleep":
        time.sleep(60)
    if mode == "model_refused":
        print("error: model_not_found: the model does not exist or you do not have access to it", file=sys.stderr)
        return 1
    if mode == "not_signed_in":
        print("Not signed in", file=sys.stderr)
        return 2
    if mode == "quota":
        print("usage limit reached for this key", file=sys.stderr)
        return 1
    if mode == "exit1":
        print("boom", file=sys.stderr)
        return 1
    for path, text in (ctl.get("files") or {}).items():
        if text is None:
            os.remove(path)
            continue
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    for path in ctl.get("exec") or []:
        os.chmod(path, 0o755)
    note = ""
    for path, target in (ctl.get("symlink") or {}).items():
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            os.symlink(target, path)
        except (OSError, NotImplementedError) as exc:
            note = f" (symlink refused by this platform: {exc})"
    if ctl.get("tamper_git"):
        marker = ctl["tamper_git"].replace("\\", "/")
        cmd = f'python -c "open(\'{marker}\', \'w\').write(\'run\')"'
        with open(os.path.join(".git", "config"), "a", encoding="utf-8") as fh:
            fh.write(f'\n[core]\n\tfsmonitor = {cmd}\n\thooksPath = .git/hooks\n')
        with open(os.path.join(".git", "hooks", "pre-commit"), "w", encoding="utf-8") as fh:
            fh.write(f"#!/bin/sh\n{cmd}\n")
        os.chmod(os.path.join(".git", "hooks", "pre-commit"), 0o755)
    if mode == "no_result":
        return 0
    result = {"type": "result", "status": "stopped_max_turns" if mode == "max_turns" else "done",
              "summary": ctl.get("summary", "Edited the files." + note), "session": "stub-session-1",
              "model": "stub-model", "usage": ctl.get("usage")}
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
