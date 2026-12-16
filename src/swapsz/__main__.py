"""Allow ``python -m swapsz`` in addition to the console script."""

from __future__ import annotations

from swapsz.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
