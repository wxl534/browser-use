"""Inventory and remove generated site adapters without importing browser tools."""
from __future__ import annotations

import ast
import importlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from core.cache_layout import cache_is_locked

BUILTIN_SITE_IDS = frozenset({'idp', 'loc', 'kyohaku', 'cadai', 'huntington'})
_SHARED_ADAPTER_MODULES = frozenset({'__init__', 'base', 'registry', 'iiif', 'generic_config', 'configured_dom'})
_SHARED_FILES = (
    'adapters/__init__.py',
    'adapters/registry.py',
    'core/tools_registry.py',
    'scripts/render_task.py',
)
_HISTORY_NAMES = frozenset({'images', 'imagescache', 'image', 'history', 'downloads', 'browseruse_agent_data'})


class RemovableAdapter(BaseModel):
    """An adapter discovered from local artifacts; manifest paths are not trusted."""

    model_config = ConfigDict(extra='forbid')
    site_id: str = Field(pattern=r'^[a-z][a-z0-9_]*$')
    label: str
    status: str = 'legacy_unverified'
    workspaces: list[Path] = Field(default_factory=list)
    profile_files: list[Path] = Field(default_factory=list)


class AdapterRemovalResult(BaseModel):
    """Files removed and historical data retained by one completed removal."""

    site_id: str
    removed_paths: list[Path] = Field(default_factory=list)
    updated_files: list[Path] = Field(default_factory=list)
    retained_data: list[Path] = Field(default_factory=list)
    cleanup_warning: str = ''


def _site_id(raw: object) -> str:
    value = re.sub(r'[^a-z0-9_]+', '_', str(raw or '').lower()).strip('_')
    if not re.fullmatch(r'[a-z][a-z0-9_]*', value):
        return ''
    return value


