"""Runtime locations and portable paths for image records.

A JSONL image path is relative to its image directory. SQLite paths are
relative to the database's parent. Neither uses the process working directory.
"""
from __future__ import annotations

import os
import re
from pathlib import Path, PureWindowsPath

from dotenv import load_dotenv

PROJECT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT / '.env')
CONFIG = PROJECT / 'configs'
TEMPLATES = CONFIG / 'templates'


def configured_root(key: str) -> Path | None:
    raw = os.getenv(key, '').strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.is_absolute() or path.resolve() == Path(path.anchor):
        raise ValueError(f'{key} must be an absolute, non-root directory: {raw}')
    return path.resolve()


DATA = configured_root('IMAGE_DATA_ROOT')
RUNTIME = configured_root('IMAGE_RUNTIME_ROOT') or PROJECT / 'runtime'
COLLECTIONS = DATA / 'collections' if DATA else PROJECT
TASK_DIR = RUNTIME / 'tasks'
LOGS = RUNTIME / 'logs'


def cache_path(site: str, engine: str, legacy: Path) -> Path:
    """Preserve existing local installs unless an external root is configured."""
    if DATA is None:
        return legacy
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', site) or engine not in ('agent', 'direct'):
        raise ValueError(f'Invalid site or engine: {site}, {engine}')
    return COLLECTIONS / site / engine / 'current'


def portable_name(value: object) -> str:
    """Read historical Windows and POSIX names even on the other OS."""
    name = PureWindowsPath(str(value or '')).name
    return '' if name in ('.', '..') or ':' in name else name


def relative_file(path: Path, base: Path) -> str:
    """Store POSIX separators, including when running on Windows."""
    try:
        return Path(os.path.relpath(path.resolve(), base.resolve())).as_posix()
    except ValueError as exc:
        raise ValueError('图片与数据库须位于同一卷，才能使用相对路径') from exc


def configure_logs() -> None:
    """Keep explicit user log paths, redirect the old bare defaults."""
    LOGS.mkdir(parents=True, exist_ok=True)
    for level in ('INFO', 'DEBUG'):
        key = f'BROWSER_USE_{level}_LOG_FILE'
        name = level.lower() + '.log'
        if os.getenv(key, name) == name:
            os.environ[key] = str(LOGS / name)


def headless_default() -> bool:
    return os.getenv('BROWSER_USE_HEADLESS', '').lower() in {'true', '1', 'yes', 'on'}

