#!/usr/bin/env python3
"""Write entries/<id>.json from a feed file (used once, from the app's starter feed). `meta` is dropped."""

import argparse
import json
import os
import sys

import check


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("feed", help="a feed file: {\"schema\": 1, \"entries\": [...]}")
    parser.add_argument("--root", default=os.path.dirname(os.path.abspath(__file__)))
    args = parser.parse_args(argv)
    with open(args.feed, encoding="utf-8") as handle:
        feed = json.load(handle)
    folder = os.path.join(args.root, "entries")
    os.makedirs(folder, exist_ok=True)
    written = skipped = 0
    for raw in feed["entries"]:
        entry = {k: v for k, v in raw.items() if k != "meta"}
        issues = check.validate(entry)  # also keeps the id safe to use as a file name
        path = os.path.join(folder, f"{entry.get('id')}.json")
        if issues or os.path.lexists(path):
            why = "; ".join(f"{f}: {m}" for f, m in issues) or "the file exists"
            print(check.printable(f"skipped: {entry.get('id')}: {why}"))
            skipped += 1
            continue
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(entry, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        written += 1
    print(f"{written} written, {skipped} skipped")
    return 1 if skipped else 0


if __name__ == "__main__":
    sys.exit(main())
