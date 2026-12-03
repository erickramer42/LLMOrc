"""Reads numbers from a file and prints their mean and median; the toy's only I/O."""

import sys

from lib.stats import mean, median


def read_numbers(path):
    with open(path, encoding="utf-8") as handle:
        return [float(line) for line in handle if line.strip()]


def main(argv):
    if len(argv) != 2:
        print("usage: python -m cli.main FILE", file=sys.stderr)
        return 2
    try:
        values = read_numbers(argv[1])
        print(f"mean {mean(values)} median {median(values)}")
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
