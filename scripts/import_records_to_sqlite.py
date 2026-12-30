"""Command-line entry point and compatibility imports for database.importer."""
from pathlib import Path
if __package__ in (None, ''):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from database.importer import *  # noqa: F403
from database.importer import main


if __name__ == "__main__":
    raise SystemExit(main())