def _read_json(file: Path) -> dict:
    try:
        value = json.loads(file.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _checked_path(root: Path, target: Path) -> Path:
    """Reject escapes and symbolic links/junctions before any mutation."""
    root = root.resolve()
    target = Path(target)
    if not target.is_absolute():
        target = root / target
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f'路径不属于项目目录：{target}') from exc
    if not relative.parts or '..' in relative.parts or relative.parts[0] in {'.git', '.codex', '.agents'}:
        raise ValueError(f'拒绝清理共享或越界目录：{target}')
    current = root
    for part in relative.parts:
        current = current / part
        is_junction = bool(getattr(current, 'is_junction', lambda: False)())
        if not is_junction and os.name == 'nt':
            try:
                is_junction = bool(current.stat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            except (AttributeError, OSError):
                is_junction = False
        if current.is_symlink() or is_junction:
            raise ValueError(f'拒绝跟随符号链接或目录联接：{current}')
    resolved = target.resolve()
    if not resolved.is_relative_to(root) or resolved == root:
        raise ValueError(f'路径解析后不属于项目目录：{target}')
    return target


def _check_tree(root: Path, target: Path) -> None:
    """Check every descendant before recursively moving or deleting a directory."""
    _checked_path(root, target)
    if target.is_dir():
        for child in target.iterdir():
            _check_tree(root, child)


def _adapter_classes(file: Path, site_id: str | None = None) -> dict[str, str]:
    try:
        tree = ast.parse(file.read_text(encoding='utf-8-sig'))
    except (OSError, SyntaxError):
        return {}
    found: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for statement in node.body:
            targets = statement.targets if isinstance(statement, ast.Assign) else (
                [statement.target] if isinstance(statement, ast.AnnAssign) else []
            )
            if any(isinstance(target, ast.Name) and target.id == 'site_id' for target in targets):
                value = getattr(statement, 'value', None)
                sid = _site_id(value.value) if isinstance(value, ast.Constant) else ''
                if sid and (site_id is None or sid == site_id):
                    found[node.name] = sid
    return found


def discover_removable_adapters(root: Path) -> list[RemovableAdapter]:
    """Include drafts, legacy installs and orphan modules; protect built-in sites."""
    root = root.resolve()
    entries: dict[str, RemovableAdapter] = {}

    def add(raw_id: object, label: object = '', status: object = '') -> RemovableAdapter | None:
        sid = _site_id(raw_id)
        if not sid or sid in BUILTIN_SITE_IDS or sid in _SHARED_ADAPTER_MODULES:
            return None
        if sid not in entries:
            entries[sid] = RemovableAdapter(site_id=sid, label=str(label or sid), status=str(status or 'legacy_unverified'))
        elif label:
            entries[sid].label = str(label)
        return entries[sid]

    generated = root / 'generated'
    if generated.exists():
        _checked_path(root, generated)
        for workspace in sorted(generated.iterdir()):
            _checked_path(root, workspace)
            if not workspace.is_dir() or workspace.name.lower() in _HISTORY_NAMES:
                continue
            metadata = [
                _read_json(workspace / 'adapter' / 'SITE_CONFIG.json'),
                _read_json(workspace / 'adapter' / 'site_spec.json'),
                _read_json(workspace / 'discovery_result.json'),
            ]
            ids = {_site_id(data.get('site_id')) for data in metadata if data.get('site_id')}
            ids.discard('')
            if len(ids) > 1:
                raise ValueError(f'工作目录包含不同适配器标识，无法确定归属：{workspace}')
            data = next((item for item in metadata if _site_id(item.get('site_id'))), {})
            entry = add(data.get('site_id'), data.get('site_label'), data.get('status'))
            if entry is not None:
                entry.workspaces.append(workspace)

    adapter_dir = root / 'adapters'
    if adapter_dir.exists():
        _checked_path(root, adapter_dir)
        for file in sorted(adapter_dir.glob('*.py')):
            _checked_path(root, file)
            if file.stem in _SHARED_ADAPTER_MODULES:
                continue
            for sid in _adapter_classes(file).values():
                if sid == file.stem:
                    add(sid)

    profiles = root / 'adapters' / 'site_profiles'
    if profiles.exists():
        _checked_path(root, profiles)
        for file in sorted(profiles.glob('*.json')):
            _checked_path(root, file)
            data = _read_json(file)
            entry = add(data.get('site_id'), data.get('site_label'), 'profile')
            if entry is not None:
                entry.profile_files.append(file)
    return sorted(entries.values(), key=lambda item: item.site_id)


def _remove_registrations(source: str, site_id: str, class_names: set[str]) -> str:
    """Remove exact AST entries, retaining unrelated formatting and comments."""
    tree = ast.parse(source)
    lines = source.splitlines(keepends=True)
    line_starts = [0]
    for line in lines:
        line_starts.append(line_starts[-1] + len(line))

    def offset(line: int, column: int) -> int:
        # AST columns count UTF-8 bytes, not Python characters.
        prefix = lines[line - 1].encode('utf-8')[:column].decode('utf-8')
        return line_starts[line - 1] + len(prefix)

    edits: list[tuple[int, int]] = []
    modules = {
        f'adapters.{site_id}',
        f'sites.{site_id}',
        f'tool_actions.navigate_{site_id}_search_page',
        f'tool_actions.download_current_{site_id}_search_page_images',
    }
    symbols = set(class_names)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in modules:
            symbols.update(alias.asname or alias.name for alias in node.names)

    def remove_statement(node: ast.AST) -> None:
        edits.append((line_starts[node.lineno - 1], line_starts[node.end_lineno]))

    def remove_element(first: ast.AST, last: ast.AST) -> None:
        start = offset(first.lineno, first.col_offset)
        end = offset(last.end_lineno, last.end_col_offset)
        after = end
        while after < len(source) and source[after] in ' \t':
            after += 1
        if source[after:after + 1] == ',':
            end = after + 1
        edits.append((start, end))

    def matching_import(node: ast.AST) -> bool:
        return isinstance(node, ast.ImportFrom) and node.module in modules

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.Try) and node.body and all(matching_import(child) for child in node.body):
            # Only remove generated optional-import wrappers, not unrelated handlers.
            if node.orelse or node.finalbody or any(
                not isinstance(statement, ast.Assign)
                or not all(isinstance(target, ast.Name) and target.id in symbols for target in statement.targets)
                or not isinstance(statement.value, ast.Constant)
                or statement.value.value is not None
                for handler in node.handlers for statement in handler.body
            ):
                raise ValueError(f'{site_id} 的导入块包含自定义逻辑，无法自动清理')
            remove_statement(node)
            return
        if matching_import(node):
            remove_statement(node)
            return
        if isinstance(node, ast.If):
            names = {part.id for part in ast.walk(node.test) if isinstance(part, ast.Name)}
            if names and names <= symbols:
                remove_statement(node)
                return
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            target_names = {target.id for target in targets if isinstance(target, ast.Name)}
            value = node.value
            if '__all__' in target_names and isinstance(value, (ast.List, ast.Tuple)):
                for element in value.elts:
                    if isinstance(element, ast.Constant) and element.value in symbols:
                        remove_element(element, element)
            if '_SITE_TOOL_MAP' in target_names and isinstance(value, ast.Dict):
                for key, item in zip(value.keys, value.values):
                    if key is not None and isinstance(item, (ast.Tuple, ast.List)) and item.elts:
                        first = item.elts[0]
                        if isinstance(first, ast.Constant) and first.value == site_id:
                            remove_element(key, item)
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    # Merge overlapping ranges before applying edits from right to left.
    merged: list[list[int]] = []
    for start, end in sorted(edits):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    updated = source
    for start, end in reversed(merged):
        updated = updated[:start] + updated[end:]
    compiled = ast.parse(updated)
    remaining = {node.id for node in ast.walk(compiled) if isinstance(node, ast.Name)} & symbols
    if remaining:
        raise ValueError(f'{site_id} 仍被自定义代码引用：{", ".join(sorted(remaining))}')
    return updated


