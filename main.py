"""Entry point for the HTML -> Markdown desktop converter.

Run with::

    python main.py
"""

from __future__ import annotations

import sys


def main() -> int:
    """Start the Qt application."""

    from ui import run

    return run()


if __name__ == "__main__":
    sys.exit(main())
