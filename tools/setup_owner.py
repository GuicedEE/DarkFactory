"""Provision the local monitor owner without passing a password on the command line."""
import base64
import getpass
import hashlib
import os
from pathlib import Path
import secrets
import sys

if __name__ == "__main__":
    if not sys.stdin.isatty():
        sys.exit("Run this in an interactive terminal.")
    path = Path(os.environ.get("FACTORY_OWNER_FILE", Path.home() / ".darkfactory" / "owner.pbkdf2"))
    password = getpass.getpass("New owner password (15–128 characters): ")
    if not 15 <= len(password) <= 128 or password != getpass.getpass("Confirm owner password: "):
        sys.exit("Password length or confirmation did not match.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600000)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
        out.write(base64.b64encode(salt) + b":" + base64.b64encode(digest))
    print("Owner login enabled. Use the sign-in button in the monitor.")