def _is_history(path: Path) -> bool:
    name = path.name.lower()
    return name in _HISTORY_NAMES or name.startswith(('image_', 'imagescache_'))


def remove_adapter(root: Path, site_id: str, *, delete_downloads: bool = False) -> AdapterRemovalResult:
    """Remove an inventoried generated adapter and its exact registrations.

    No confirmation prompt is added here: choosing its menu number is the action.
    All source edits are checked before files are staged, and failed edits roll back.
    """
    root = root.resolve()
    if site_id != _site_id(site_id) or site_id in BUILTIN_SITE_IDS or site_id in _SHARED_ADAPTER_MODULES:
        raise ValueError('只能删除列表中的新增适配器，不能删除内置站点或共享模块。')
    entries = {entry.site_id: entry for entry in discover_removable_adapters(root)}
    if site_id not in entries:
        raise ValueError(f'未找到可删除的适配器：{site_id}')
    from core.paths import DATA, cache_path
    if DATA and cache_is_locked(cache_path(site_id, 'agent', root)):
        raise RuntimeError('该站点仍在运行，请结束任务后再删除')
    entry = entries[site_id]
    paths: set[Path] = set(entry.profile_files)
    retained: list[Path] = []
    for workspace in entry.workspaces:
        _check_tree(root, workspace)
        for lock_file in workspace.rglob('run.lock'):
            # A test or a same-process caller may own the lock.  Recognize
            # that PID directly before invoking the platform process probe;
            # this avoids a Windows os.kill(pid, 0) edge case while retaining
            # normal stale-lock detection for other processes.
            same_process = False
            try:
                lock_data = json.loads(lock_file.read_text(encoding='utf-8'))
                same_process = int(lock_data.get('pid') or 0) == os.getpid()
            except (OSError, ValueError, TypeError):
                pass
            if same_process or cache_is_locked(lock_file.parent):
                raise RuntimeError(f'该站点仍在运行，请结束任务后再删除：{lock_file.parent}')
        if delete_downloads:
            paths.add(workspace)
        else:
            for child in workspace.iterdir():
                if _is_history(child):
                    retained.append(child)
                else:
                    paths.add(child)

    names = (
        ('adapters', site_id),
        ('sites', site_id),
        ('tool_actions', f'navigate_{site_id}_search_page'),
        ('tool_actions', f'download_current_{site_id}_search_page_images'),
    )
    class_names = {''.join(part.title() for part in site_id.split('_')) + 'Adapter'}
    for directory, stem in names:
        file = _checked_path(root, root / directory / f'{stem}.py')
        if file.exists():
            paths.add(file)
            if directory == 'adapters':
                class_names.update(_adapter_classes(file, site_id))
        cache = _checked_path(root, root / directory / '__pycache__')
        if cache.exists():
            paths.update(cache.glob(f'{stem}.*.pyc'))
    skill = _checked_path(root, root / 'skills' / f'{site_id}-image-downloader')
    if skill.exists():
        paths.add(skill)

    originals: dict[Path, bytes] = {}
    replacements: dict[Path, bytes] = {}
    for relative in _SHARED_FILES:
        file = _checked_path(root, root / relative)
        if not file.exists():
            continue
        raw = file.read_bytes()
        source = raw.decode('utf-8-sig')
        updated = _remove_registrations(source, site_id, class_names)
        if updated != source:
            compile(updated, str(file), 'exec')
            originals[file] = raw
            encoded = updated.encode('utf-8')
            replacements[file] = (b'\xef\xbb\xbf' + encoded) if raw.startswith(b'\xef\xbb\xbf') else encoded

    # Never follow file paths from INSTALLED.json/SITE_CONFIG.json for deletion.
    ordered = sorted(paths, key=lambda item: (len(item.parts), str(item)))
    selected: list[Path] = []
    for target in ordered:
        _check_tree(root, target)
        if target.exists() and not any(target.is_relative_to(parent) for parent in selected):
            selected.append(target)

    staging = Path(tempfile.mkdtemp(prefix='.adapter-removal-', dir=root))
    _checked_path(root, staging)
    moved: list[tuple[Path, Path]] = []
    try:
        for target in selected:
            destination = staging / target.relative_to(root)
            _checked_path(root, destination)
            destination.parent.mkdir(parents=True, exist_ok=True)
            target.rename(destination)
            moved.append((target, destination))
        for file, data in replacements.items():
            _checked_path(root, file)
            file.write_bytes(data)
    except Exception:
        for file, data in originals.items():
            file.write_bytes(data)
        for target, destination in reversed(moved):
            if destination.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                _checked_path(root, target)
                destination.rename(target)
        _check_tree(root, staging)
        shutil.rmtree(staging)
        raise

    warning = ''
    try:
        _check_tree(root, staging)
        shutil.rmtree(staging)
    except OSError as exc:
        warning = f'适配器已移除，但暂存文件清理失败：{staging} ({exc})'
    for workspace in entry.workspaces:
        if workspace.exists() and not any(workspace.iterdir()):
            _checked_path(root, workspace)
            workspace.rmdir()
    for name in (
        'render_task', 'scripts.render_task', 'adapters.registry', 'adapters',
        f'adapters.{site_id}', f'sites.{site_id}',
        f'tool_actions.navigate_{site_id}_search_page',
        f'tool_actions.download_current_{site_id}_search_page_images',
    ):
        sys.modules.pop(name, None)
    importlib.invalidate_caches()
    return AdapterRemovalResult(
        site_id=site_id,
        removed_paths=selected,
        updated_files=list(replacements),
        retained_data=retained,
        cleanup_warning=warning,
    )
