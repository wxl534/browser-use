"""Persistent single-host FIFO. Only the queue worker owns the execution lock."""

import os
import sqlite3
import subprocess
import sys
import time
import uuid
from contextlib import closing, contextmanager

import portalocker
from pydantic import BaseModel, Field, field_validator

from core.paths import COLLECTIONS, DATA, PROJECT, RUNTIME
from core.direct_engine import LOW_DISK, PAUSED, StopDownload, check_space


class Job(BaseModel):
    site: str
    keyword: str = Field(min_length=1, max_length=256)
    target: int = Field(gt=0)

    @field_validator('keyword')
    @classmethod
    def validate_keyword(cls, value):
        value = ' '.join(value.split())
        if not value or '\0' in value:
            raise ValueError('关键词不能为空或含空字符')
        return value

    @field_validator('site')
    @classmethod
    def validate_site(cls, value):
        from core.site_settings import BUILTINS

        if value not in BUILTINS:
            raise ValueError('未知站点')
        return value


def storage():
    return RUNTIME / 'queue.sqlite3'


def data_path():
    return COLLECTIONS if DATA else PROJECT / 'data/collections'


@contextmanager
def connection():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(storage(), timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS jobs(
            id INTEGER PRIMARY KEY AUTOINCREMENT, site TEXT NOT NULL, keyword TEXT NOT NULL,
            target INTEGER NOT NULL, status TEXT NOT NULL, attempts INTEGER DEFAULT 0,
            result INTEGER, updated TEXT DEFAULT CURRENT_TIMESTAMP, root TEXT NOT NULL, folder TEXT NOT NULL UNIQUE)""")
        yield db


def enqueue(job):
    with connection() as db:
        return db.execute(
            "INSERT INTO jobs(site,keyword,target,status,root,folder) VALUES(?,?,?,'queued',?,?)",
            (job.site, job.keyword, job.target, str(data_path()), uuid.uuid4().hex),
        ).lastrowid


def control(number, action):
    transitions = {
        'pause': {'queued': 'paused', 'running': 'pausing'},
        'resume': {'paused': 'queued', 'failed': 'queued', 'low_disk': 'queued'},
    }
    with connection() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT status FROM jobs WHERE id=?', (number,)).fetchone()
        status = transitions[action].get(row[0]) if row else None
        if not status:
            raise ValueError('任务不存在或状态不允许该操作')
        db.execute('UPDATE jobs SET status=?,updated=CURRENT_TIMESTAMP WHERE id=?', (status, number))
        return status


def pause_requested(number):
    with connection() as db:
        row = db.execute('SELECT status FROM jobs WHERE id=?', (number,)).fetchone()
        return not row or row[0] != 'running'


def claim():
    with connection() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
        if row:
            db.execute(
                """UPDATE jobs SET status='running', attempts=attempts+1,
                       result=NULL, updated=CURRENT_TIMESTAMP WHERE id=?""",
                (row['id'],),
            )
        return row


def execute(row):
    if row['root'] != str(data_path()):
        raise ValueError('数据根已变更，拒绝在其他磁盘重建同一任务')
    job = Job.model_validate(dict(row))
    number = str(row['id'])
    suffix = uuid.UUID(hex=row['folder']).hex
    folder = data_path() / job.site / 'direct' / f'job-{number}-{suffix}'
    if not folder.resolve().is_relative_to(data_path().resolve()):
        raise ValueError('任务目录越界')
    folder.parent.mkdir(parents=True, exist_ok=True)
    check_space(folder.parent)
    env = dict(os.environ, IMAGE_QUEUE_JOB=number, IMAGE_RUNTIME_ROOT=str(RUNTIME), PYTHONUTF8='1')
    cmd = [
        sys.executable,
        '-u',
        str(PROJECT / 'direct_runner.py'),
        '--site',
        job.site,
        '--keyword=' + job.keyword,
        '--target',
        str(job.target),
        '--cache-dir',
        str(folder),
        '--headless',
    ]
    return subprocess.call(cmd, cwd=PROJECT, env=env)


def run_one(stopping=lambda: False):
    row = claim()
    if not row:
        return None
    if stopping():
        request_shutdown()
    number = row['id']
    print(f'任务 {number} {row["site"]} {row["keyword"]}', flush=True)
    try:
        code = execute(row)
    except StopDownload as exc:
        print(exc, flush=True)
        code = LOW_DISK
    except (OSError, ValueError) as exc:
        print(exc, flush=True)
        code = 2
    status = {0: 'done', PAUSED: 'paused', LOW_DISK: 'low_disk', 130: 'paused'}.get(code, 'failed')
    with connection() as db:
        db.execute('BEGIN IMMEDIATE')
        if (
            code == PAUSED
            and db.execute('SELECT status FROM jobs WHERE id=?', (number,)).fetchone()[0] == 'stopping'
        ):
            status = 'queued'
        db.execute(
            'UPDATE jobs SET status=?,result=?,updated=CURRENT_TIMESTAMP WHERE id=?', (status, code, number)
        )
    print(f'任务 {number} {status}', flush=True)
    return code


def request_shutdown():
    # The service requests a checkpoint and leaves the job queued for restart.
    with connection() as db:
        db.execute("UPDATE jobs SET status='stopping' WHERE status='running'")


def work(once=False, stopping=lambda: False):
    RUNTIME.mkdir(parents=True, exist_ok=True)
    with portalocker.Lock(str(RUNTIME / 'queue.lock'), timeout=0):
        with connection() as db:
            db.execute("""UPDATE jobs SET status=CASE status WHEN 'pausing' THEN 'paused' ELSE 'queued' END,
                       updated=CURRENT_TIMESTAMP WHERE status IN ('running','pausing','stopping')""")
        while not stopping():
            result = run_one(stopping)
            if once:
                return result or 0
            if result is None:
                time.sleep(2)
    return 0
