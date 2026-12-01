"""Validate RSS files: python3 -m rssfeeds.validate feeds/*.xml"""
import sys
from pathlib import Path

from .common import validate_rss


def main(paths):
    bad = 0
    for p in paths:
        errors = validate_rss(Path(p).read_bytes())
        if errors:
            bad += 1
            print(f"INVALID {p}:\n  " + "\n  ".join(errors))
        else:
            print(f"ok {p}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
