"""Capture stdout, stderr, nested children, UTF-8 and failure tracebacks."""
import os
import sys

from loc_runner import stream_process_log


def test_complete_log_appends_and_preserves_exit_code(tmp_path, capsys):
    path = tmp_path / 'loc_direct.log'
    path.write_text('previous run\n', encoding='utf-8')
    code = (
        "import sys, subprocess; print('中文进度', flush=True); "
        "print('stderr message', file=sys.stderr, flush=True); "
        "subprocess.run([sys.executable, '-c', \"print('nested child')\"]); "
        "raise RuntimeError('test failure')"
    )
    result = stream_process_log([sys.executable, '-u', '-c', code], path,
        env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    log = path.read_text(encoding='utf-8')
    terminal = capsys.readouterr().out
    assert result == 1
    assert log.startswith('previous run\n')
    for message in ['中文进度', 'stderr message', 'nested child', 'Traceback', 'test failure', 'LOC run exited 1']:
        assert message in log and message in terminal
