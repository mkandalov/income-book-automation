"""Provision and verify the two private client-management accounts."""

import argparse
import hashlib
import json
import os
import re
import secrets
from getpass import getpass
from pathlib import Path

LOGIN_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,48}")


def minimum_password_length() -> int:
    return 6 if os.environ.get("INCOME_BOOK_ADMIN_LOCAL_HTTP") == "1" else 12


def password_digest(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=64 * 1024**2
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("usernames", nargs=2)
    args = parser.parse_args()
    if len(set(args.usernames)) != 2 or not all(
        LOGIN_PATTERN.fullmatch(username) for username in args.usernames
    ):
        parser.error("Choose two distinct logins using letters, digits, dot, _ or -.")

    accounts = {}
    minimum_length = minimum_password_length()
    for username in args.usernames:
        password = getpass(f"Password for {username}: ")
        if not minimum_length <= len(password) <= 256:
            parser.error(f"The password must contain {minimum_length}–256 characters.")
        if password != getpass("Repeat password: "):
            parser.error("Passwords do not match.")
        salt = secrets.token_bytes(16)
        accounts[username] = {
            "salt": salt.hex(),
            "digest": password_digest(password, salt).hex(),
        }

    with open(
        args.output, "x", encoding="utf-8", opener=_private_file_opener
    ) as output:
        json.dump({"key": secrets.token_hex(32), "accounts": accounts}, output)


def _private_file_opener(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


if __name__ == "__main__":
    main()
