"""CLI entrypoint for `python -m app.demo`."""

from __future__ import annotations

from app.demo.server import main

if __name__ == "__main__":
    raise SystemExit(main())
