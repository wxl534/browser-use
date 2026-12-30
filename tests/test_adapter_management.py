"""Adapter management regression tests; all removals run in temporary projects."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import runner
from core.site_adaptation import management
import site_codegen

PROJECT = Path(__file__).resolve().parents[1]


def test_codegen_repairs_zero_match_image_selector():
    spec = {
        'detail_candidates': {'image': [{'selector': "img[src*='/wiki/']", 'score': 1000}]},
        'allowed_host_suffixes': ['commons.wikimedia.org'],
    }
    html = """
    <img src="https://upload.wikimedia.org/wikipedia/commons/a/a1/one.jpg">
    <img data-src="https://thumb.wikimedia.org/wikipedia/commons/b/b2/two.jpg">
    <img data-src="https://thumb.wikimedia.org/wikipedia/commons/c/c3/three.jpg">
    <img src="/static/images/logo.svg">
    """
    site_codegen._repair_image_decision(spec, html)
    repaired = spec['detail_candidates']['image'][0]['selector']
    assert repaired == "img[data-src*='thumb.wikimedia.org']"
    assert spec['image_repair']['status'] == 'needs_review'
    assert 'thumb.wikimedia.org' in spec['allowed_host_suffixes']


def write(root: Path, relative: str, text: str) -> Path:
    file = root / relative
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding='utf-8')
    return file


def add_adapter(root: Path, sid: str = 'alpha', status: str = 'draft') -> Path:
    cls = sid.title() + 'Adapter'
    workspace = root / 'generated' / (sid + '_example_org')
    write(root, f'adapters/{sid}.py', f'class {cls}:\n    site_id = {sid!r}\n')
    write(root, f'sites/{sid}.py', '# site models\n')
    write(root, f'tool_actions/navigate_{sid}_search_page.py', '# navigate\n')
    write(root, f'tool_actions/download_current_{sid}_search_page_images.py', '# download\n')
    write(root, f'adapters/__pycache__/{sid}.cpython-311.pyc', 'cached code')
    write(root, str(workspace.relative_to(root) / 'adapter/SITE_CONFIG.json'), json.dumps({
        'site_id': sid, 'site_label': sid.upper(), 'status': status,
        'site_url': 'https://example.org',
        'generated_dir': str(root.parent / 'outside'),
        'cache_dir': str(root.parent / 'outside'),
    }))
    write(root, str(workspace.relative_to(root) / 'adapter/adapters' / f'{sid}.py'), '# generated\n')
    write(root, str(workspace.relative_to(root) / 'adapter/INSTALLED.json'), json.dumps({
        'files': [str(root.parent / 'unrelated.txt')], 'root': str(root.parent),
    }))
    for name in ('source1.html', 'source2.html', 'item.html', 'task1.md'):
        write(root, str(workspace.relative_to(root) / name), 'evidence')
    write(root, str(workspace.relative_to(root) / 'Images/ImagesCache/image.jpg'), 'original image')
    write(root, str(workspace.relative_to(root) / 'Images/ImagesCache/image_record.jsonl'), 'download records')
    write(root, str(workspace.relative_to(root) / 'Images/ImagesCache/progress.json'), '{}')
    return workspace


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / 'project'
    root.mkdir()
    add_adapter(root)
    add_adapter(root, 'beta', 'ready')
    write(root, 'adapters/__init__.py', '''# user comment
try:
    from adapters.alpha import AlphaAdapter
except ImportError:
    AlphaAdapter = None
from adapters.beta import BetaAdapter
__all__ = ['AlphaAdapter', 'BetaAdapter']
''')
    write(root, 'adapters/registry.py', '''try:
    from adapters.alpha import AlphaAdapter
except ImportError:
    AlphaAdapter = None
from adapters.beta import BetaAdapter

def resolve_adapter(url):
    if AlphaAdapter is not None:
        generated = AlphaAdapter()
        if generated.is_results_url(url):
            return generated
    return BetaAdapter()
''')
    write(root, 'core/tools_registry.py', '''from sites.alpha import (
    NavigateAlphaSearchPageParams,
    DownloadCurrentAlphaSearchPageImagesParams,
)
from tool_actions.navigate_alpha_search_page import navigate_alpha_search_page
from tool_actions.download_current_alpha_search_page_images import download_current_alpha_search_page_images
from sites.beta import BetaParams
''')
    write(root, 'scripts/render_task.py', '''# Both adapters deliberately use the same hostname.
_SITE_TOOL_MAP = {
    '共享.example': ('alpha', 'download_current_alpha_search_page_images', 'navigate_alpha_search_page'),
    '共享.example': ('beta', 'download_current_beta_search_page_images', 'navigate_beta_search_page'),
}
''')
    write(root, 'skills/alpha-image-downloader/SKILL.md', 'site-specific skill')
    write(root, 'adapters/base.py', '# shared interface\n')
    write(root, 'skills/plan/README.md', '# unrelated user documentation\n')
    return root


def test_inventory_includes_drafts_and_orphans_but_protects_builtins(project: Path):
    write(project, 'adapters/orphan.py', "class CustomAdapter:\n    site_id = 'orphan'\n")
    for sid in management.BUILTIN_SITE_IDS:
        add_adapter(project, sid)
    entries = management.discover_removable_adapters(project)
    assert {entry.site_id for entry in entries} == {'alpha', 'beta', 'orphan'}
    assert next(entry.status for entry in entries if entry.site_id == 'alpha') == 'draft'


def test_removal_cleans_all_registrations_and_keeps_history(project: Path):
    beta_before = (project / 'adapters/beta.py').read_bytes()
    result = management.remove_adapter(project, 'alpha')
    assert result.site_id == 'alpha'
    assert len(result.updated_files) == 4
    for relative in (
        'adapters/alpha.py', 'sites/alpha.py',
        'tool_actions/navigate_alpha_search_page.py',
        'tool_actions/download_current_alpha_search_page_images.py',
        'adapters/__pycache__/alpha.cpython-311.pyc',
        'generated/alpha_example_org/adapter', 'generated/alpha_example_org/source2.html',
        'skills/alpha-image-downloader',
    ):
        assert not (project / relative).exists()
    for relative in management._SHARED_FILES:
        text = (project / relative).read_text(encoding='utf-8')
        ast.parse(text)
        assert 'AlphaAdapter' not in text
        assert 'sites.alpha' not in text
        assert 'adapters.alpha' not in text
        assert 'current_alpha_' not in text
    assert "'beta'" in (project / 'scripts/render_task.py').read_text(encoding='utf-8')
    assert (project / 'adapters/beta.py').read_bytes() == beta_before
    assert (project / 'adapters/base.py').exists()
    assert (project / 'skills/plan/README.md').exists()
    history = project / 'generated/alpha_example_org/Images/ImagesCache'
    assert (history / 'image.jpg').read_text() == 'original image'
    assert (history / 'image_record.jsonl').read_text() == 'download records'
    assert (history / 'progress.json').exists()
    assert [entry.site_id for entry in management.discover_removable_adapters(project)] == ['beta']
    assert not list(project.glob('.adapter-removal-*'))


def test_optional_download_removal_stays_inside_the_site(project: Path):
    outside = project.parent / 'unrelated.txt'
    outside.write_text('keep')
    management.remove_adapter(project, 'alpha', delete_downloads=True)
    assert not (project / 'generated/alpha_example_org').exists()
    assert (project / 'generated/beta_example_org/Images/ImagesCache/image.jpg').exists()
    assert outside.read_text() == 'keep'


@pytest.mark.parametrize('sid', ['idp', 'loc', 'kyohaku', 'cadai', 'base', 'registry', '../alpha', 'ALPHA', ''])
def test_invalid_and_protected_targets_do_not_modify_files(project: Path, sid: str):
    before = (project / 'adapters/__init__.py').read_bytes()
    with pytest.raises(ValueError):
        management.remove_adapter(project, sid)
    assert (project / 'adapters/alpha.py').exists()
    assert (project / 'adapters/__init__.py').read_bytes() == before


def test_active_download_blocks_removal(project: Path):
    write(project, 'generated/alpha_example_org/Images/ImagesCache/run.lock', json.dumps({'pid': os.getpid()}))
    with pytest.raises(RuntimeError, match='仍在运行'):
        management.remove_adapter(project, 'alpha')
    assert (project / 'adapters/alpha.py').exists()


def test_unknown_references_abort_before_modification(project: Path):
    file = project / 'adapters/registry.py'
    file.write_text(file.read_text() + '\ncustom = AlphaAdapter()\n')
    with pytest.raises(ValueError, match='自定义代码引用'):
        management.remove_adapter(project, 'alpha')
    assert (project / 'adapters/alpha.py').exists()
    assert (project / 'generated/alpha_example_org/source2.html').exists()


def test_failed_registration_write_rolls_back_files(project: Path, monkeypatch):
    original = Path.write_bytes
    registry = project / 'core/tools_registry.py'
    snapshots = {project / file: (project / file).read_bytes() for file in management._SHARED_FILES}
    failed = False

    def fail_once(file, content):
        nonlocal failed
        if file == registry and not failed:
            failed = True
            raise PermissionError('simulated write failure')
        return original(file, content)

    monkeypatch.setattr(Path, 'write_bytes', fail_once)
    with pytest.raises(PermissionError, match='simulated'):
        management.remove_adapter(project, 'alpha')
    assert (project / 'adapters/alpha.py').exists()
    assert (project / 'generated/alpha_example_org/source2.html').exists()
    assert all(file.read_bytes() == data for file, data in snapshots.items())


def test_conflicting_workspace_ownership_is_rejected(project: Path):
    write(project, 'generated/alpha_example_org/adapter/site_spec.json', '{"site_id":"beta"}')
    with pytest.raises(ValueError, match='不同适配器标识'):
        management.remove_adapter(project, 'alpha')
    assert (project / 'adapters/alpha.py').exists()


def test_symlink_descendant_is_rejected_before_removal(project: Path, monkeypatch):
    sentinel = project / 'generated/alpha_example_org/source2.html'
    original = Path.is_symlink
    monkeypatch.setattr(Path, 'is_symlink', lambda file: file == sentinel or original(file))
    with pytest.raises(ValueError, match='符号链接'):
        management.remove_adapter(project, 'alpha')
    assert (project / 'adapters/alpha.py').exists()


def test_profile_only_adapter_is_removable(project: Path):
    write(project, 'adapters/site_profiles/profile.json', '{"site_id":"profile","site_label":"Profile"}')
    management.remove_adapter(project, 'profile')
    assert not (project / 'adapters/site_profiles/profile.json').exists()
    assert (project / 'adapters/alpha.py').exists()


@pytest.mark.skipif(not (PROJECT / 'adapters/knmdb.py').exists(), reason='当前工作区没有 knmdb 适配器源码')
def test_actual_project_registrations_can_remove_knmdb_without_kyohaku(tmp_path: Path):
    for relative in management._SHARED_FILES:
        write(tmp_path, relative, (PROJECT / relative).read_text(encoding='utf-8'))
    write(tmp_path, 'adapters/knmdb.py', (PROJECT / 'adapters/knmdb.py').read_text(encoding='utf-8'))
    result = management.remove_adapter(tmp_path, 'knmdb')
    assert len(result.updated_files) == 4
    for relative in management._SHARED_FILES:
        source = (tmp_path / relative).read_text(encoding='utf-8')
        ast.parse(source)
        assert 'KnmdbAdapter' not in source
    source = (tmp_path / 'scripts/render_task.py').read_text(encoding='utf-8')
    mapping = next(node.value for node in ast.parse(source).body
                   if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '_SITE_TOOL_MAP' for t in node.targets))
    assert ast.literal_eval(mapping)['knmdb.kyohaku.go.jp'][0] == 'kyohaku'


def answers(monkeypatch, values):
    iterator = iter(values)
    monkeypatch.setattr('builtins.input', lambda prompt='': next(iterator))


@pytest.mark.parametrize(('choice', 'expected'), [('1', 'crawl'), ('', 'crawl'), ('2', 'adapt'), ('3', 'delete'), ('q', None)])
def test_operation_menu(monkeypatch, choice, expected):
    answers(monkeypatch, ['invalid', choice])
    assert runner.select_operation() == expected


def test_new_url_rejects_incomplete_and_non_http(monkeypatch):
    answers(monkeypatch, ['example.org', 'file:///tmp/test', 'https://example.org/search'])
    assert runner.prompt_new_site_url() == 'https://example.org/search'


def test_delete_menu_number_removes_one_adapter_without_confirmation(project: Path, monkeypatch, capsys):
    monkeypatch.setattr(runner, 'BASE_DIR', project)
    answers(monkeypatch, ['', '99', '1'])
    runner.delete_adapter_menu()
    assert not (project / 'adapters/alpha.py').exists()
    assert (project / 'adapters/beta.py').exists()
    assert '历史下载数据保留在' in capsys.readouterr().out


def test_delete_menu_back_does_nothing(project: Path, monkeypatch):
    monkeypatch.setattr(runner, 'BASE_DIR', project)
    answers(monkeypatch, ['0'])
    runner.delete_adapter_menu()
    assert (project / 'adapters/alpha.py').exists()


def test_existing_site_menu_rejects_draft_then_selects_ready(monkeypatch):
    monkeypatch.setattr(runner, 'get_site_configs', lambda: {
        'draft': {'label': 'Draft', 'status': 'draft'},
        'ready': {'label': 'Ready', 'status': 'ready'},
    })
    answers(monkeypatch, ['1', '2'])
    assert runner.select_site()[0] == 'ready'


def test_explicit_unverified_site_cannot_fall_back_to_crawling(monkeypatch):
    monkeypatch.setattr(runner, '_resolve_site_from_url', lambda value: None)
    monkeypatch.setattr(runner, 'get_site_configs', lambda: {
        'alpha': {'label': 'Alpha', 'site_url': 'https://example.org', 'status': 'legacy_unverified'},
    })
    with pytest.raises(ValueError, match='尚未通过验证'):
        runner.select_site('https://example.org/search')


def test_main_adapt_routes_to_existing_discovery(monkeypatch):
    monkeypatch.setattr(runner, 'parse_args', lambda: SimpleNamespace(
        operation=None, site=None, resume=False, new_run=False,
    ))
    answers(monkeypatch, ['2', 'https://example.org'])
    calls = []
    monkeypatch.setattr(runner, 'run_new_site_codegen', lambda url: calls.append(url) or 7)
    assert runner.main() == 7
    assert calls == ['https://example.org']


def test_main_delete_returns_to_startup_menu(monkeypatch):
    monkeypatch.setattr(runner, 'parse_args', lambda: SimpleNamespace(
        operation=None, site=None, resume=False, new_run=False,
    ))
    answers(monkeypatch, ['3', 'q'])
    calls = []
    monkeypatch.setattr(runner, 'delete_adapter_menu', lambda: calls.append('delete'))
    assert runner.main() == 0
    assert calls == ['delete']


def test_explicit_new_site_keeps_automation_without_startup_prompt(monkeypatch):
    monkeypatch.setattr(runner, 'parse_args', lambda: SimpleNamespace(
        operation=None, site='https://new.example.org', resume=False, new_run=False,
    ))
    monkeypatch.delenv('BROWSER_USE_GENERATED_WORKSPACE', raising=False)
    monkeypatch.setattr(runner, 'select_site', lambda url: (runner.NEW_SITE_KEY, {
        'site_id': 'new_example_org', 'site_url': url,
    }))
    monkeypatch.setattr(runner, 'select_operation', lambda: pytest.fail('must not prompt'))
    monkeypatch.setattr(runner, 'run_new_site_codegen', lambda url: 9)
    assert runner.main() == 9
