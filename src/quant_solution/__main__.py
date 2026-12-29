"""Use the command line from an installed wheel or a source checkout."""

from .interfaces.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
