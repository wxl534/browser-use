"""Queue direct downloads, one active job per runtime directory."""

import argparse
import signal
from threading import Event, Thread

import portalocker
from core import jobs
from core.site_settings import BUILTINS


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    add = commands.add_parser('add')
    add.add_argument('--site', choices=sorted(BUILTINS), required=True)
    add.add_argument('--keyword', required=True)
    add.add_argument('--target', required=True, type=int)
    commands.add_parser('list')
    for action in ('pause', 'resume'):
        commands.add_parser(action).add_argument('id', type=int)
    commands.add_parser('work').add_argument('--once', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.command == 'add':
            print(jobs.enqueue(jobs.Job.model_validate(vars(args))))
        elif args.command == 'list':
            with jobs.connection() as db:
                for row in db.execute('SELECT * FROM jobs ORDER BY id'):
                    print(
                        row['id'],
                        row['status'],
                        row['site'],
                        row['keyword'],
                        row['target'],
                        'attempts',
                        row['attempts'],
                        'exit',
                        row['result'],
                        row['updated'],
                        f'job-{row["id"]}-{row["folder"]}',
                    )
        elif args.command == 'work':
            stop = Event()
            signal.signal(signal.SIGTERM, lambda *_: stop.set())
            if not args.once:

                def checkpoint_on_stop():
                    stop.wait()
                    jobs.request_shutdown()

                Thread(target=checkpoint_on_stop, daemon=True).start()
            return jobs.work(args.once, stop.is_set)
        else:
            print(jobs.control(args.id, args.command))
    except portalocker.exceptions.LockException:
        parser.error('已有队列工作进程或无法取得运行锁')
    except ValueError as exc:
        parser.error(str(exc))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
