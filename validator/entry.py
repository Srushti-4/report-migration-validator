"""`rmv` command: one entry point for comparing two reports and batch-validating a migration.

    rmv compare --legacy old.csv --migrated new.csv        (or just: rmv --legacy ... --migrated ...)
    rmv batch reports.toml --out-dir results --history history.csv
    rmv --version
"""
from __future__ import annotations

import sys

from . import __version__, batch, cli


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("-V", "--version"):
        print(f"rmv {__version__}")
        return 0
    if args and args[0] == "batch":
        return batch.main(args[1:])
    if args and args[0] == "compare":
        args = args[1:]
    return cli.main(args)


if __name__ == "__main__":
    raise SystemExit(main())
