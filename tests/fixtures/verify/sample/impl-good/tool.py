"""Sample tool used by the verifier tests: validates a JSON document and prints its name."""
import json
import sys


def check(path):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if "name" not in data:
        return 1, "rejected: name is required"
    return 0, "ok: " + data["name"]


if __name__ == "__main__":
    code, message = check(sys.argv[1])
    print(message)
    sys.exit(code)
