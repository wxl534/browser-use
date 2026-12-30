"""Shared file management and process logging for direct crawlers."""
import codecs
import json
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel
from core.paths import COLLECTIONS, DATA, portable_name

ROOT = Path(__file__).resolve().parents[1]


def save_model(path: Path, value: BaseModel) -> None:
    """Atomically replace a checkpoint or summary."""
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(value.model_dump_json(indent=2), encoding='utf-8')
    temporary.replace(path)


def prepare_cache(options, site: str = "loc") -> Path | None:
    """Archive a known, idle cache on keyword change, before opening its log file."""
    from core.cache_layout import cache_is_locked

    folder = options.cache_dir.expanduser().absolute()
    if folder.is_symlink() or folder.is_junction():
        raise ValueError('缓存目录不能是符号链接或目录联接')
    folder = folder.resolve()
    if folder in (ROOT, DATA, COLLECTIONS) or folder in ROOT.parents or folder == folder.parent:
        raise ValueError('不能将项目根目录或磁盘根目录作为图片缓存')
    if cache_is_locked(folder):
        raise RuntimeError('缓存正在运行，不能归档或同时启动另一个任务')
    old_keyword = None
    for name in (f'{site}_direct_checkpoint.json', f'{site}_progress.json'):
        path = folder / name
        if path.exists():
            old_keyword = json.loads(path.read_text(encoding='utf-8')).get('keyword')
            break
    archived = None
    if old_keyword is not None and (old_keyword != options.keyword or options.new_run):
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', old_keyword).strip(' .')[:100] or 'untitled'
        if stem.upper().split('.')[0] in {'CON', 'PRN', 'AUX', 'NUL', *[f'COM{i}' for i in range(1, 10)], *[f'LPT{i}' for i in range(1, 10)]}:
            stem = '_' + stem
        archived = folder.parent / stem
        index = 1
        while archived.exists() or archived == folder:
            archived = folder.parent / f'{stem}_{datetime.now():%Y%m%d_%H%M%S}_{index}'
            index += 1
        if archived.resolve().parent != folder.parent:
            raise ValueError('归档目标越界')
        folder.rename(archived)
        print(f'旧关键词 {old_keyword!r} 已归档到：{archived}', flush=True)
        rebase_archive_paths(archived, folder)
    folder.mkdir(parents=True, exist_ok=True)
    return archived


def rebase_archive_paths(archive: Path, old_folder: Path) -> None:
    """Keep record/database file paths valid after moving a cache directory."""
    def relocate(value):
        if isinstance(value, dict):
            if 'file_path' in value:
                value['file_path'] = relocate(value['file_path'])
            return value
        name = portable_name(value)
        return name if name and (archive / name).is_file() else value

    records = archive / 'image_record.jsonl'
    if records.exists():
        values = [relocate(json.loads(line)) for line in records.read_text(encoding='utf-8').splitlines() if line.strip()]
        temporary = records.with_suffix('.jsonl.tmp')
        temporary.write_text(''.join(json.dumps(value, ensure_ascii=False) + '\n' for value in values), encoding='utf-8')
        temporary.replace(records)
    database = archive / 'image_catalog.sqlite3'
    if database.exists():
        with closing(sqlite3.connect(database)) as connection, connection:
            for table in ('images', 'orphan_images'):
                columns = {row[1] for row in connection.execute(f'PRAGMA table_info({table})')}
                if 'file_path' not in columns:
                    continue
                for rowid, value in connection.execute(f'SELECT rowid, file_path FROM {table}').fetchall():
                    connection.execute(f'UPDATE {table} SET file_path=? WHERE rowid=?', (relocate(value), rowid))
                if 'metadata_json' in columns:
                    for rowid, value in connection.execute(f'SELECT rowid, metadata_json FROM {table}').fetchall():
                        connection.execute(f'UPDATE {table} SET metadata_json=? WHERE rowid=?',
                            (json.dumps(relocate(json.loads(value)), ensure_ascii=False), rowid))


def stream_process_log(command: list[str], log_file: Path, *, env: dict[str, str], label: str = "LOC") -> int:
    """Tee process-level stdout/stderr, including inherited child output, to UTF-8 log."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open('a', encoding='utf-8', buffering=1, newline='') as log:
        def emit(text: str) -> None:
            log.write(text)
            log.flush()
            try:
                sys.stdout.write(text)
                sys.stdout.flush()
            except UnicodeEncodeError:
                sys.stdout.write(text.encode(sys.stdout.encoding or 'utf-8', errors='replace').decode(sys.stdout.encoding or 'utf-8'))
                sys.stdout.flush()

        emit(f'\n=== {label} run started {datetime.now().astimezone().isoformat()} ===\n日志文件：{log_file}\n')
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
        decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        try:
            while True:
                try:
                    chunk = process.stdout.read1(8192)
                except KeyboardInterrupt:
                    # Windows console Ctrl+C also reaches the child, which performs cleanup.
                    emit('\n收到 Ctrl+C，等待下载进程保存断点及收尾；再次中断将终止进程。\n')
                    chunk = process.stdout.read1(8192)
                if not chunk:
                    break
                emit(decoder.decode(chunk))
            emit(decoder.decode(b'', final=True))
            returncode = process.wait()
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait()
            process.stdout.close()
            emit(f'\n=== {label} run exited {process.returncode} {datetime.now().astimezone().isoformat()} ===\n')
    return returncode
