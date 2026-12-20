"""Manage monitor accounts. Passwords are entered only at hidden terminal prompts."""
import argparse
import base64
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile


def save(path, config):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
        json.dump(config, out, indent=2)
        out.write("\n")
    os.replace(out.name, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    parser.add_argument("--organizations", nargs="*", help="Replace grants. Use '*' for full access.")
    parser.add_argument("--password", action="store_true", help="Prompt to replace an existing password")
    parser.add_argument("--init", action="store_true", help="Create an inactive administrator entry")
    parser.add_argument("--administrator", action=argparse.BooleanOptionalAction,
                        help="Grant or revoke administrator access. Granting requires '*' access.")
    args = parser.parse_args()
    path = Path(os.environ.get("FACTORY_USERS_FILE", Path.home() / ".darkfactory" / "users.json"))
    if not re.fullmatch("[a-zA-Z0-9_.-]{1,64}", args.username):
        sys.exit("Invalid username.")
    if args.init:
        if path.exists():
            sys.exit("User file already exists.")
        save(path, {"users": {args.username: {"administrator": True, "passwordHash": None, "organizations": ["*"]}}})
        print("Created", path)
        return
    config = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"users": {}}
    entry = config["users"].setdefault(args.username, {
        "organizations": []})
    if args.organizations is not None:
        if any(not re.fullmatch(r"[a-zA-Z0-9-]+|\*", name) for name in args.organizations):
            sys.exit("Use repository owners without the slash or repository name.")
        entry["organizations"] = args.organizations
    if args.administrator is not None:
        entry["administrator"] = args.administrator
    if entry.get("administrator") and "*" not in entry["organizations"]:
        sys.exit("An administrator requires full access. Use --organizations '*' or --no-administrator.")
    if args.password or not entry.get("passwordHash"):
        if not sys.stdin.isatty():
            sys.exit("Run this in an interactive terminal.")
        password = getpass.getpass(f"New password for {args.username} (15–128 characters): ")
        if not 15 <= len(password) <= 128 or password != getpass.getpass("Confirm password: "):
            sys.exit("Password length or confirmation did not match.")
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600000)
        entry["passwordHash"] = ":".join(base64.b64encode(x).decode() for x in (salt, digest))
    elif args.organizations is None and args.administrator is None:
        sys.exit("Account exists. Use --password, --administrator or --organizations to update it.")
    save(path, config)
    print("Updated", args.username, "in", path)


if __name__ == "__main__":
    main()
