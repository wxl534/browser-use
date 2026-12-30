#!/usr/bin/env python
"""给图片和 image_record.jsonl 增加网站前缀，并导入目标文件夹的 SQLite 数据库。

示例:
    python scripts/prefix_images_and_import.py \
        --folder "./collection" \
        --site kyohaku \
        --keyword temple

脚本可以重复运行。图片名开头的数字序号段（例如 ``012_``）会被移除。
使用 ``--remove-sequence`` 时，还会移除站点前缀之后的序号段，
例如 ``kyohaku_buddhist_013_Gatten.jpg`` 会变为
``kyohaku_buddhist_Gatten.jpg``。
最终格式为 ``<site>_<keyword>_<image_name>``；keyword 为空时省略。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import uuid
from pathlib import Path


from core.paths import portable_name
from database.importer import import_records

IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.tif', '.tiff'}
DEFAULT_RECORD_NAME = 'image_record.jsonl'
DEFAULT_DB_NAME = 'image_catalog.sqlite3'


def normalize_prefix(value: str) -> str:
    prefix = re.sub(r'[^\w-]+', '_', value.strip()).strip('_-').lower()
    if not prefix:
        raise ValueError('网站缩写不能为空，且必须包含字母或数字。')
    return prefix


def read_records(record_file: Path) -> list[dict]:
    records: list[dict] = []
    invalid: list[str] = []
    for line_number, line in enumerate(record_file.read_text(encoding='utf-8').splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            invalid.append(f'第 {line_number} 行 JSON 无效: {exc}')
            continue
        if not isinstance(value, dict):
            invalid.append(f'第 {line_number} 行不是 JSON 对象')
            continue
        records.append(value)
    if invalid:
        raise ValueError('\n'.join(invalid[:10]))
    return records


def image_files(folder: Path) -> list[Path]:
    return sorted(
        [path for path in folder.iterdir() if not path.is_symlink() and path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
         and not re.search(r'(?:^|_)pending_\d+', path.name, re.I)],
        key=lambda path: path.name.casefold(),
    )


def clean_image_name(
    file_name: str,
    prefix: str,
    keyword: str = '',
    remove_sequence: bool = False,
) -> str:
    """移除已有站点前缀和图片名开头的数字序号段。"""
    name = file_name
    site_marker = f'{prefix}_'
    if name.casefold().startswith(site_marker.casefold()):
        name = name[len(site_marker):]
    if keyword:
        keyword_marker = f'{keyword}_'
        if name.casefold().startswith(keyword_marker.casefold()):
            name = name[len(keyword_marker):]
    # 兼容 012_、001_、1234_ 等序号形式，只处理图片名开头的数字段。
    name = re.sub(r'^\d{3,}_+', '', name)
    if remove_sequence:
        # 例如 buddhist_013_Gatten.jpg -> buddhist_Gatten.jpg。
        # 只移除第一个独立的三位以上数字段，避免误改文件哈希。
        name = re.sub(r'(?<=_)\d{3,}_+', '', name, count=1)
    return name


def extract_sequence(file_name: str, prefix: str, keyword: str = '') -> int | None:
    """提取清理前文件名中的三位以上数字序号，用于重复名称排序。"""
    name = file_name
    site_marker = f'{prefix}_'
    if name.casefold().startswith(site_marker.casefold()):
        name = name[len(site_marker):]
    if keyword:
        keyword_marker = f'{keyword}_'
        if name.casefold().startswith(keyword_marker.casefold()):
            name = name[len(keyword_marker):]
    match = re.search(r'(?<![A-Za-z0-9])(\d{3,})_', name)
    return int(match.group(1)) if match else None


def append_duplicate_suffix(file_name: str, suffix_number: int) -> str:
    path = Path(file_name)
    return f'{path.stem}_{suffix_number}{path.suffix}'


def build_rename_map(
    files: list[Path],
    prefix: str,
    keyword: str = '',
    remove_sequence: bool = False,
) -> dict[str, str]:
    marker = f'{prefix}_'
    keyword_marker = f'{keyword}_' if keyword else ''
    mapping: dict[str, str] = {}
    source_names = {path.name.casefold() for path in files}
    planned: list[tuple[Path, str, int | None]] = []
    for path in files:
        cleaned_name = clean_image_name(path.name, prefix, keyword, remove_sequence)
        new_name = f'{marker}{keyword_marker}{cleaned_name}'
        planned.append((path, new_name, extract_sequence(path.name, prefix, keyword)))

    grouped: dict[str, list[tuple[Path, str, int | None]]] = {}
    for entry in planned:
        grouped.setdefault(entry[1].casefold(), []).append(entry)

    target_names: set[str] = set()
    for group in grouped.values():
        base_name = group[0][1]
        sequences = {sequence for _, _, sequence in group}
        if len(group) > 1 and len(sequences) > 1 and None not in sequences:
            # 清理序号后产生同名文件时，按原始序号排序并添加稳定后缀。
            group.sort(key=lambda entry: (entry[2], entry[0].name.casefold()))
            resolved_names = {
                path.name: append_duplicate_suffix(base_name, index)
                for index, (path, _, _) in enumerate(group, start=1)
            }
        elif len(group) > 1:
            raise ValueError(
                f'目标文件冲突: 多个文件都会变成 {base_name}，但无法根据原始序号安全区分。'
            )
        else:
            resolved_names = {group[0][0].name: base_name}

        for path, _, _ in group:
            new_name = resolved_names[path.name]
            if new_name.casefold() in target_names:
                raise ValueError(f'重命名目标冲突: {new_name}')
            if new_name.casefold() in source_names and new_name.casefold() != path.name.casefold():
                raise ValueError(
                    f'目标文件已存在，无法安全重命名: {new_name}。'
                    '请先处理同名文件，避免覆盖已有图片。'
                )
            target_names.add(new_name.casefold())
            if new_name != path.name:
                mapping[path.name] = new_name
    return mapping


def apply_file_renames(folder: Path, mapping: dict[str, str]) -> None:
    if not mapping:
        return
    token = uuid.uuid4().hex[:12]
    temporary: list[tuple[Path, Path]] = []
    try:
        for old_name, new_name in mapping.items():
            old_path = folder / old_name
            temp_path = folder / f'.__prefix_tmp_{token}_{old_name}'
            old_path.rename(temp_path)
            temporary.append((temp_path, folder / new_name))
        for temp_path, final_path in temporary:
            temp_path.rename(final_path)
    except Exception:
        for temp_path, final_path in reversed(temporary):
            if temp_path.exists():
                original_name = next((old for old, new in mapping.items() if folder / new == final_path), None)
                if original_name:
                    temp_path.rename(folder / original_name)
        raise


def update_records(records: list[dict], folder: Path, mapping: dict[str, str]) -> int:
    changed = 0
    for record in records:
        old_file_name = portable_name(record.get('file_name'))
        current_name = portable_name(record.get('file_path'))
        new_file_name = mapping.get(old_file_name)
        if not new_file_name:
            # 兼容记录里只有 file_path、file_name 已经被外部改过的情况。
            new_file_name = mapping.get(current_name)
        if not new_file_name:
            name = old_file_name or current_name
            if not name or not (folder / name).is_file() or record.get('file_path') == name:
                continue
            new_file_name = name

        record['file_name'] = new_file_name
        record['file_path'] = new_file_name
        for key in ('final_file_name', 'original_file_name'):
            if key in record and record.get(key):
                record[key] = new_file_name
        changed += 1
    return changed


def write_records(record_file: Path, records: list[dict]) -> None:
    temp_file = record_file.with_name(f'.{record_file.name}.{uuid.uuid4().hex}.tmp')
    content = ''.join(json.dumps(record, ensure_ascii=False) + '\n' for record in records)
    temp_file.write_text(content, encoding='utf-8')
    temp_file.replace(record_file)


def import_database(folder: Path, record_file: Path, db_file: Path, site: str) -> int:
    report = import_records(record_file, folder, db_file, site, local_only=True)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 2 if report['error_count'] else 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='给图片增加网站前缀并建立图片 SQLite 数据库。')
    parser.add_argument('--folder', type=Path, required=True, help='包含图片和 image_record.jsonl 的目标文件夹')
    parser.add_argument('--site', required=True, help='网站缩写，例如 kyohaku、idp、loc')
    parser.add_argument('--keyword', default='', help='可选搜索词，例如 temple；会放在站点前缀之后')
    parser.add_argument(
        '--remove-sequence',
        action='store_true',
        help='移除站点前缀之后的三位以上数字序号，例如 kyohaku_buddhist_013_Gatten.jpg。',
    )
    parser.add_argument('--record-file', type=Path, help='可选 JSONL 路径，默认目标文件夹/image_record.jsonl')
    parser.add_argument('--db-file', type=Path, help='可选数据库路径，默认目标文件夹/image_catalog.sqlite3')
    parser.add_argument('--dry-run', action='store_true', help='只显示将要重命名的文件，不修改文件和数据库')
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        folder = args.folder.expanduser().resolve()
        if not folder.is_dir():
            raise ValueError(f'目标文件夹不存在: {folder}')
        prefix = normalize_prefix(args.site)
        keyword = normalize_prefix(args.keyword) if args.keyword.strip() else ''
        record_file = (args.record_file or folder / DEFAULT_RECORD_NAME).expanduser().resolve()
        db_file = (args.db_file or folder / DEFAULT_DB_NAME).expanduser().resolve()
        if not record_file.is_file():
            raise ValueError(f'找不到记录文件: {record_file}')

        files = image_files(folder)
        mapping = build_rename_map(files, prefix, keyword, args.remove_sequence)
        records = read_records(record_file)
        referenced_changes = sum(
            1
            for record in records
            if portable_name(record.get('file_name')) in mapping
            or portable_name(record.get('file_path')) in mapping
        )

        print(f'目标文件夹: {folder}')
        print(f'网站前缀: {prefix}_')
        print(f'搜索词: {keyword or "（未设置）"}')
        print(f'移除站点后序号: {"是" if args.remove_sequence else "否"}')
        print(f'图片总数: {len(files)}，待重命名: {len(mapping)}')
        print(f'记录总数: {len(records)}，将同步更新: {referenced_changes}')
        for old_name, new_name in list(mapping.items())[:10]:
            print(f'  {old_name} -> {new_name}')
        if len(mapping) > 10:
            print(f'  ... 还有 {len(mapping) - 10} 个文件')

        if args.dry_run:
            return 0

        apply_file_renames(folder, mapping)
        changed_records = update_records(records, folder, mapping)
        write_records(record_file, records)
        print(f'✅ 已重命名 {len(mapping)} 个图片文件，同步更新 {changed_records} 条记录。')
        print(f'数据库路径: {db_file}')
        return import_database(folder, record_file, db_file, prefix)
    except (OSError, ValueError) as exc:
        print(f'❌ 批处理失败: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
