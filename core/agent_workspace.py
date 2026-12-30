"""Agent workspace selection, state backup and execution limits."""

import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from core.cache_layout import cache_has_content, cache_is_locked
from core.task_parse import sanitize_run_folder_name

IMAGE_EXTENSIONS = ('*.tif', '*.tiff', '*.png', '*.jpg', '*.jpeg', '*.gif', '*.webp')
CACHE_BASE_NAME = 'ImagesCache'


def archive_cache(images_root: Path, cache_dir: Path, keyword: str) -> Path | None:
    if not cache_has_content(cache_dir):
        return None
    archive_name = sanitize_run_folder_name(keyword)
    target_dir = images_root / archive_name
    if target_dir.exists():
        target_dir = images_root / f'{archive_name}_{datetime.now().strftime("%Y%m%d_%H%M%S")}'
    shutil.move(str(cache_dir), str(target_dir))
    print(f'🗃️ 已归档上一次运行缓存：{cache_dir} -> {target_dir}')
    return target_dir


def select_active_cache_dir(
    base_dir: Path, *, resume_run: bool, keyword: str, explicit_run_dir: Path | None = None
) -> Path:
    """
    选择本次运行的 ImagesCache.新流程会先把旧 ImagesCache 归档为搜索词目录.
    如果已有运行中的 lock,则使用 ImagesCache_01 / _02.

    当外部 supervisor(auto_run_until_target.py)通过 BROWSER_USE_RUN_DIR 显式指定目录时,
    直接使用它:supervisor 已经负责归档旧缓存/选择续跑目录,main.py 不应再独立挑目录,
    否则两套系统可能各算各的,把图片下到不同的 ImagesCache_xx 而导致进度对不上.
    """
    if explicit_run_dir is not None:
        run_dir = Path(explicit_run_dir).expanduser()
        if not run_dir.is_absolute():
            run_dir = (base_dir / run_dir).resolve()
        run_dir.mkdir(parents=True, exist_ok=True)
        return run_dir

    images_root = base_dir / 'Images'
    images_root.mkdir(parents=True, exist_ok=True)
    base_cache = images_root / CACHE_BASE_NAME

    if not resume_run and base_cache.exists() and not cache_is_locked(base_cache):
        archive_cache(images_root, base_cache, keyword)

    candidates = [base_cache, *[images_root / f'{CACHE_BASE_NAME}_{index:02d}' for index in range(1, 100)]]
    if resume_run:
        for candidate in candidates:
            if candidate.exists() and not cache_is_locked(candidate):
                return candidate

    for candidate in candidates:
        if not cache_is_locked(candidate):
            if not resume_run and cache_has_content(candidate):
                archive_cache(images_root, candidate, keyword)
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
    raise RuntimeError('没有可用的 ImagesCache 目录;请检查并关闭其他运行中的任务.')


def write_run_lock(run_dir: Path, keyword: str, target_image_count: int, resume_run: bool) -> None:
    lock = {
        'pid': os.getpid(),
        'keyword': keyword,
        'target_count': target_image_count,
        'resume': resume_run,
        'started_at': datetime.now().isoformat(),
        'run_dir': str(run_dir),
    }
    (run_dir / 'run.lock').write_text(json.dumps(lock, ensure_ascii=False, indent=2), encoding='utf-8')
    (run_dir / 'run_config.json').write_text(json.dumps(lock, ensure_ascii=False, indent=2), encoding='utf-8')


def read_task_file(task_file: Path) -> str:
    """
    同步读取 task 文件内容,避免在 async main 中直接做阻塞文件 I/O.
    """
    return task_file.read_text(encoding='utf-8').strip()


def build_agent_run_limits(target_image_count: int) -> tuple[int, int, int]:
    """
    根据目标下载数量设置运行限制.下载任务主要靠批量工具完成,
    不应允许 LLM 超时/浏览器异常累计到上千次才停止.
    """
    safe_target = max(1, target_image_count)
    max_failures = min(80, max(20, safe_target // 20))
    max_actions_per_step = 4 if safe_target >= 25 else 3
    max_steps = max(1000, safe_target * 20)
    return max_failures, max_actions_per_step, max_steps


def backup_runtime_state(run_dir: Path, files: list[Path]) -> Path | None:
    """
    清理运行状态前先完整备份 browseruse_agent_data,并补充备份旧版 image/rename_record.txt.
    """
    existing_files = [path for path in files if path.exists() and path.is_file()]
    if not cache_has_content(run_dir) and not existing_files:
        return None

    backup_dir = run_dir.parent / f'{run_dir.name}_backup_{datetime.now().strftime("%Y%m%d_%H%M%S")}'
    backup_dir.mkdir(parents=True, exist_ok=True)
    if cache_has_content(run_dir):
        shutil.copytree(run_dir, backup_dir / run_dir.name, dirs_exist_ok=True)
    for path in existing_files:
        relative_path = path.relative_to(run_dir)
        target_path = backup_dir / relative_path
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target_path)
    return backup_dir


def prepare_runtime_state(run_dir: Path, reset_state: bool = True) -> tuple[Path, Path]:
    """
    初始化本次运行需要的目录和状态文件,避免旧结果污染长任务.
    """
    image_dir = run_dir
    agent_data_dir = run_dir
    rename_record_file = run_dir / 'rename_record.txt'
    image_record_file = run_dir / 'image_record.jsonl'
    temple_info_file = run_dir / 'temple_photo_info.md'
    idp_progress_file = run_dir / 'idp_progress.json'

    run_dir.mkdir(parents=True, exist_ok=True)

    if reset_state:
        backup_dir = backup_runtime_state(
            run_dir,
            [rename_record_file, image_record_file, temple_info_file, idp_progress_file],
        )
        if backup_dir:
            print(f'🛟 已完整备份旧 ImagesCache 到：{backup_dir}')

    if reset_state and rename_record_file.exists():
        rename_record_file.unlink()

    if reset_state:
        for path in list(run_dir.iterdir()):
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()

    return image_dir, agent_data_dir


def count_existing_image_files(image_dir: Path) -> int:
    """
    统计 image 目录中的本地图片文件数量,用于判断是否更适合默认续跑.
    """
    if not image_dir.exists():
        return 0
    total = 0
    for pattern in IMAGE_EXTENSIONS:
        total += len([path for path in image_dir.glob(pattern) if path.is_file()])
    return total


def site_tools(original, site_id: str):
    """Keep common actions and this site's actions without mutating global registrations."""
    scoped = type(original)(exclude_actions=list(original.registry.exclude_actions))
    allowed = {f'navigate_{site_id}_search_page', f'download_current_{site_id}_search_page_images'}
    scoped.registry.registry.actions = {
        key: action
        for key, action in original.registry.registry.actions.items()
        if key in allowed
        or not (
            (key.startswith('navigate_') and key.endswith('_search_page'))
            or (key.startswith('download_current_') and key.endswith('_search_page_images'))
        )
    }
    return scoped
