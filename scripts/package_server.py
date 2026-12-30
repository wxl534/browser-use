"""Build a source-only server release without depending on Git tracking."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ('task_queue.py', 'catalog_manager.py', 'direct_runner.py', 'loc_runner.py', 'runner.py', 'worker.py')
PACKAGES = ('core', 'database', 'adapters', 'sites', 'tool_actions', 'browser_use', 'scripts')
TESTS = (
    'direct_runner',
    'loc_runner',
    'loc_image_selection',
    'huntington',
    'catalog_manager',
    'portable_paths',
    'adapter_management',
    'configured_adapter',
    'idp_download_regressions',
    'batch_interrupt',
    'loc_logging',
    'cdp_version_response',
    'server_operations',
)


def sources():
    """Only ship known code/config locations. Never walk image or session trees."""
    for name in (
        *ENTRY,
        '.env.server.example',
        'README.md',
        'WORKFLOW.md',
        'plan.md',
        'LICENSE',
        'pyproject.toml',
        '.python-version',
        'uv.lock',
        '.gitignore',
        'browser_use/py.typed',
        'loc/__init__.py',
        'loc/adapters/base.py',
        'loc/adapters/__init__.py',
        'loc/adapters/loc.py',
        'legacy/Information.md',
        'legacy/__init__.py',
        'legacy/site_tools.py',
        'webapp/backend/requirements.txt',
    ):
        yield ROOT / name
    for subdir in ('', 'adapters', 'sites', 'scripts', 'tool_actions'):
        yield from (ROOT / 'loc/loc_new' / subdir).glob('*.py')
    yield ROOT / 'loc/loc_new/task_config.json'
    for package in PACKAGES:
        for path in (ROOT / package).rglob('*.py'):
            if 'tests' not in path.relative_to(ROOT).parts:
                yield path
    for name in TESTS:
        yield ROOT / 'tests' / f'test_{name}.py'
    for pattern in (
        'configs/sites/*/task_config.json',
        'configs/templates/*.md',
        'deploy/*.service',
        'browser_use/agent/system_prompts/*.md',
        'browser_use/code_use/system_prompt.md',
        'adapters/site_profiles/*.json',
        'adapters/site_profiles/README.md',
        'docs/*.md',
        'docs/project/*.md',
        'webapp/backend/*.py',
        'webapp/README.md',
        'webapp/frontend/*.json',
        'webapp/frontend/index.html',
        'webapp/frontend/*.ts',
        'webapp/frontend/src/**/*',
        'webapp/frontend/public/**/*',
    ):
        for path in ROOT.glob(pattern):
            if path.is_file() and path.suffix.lower() in {
                '.service',
                '.md',
                '.py',
                '.json',
                '.ts',
                '.html',
                '.vue',
                '.js',
                '.css',
                '.svg',
                '.tsx',
            }:
                yield path


def build(destination: Path):
    destination.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        archive = Path(temp) / 'server.tar.gz'
        with tarfile.open(archive, 'w:gz') as out:
            for path in sorted(set(sources())):
                if path.is_symlink() or path.resolve() != path or not path.is_file():
                    raise ValueError(f'Unexpected release path: {path}')
                data = path.read_bytes()
                if path.suffix == '.py':
                    compile(data, path.name, 'exec')
                if path.suffix == '.json' and 'configs' in path.parts:
                    json.loads(data)
                member = tarfile.TarInfo('image-crawler/' + path.relative_to(ROOT).as_posix())
                member.size = len(data)
                out.addfile(member, io.BytesIO(data))
        with archive.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        archive.replace(destination)
        destination.with_suffix('.gz.sha256').write_text(
            f'{digest}  {destination.name}\n', encoding='ascii', newline='\n'
        )
    print(f'{destination} ({destination.stat().st_size:,} bytes)\nSHA256 {digest}')


if __name__ == '__main__':
    build(ROOT / 'dist' / 'image-crawler-linux.tar.gz')
