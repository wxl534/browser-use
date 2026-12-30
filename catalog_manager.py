"""Command-line entry point and compatibility imports for database.catalog."""
from database.catalog import *  # noqa: F403
from database.catalog import main


if __name__ == "__main__":
    raise SystemExit(main())
