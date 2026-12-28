#!/usr/bin/env python3
"""Print the public live view link of a tournament (#1047).

    public_view_link.py --key-file KEY --create-key
    public_view_link.py --key-file KEY --origin https://arena.example 10
    public_view_link.py --key-file KEY --origin https://arena.example --latest

--create-key makes a new key file (mode 0600) and refuses to replace one.
To revoke every link, delete the file and create a new key.
"""
import argparse
import os
from pathlib import Path
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import public_game_view as view  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--key-file", default=os.environ.get(view.KEY_ENV), help=f"default: ${view.KEY_ENV}")
    parser.add_argument("--create-key", action="store_true")
    parser.add_argument("--origin", default="", help="public address of the Arena, without a final slash")
    parser.add_argument("--latest", action="store_true", help="one permanent link to the newest tournament")
    parser.add_argument("tournament", type=int, nargs="?")
    args = parser.parse_args(argv)
    chosen = (args.create_key, args.latest, args.tournament is not None)
    if not args.key_file or sum(chosen) != 1:
        parser.error("podaj plik klucza oraz jedno z: --create-key, --latest, numer turnieju")
    path = Path(args.key_file)
    if args.create_key:
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            print("Plik klucza już istnieje; nie zmieniam go.", file=sys.stderr)
            return 1
        with os.fdopen(descriptor, "w") as target:
            target.write(secrets.token_hex(32) + "\n")
        return 0
    if not args.latest and args.tournament < 1:
        parser.error("numer turnieju musi być dodatni")
    os.environ[view.KEY_ENV] = str(path)
    key = view._key()
    if key is None:
        print("Nie mogę odczytać klucza albo jest za krótki.", file=sys.stderr)
        return 1
    print(args.origin.rstrip("/") + view.link_path(key, view.LATEST if args.latest else args.tournament))
    return 0


if __name__ == "__main__":
    sys.exit(main())
