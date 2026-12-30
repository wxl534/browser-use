#!/usr/bin/env python3
"""
LOC (Library of Congress) 图片批量爬虫 — 基于 Scrapling 独立运行.

工作流程:
  1. 用 Scrapling StealthySession 通过 Cloudflare Turnstile
  2. 在 /photos/ 搜索指定关键词 (默认 "china buddhist")
  3. 遍历所有搜索结果页,提取每个 item 的详情页链接
  4. 访问每个 item 详情页,从 analytics.item JS 对象或 <select> 中提取图片 URL
  5. 选择最大的 .jpg 图片通过 HTTP 直接下载
  6. 将图片保存到本地,同时记录结构化 JSON 元数据

运行方式 (必须用安装了 scrapling[fetchers] 的 Python 解释器):
    D:\\desktop\\1\\Scrapling\\.venv\\Scripts\\python.exe loc/loc_image_scraper.py

可选参数:
    --query "china buddhist"     搜索关键词
    --limit 50                   每页条数 (1-100)
    --max-pages 10               最多处理多少页搜索结果 (0=全部)
    --max-items 50               最多处理多少个 item (0=全部)
    --root ./LOC_downloads       下载根目录
    --headless                   无头浏览器模式
    --timeout 60000              单步超时毫秒

输出结构:
    <root>/
        summary.json                  # 汇总信息
        image_record.jsonl            # 每条记录一行 JSON
        <safe_title>/
            <safe_title>.jpg          # 下载的最大 JPG 图片
            metadata.json             # 该 item 的完整元数据
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import quote, urljoin, urlparse

# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------

@dataclass
class ImageInfo:
    """单张图片信息."""
    url: str
    width: int = 0
    height: int = 0
    file_size_hint: str = ''  # e.g. "120.9 KB"

@dataclass
class ItemRecord:
    """单个 LOC item 的完整记录."""
    item_id: str
    title: str
    source_url: str
    date: str = ''
    creator: str = ''
    contributor: str = ''
    source_collection: str = ''
    genre: str = ''
    medium: str = ''
    format_type: str = ''
    description: str = ''
    call_number: str = ''
    control_number: str = ''
    digital_id: str = ''
    rights: str = ''
    notes: str = ''
    best_jpg: ImageInfo = field(default_factory=lambda: ImageInfo(url=''))
    all_jpgs: list[ImageInfo] = field(default_factory=list)
    downloaded_path: str = ''
    download_success: bool = False
    error: str = ''
    fetched_at: str = field(default_factory=lambda: time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.gif', '.tif', '.tiff', '.webp'}

LOC_PHOTOS_SEARCH = 'https://www.loc.gov/photos/'
LOC_BASE = 'https://www.loc.gov'


def safe_name(s: str, max_len: int = 100) -> str:
    """将字符串清理为安全的文件名."""
    s = re.sub(r'[\\/:*?"<>|]+', '_', str(s))
    s = re.sub(r'\s+', '_', s.strip())
    return s[:max_len] or 'untitled'


def parse_image_url_size(url: str) -> tuple[int, int]:
    """从 LOC 图片 URL 的 #h=xxx&w=yyy 片段解析尺寸."""
    w, h = 0, 0
    m = re.search(r'[#&]h=(\d+)&w=(\d+)', url)
    if m:
        h, w = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r'[#&]w=(\d+)&h=(\d+)', url)
        if m:
            w, h = int(m.group(1)), int(m.group(2))
    return w, h


def get_image_pixel_count(url: str) -> int:
    """根据 URL 中的尺寸信息计算像素面积,用于排序."""
    w, h = parse_image_url_size(url)
    if w > 0 and h > 0:
        return w * h
    # fallback: URL 命名约定 — v.jpg > r.jpg > _150px
    clean = url.split('#')[0].split('?')[0]
    if clean.endswith('v.jpg'):
        return 1024 * 744  # typical large
    if clean.endswith('r.jpg'):
        return 640 * 465   # medium
    if '_150px' in clean:
        return 150 * 109   # thumbnail
    return 0


def build_search_url(keyword: str, page: int = 1, limit: int = 50) -> str:
    """构造 LOC Photos 搜索 URL."""
    normalized = re.sub(r'\s+', ' ', str(keyword).strip())
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1
    try:
        limit = min(100, max(1, int(limit)))
    except (TypeError, ValueError):
        limit = 25
    return f'https://www.loc.gov/photos/?q={quote(normalized)}&sp={page}&c={limit}'


# ---------------------------------------------------------------------------
# HTML 解析 (纯 HTTP + Scrapling CSP 解析器,无需浏览器)
# ---------------------------------------------------------------------------

def extract_search_items(response) -> tuple[list[dict], int]:
    """
    从搜索结果页提取 items 列表和总结果数.

    返回 (items, total_found).
    """
    html = response.text
    items = []
    seen_ids = set()

    # 解析 total_found: "Results: 1-25 of 130."
    total_found = 0
    m = re.search(r'id="pagination-summary"[^>]*>\s*Results:\s*\d+-\d+\s+of\s+(\d+)', html)
    if m:
        total_found = int(m.group(1))

    # 用 Scrapling 的 CSP 解析器
    # <ul class="search-results list-view"> <li class="item">
    for li in response.css('ul.search-results li.item'):
        # 详情页链接
        link = li.css_first('figure a::attr(href), .item-description-title a::attr(href)')
        if not link:
            continue
        href = link.get()
        if not href:
            continue

        url_full = urljoin(LOC_BASE, href)
        m = re.search(r'/item/([^/]+)/?', url_full)
        item_id = m.group(1) if m else url_full
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)

        title_el = li.css_first('.item-description-title::text')
        title = title_el.get('').strip() if title_el else ''

        abs_el = li.css_first('.item-description-abstract::text')
        abstract = abs_el.get('').strip() if abs_el else ''

        img_el = li.css_first('figure img.iconic::attr(src)')
        thumbnail = img_el.get('').strip() if img_el else ''

        contrib_el = li.css_first('.contributor span::text')
        contributor = contrib_el.get('').strip() if contrib_el else ''

        date_el = li.css_first('.date span::text')
        date = date_el.get('').strip() if date_el else ''

        items.append({
            'url': url_full,
            'item_id': item_id,
            'title': title,
            'abstract': abstract,
            'thumbnail': thumbnail,
            'contributor': contributor,
            'date': date,
        })

    return items, total_found


def extract_item_images_and_metadata(response, item_id: str) -> ItemRecord:
    """
    从 item 详情页提取图片 URL 和元数据.

    策略:
    1. 从 analytics.item JS 对象提取 (最完整)
    2. 从 <select id="select-resource0"> 提取下载选项
    3. 从 <link rel='alternate' type='image/...'> 提取
    """
    record = ItemRecord(
        item_id=item_id,
        source_url=response.url if hasattr(response, 'url') else '',
    )

    html = response.text

    # ===== 策略1: 从 analytics.item JS 对象提取 =====
    analytics_json = _extract_analytics_item(html)
    if analytics_json:
        return _build_record_from_analytics(record, analytics_json)

    # ===== 策略2: 从 <select> 下载菜单提取 =====
    imgs = _extract_from_select(html)

    # ===== 策略3: 从 <link rel='alternate'> 提取 =====
    if not imgs:
        imgs = _extract_from_link_tags(html)

    # 标题
    title_m = re.search(r'<cite>([^<]+)</cite>', html)
    if title_m:
        record.title = title_m.group(1).strip()

    # 分类图片
    jpgs = []
    for img in imgs:
        clean_url = str(img.get('url', ''))
        if clean_url.lower().endswith(('.jpg', '.jpeg')):
            w = img.get('width', 0)
            h = img.get('height', 0)
            size_hint = img.get('size_hint', '')
            jpgs.append(ImageInfo(url=clean_url, width=w, height=h, file_size_hint=size_hint))

    if not jpgs:
        # 如果没有 jpg, 记录所有图片
        for img in imgs:
            clean_url = str(img.get('url', ''))
            jpgs.append(ImageInfo(url=clean_url, width=img.get('width', 0), height=img.get('height', 0)))

    record.all_jpgs = jpgs
    # 按像素面积降序,选最大的
    jpgs_sorted = sorted(jpgs, key=lambda i: i.width * i.height if i.width and i.height else get_image_pixel_count(i.url), reverse=True)
    record.best_jpg = jpgs_sorted[0] if jpgs_sorted else ImageInfo(url='')

    return record


def _extract_analytics_item(html: str) -> dict | None:
    """从 HTML 中提取 analytics.item JSON 对象."""
    m = re.search(r'analytics\.item\s*=\s*(\{.+?\});\s*\n\s*analytics\.options', html, re.DOTALL)
    if not m:
        # try broader match
        m = re.search(r'analytics\.item\s*=\s*(\{.+?\});', html, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


def _build_record_from_analytics(record: ItemRecord, data: dict) -> ItemRecord:
    """从 analytics.item JSON 构建 ItemRecord."""
    item = data.get('item') or {}

    record.title = item.get('title') or data.get('title', '')
    record.date = item.get('date') or item.get('created_published', '') or data.get('created_published_date', '')
    record.control_number = data.get('library_of_congress_control_number', '')
    record.source_collection = item.get('source_collection') or data.get('source_collection', '')
    record.call_number = item.get('call_number', '')
    record.digital_id = ' '.join(item.get('digital_id') or data.get('digital_id', []))
    record.rights = item.get('rights_advisory') or data.get('rights_advisory', '')

    # 创作者
    creators = item.get('creators') or []
    if creators:
        record.creator = ', '.join(c.get('title', '') for c in creators if c.get('title'))

    # 贡献者
    contrib = data.get('contributor_names') or item.get('contributors', [])
    if contrib:
        record.contributor = ', '.join(str(c) for c in contrib)

    # 类型
    genre = data.get('genre') or []
    if genre:
        record.genre = ', '.join(str(g) for g in genre)

    # 媒介
    medium = data.get('medium') or item.get('medium', [])
    if medium:
        record.medium = ', '.join(str(m) for m in medium)

    # 格式
    fmt = data.get('format_headings') or item.get('formats', [])
    if fmt:
        record.format_type = ', '.join(f.get('title', str(f)) for f in fmt)

    # 描述
    desc = data.get('description') or item.get('description', [])
    if desc:
        record.description = '; '.join(str(d) for d in desc)

    # 注释
    notes = data.get('notes') or item.get('notes', [])
    if notes:
        record.notes = '; '.join(str(n) for n in notes)

    # 提取所有 JPG 图片 URL
    img_urls = data.get('image_url') or []
    jpgs = []
    for u in img_urls:
        u_str = str(u)
        clean = u_str.split('#')[0]
        if clean.lower().endswith(('.jpg', '.jpeg')):
            w, h = parse_image_url_size(u_str)
            jpgs.append(ImageInfo(url='https://' + clean.lstrip('htps://') if not clean.startswith('http') else u_str, width=w, height=h))

    # 也检查 reproduction 链接
    alt_links = re.findall(r"<link\s+rel=['\"]alternate['\"]\s+type=['\"]image/jpeg['\"]\s+href=['\"]([^'\"]+)['\"]", html)
    for u in alt_links:
        if u.lower().endswith(('.jpg', '.jpeg')):
            w, h = parse_image_url_size(u)
            full_url = urljoin(LOC_BASE, u)
            if not any(j.url.split('#')[0] == full_url.split('#')[0] for j in jpgs):
                jpgs.append(ImageInfo(url=full_url, width=w, height=h))

    record.all_jpgs = jpgs
    # 按像素面积降序
    jpgs_sorted = sorted(jpgs, key=lambda i: i.width * i.height if i.width and i.height else get_image_pixel_count(i.url), reverse=True)
    record.best_jpg = jpgs_sorted[0] if jpgs_sorted else ImageInfo(url='')

    return record


def _extract_from_select(html: str) -> list[dict]:
    """从 <select id="select-resource0"> 提取图片下载选项."""
    imgs = []
    select_m = re.search(r'<select[^>]*id="select-resource0"[^>]*>(.+?)</select>', html, re.DOTALL)
    if not select_m:
        return imgs
    select_html = select_m.group(1)
    for opt_m in re.finditer(r'<option[^>]*value=["\']([^"\']+)["\'][^>]*>(.+?)</option>', select_html, re.DOTALL):
        url = opt_m.group(1)
        label = opt_m.group(2).strip()
        # 解析大小: "JPEG&nbsp;(120.9 KB)"
        size_m = re.search(r'\(([^)]+)\)', label)
        size_hint = size_m.group(1).replace('&nbsp;', ' ').strip() if size_m else ''
        ext = Path(urlparse(url).path).suffix.lower()
        if ext in ('.jpg', '.jpeg'):
            imgs.append({'url': urljoin(LOC_BASE, url), 'size_hint': size_hint})
    return imgs


def _extract_from_link_tags(html: str) -> list[dict]:
    """从 <link rel='alternate' type='image/...'> 提取."""
    imgs = []
    for m in re.finditer(r"<link\s+rel=['\"]alternate['\"]\s+type=['\"]image/[^'\"]+['\"]\s+href=['\"]([^'\"]+)['\"]", html):
        url = m.group(1)
        full_url = urljoin(LOC_BASE, url)
        imgs.append({'url': full_url})
    return imgs


# ---------------------------------------------------------------------------
# 图片下载
# ---------------------------------------------------------------------------

def download_image(url: str, dest: Path, timeout: int = 60, retries: int = 3) -> bool:
    """通过 requests 流式下载图片."""
    import requests
    clean_url = url.split('#')[0]  # 去掉 URL fragment
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Referer': 'https://www.loc.gov/',
    }
    for attempt in range(1, retries + 1):
        try:
            with requests.get(clean_url, headers=headers, stream=True, timeout=timeout) as r:
                r.raise_for_status()
                dest.parent.mkdir(parents=True, exist_ok=True)
                with open(dest, 'wb') as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if chunk:
                            f.write(chunk)
            return True
        except Exception as e:
            print(f"  [warn] download attempt {attempt} failed: {e}")
            time.sleep(1 + attempt)
    return False


# ---------------------------------------------------------------------------
# 主爬虫
# ---------------------------------------------------------------------------

class LOCScraper:
    """LOC 图片爬虫主类."""

    def __init__(
        self,
        query: str = 'china buddhist',
        limit: int = 50,
        max_pages: int = 0,
        max_items: int = 0,
        root: str = './LOC_downloads',
        headless: bool = True,
        timeout: int = 60000,
    ):
        self.query = query
        self.limit = min(100, max(1, limit))
        self.max_pages = max_pages  # 0 = all
        self.max_items = max_items  # 0 = all
        self.root = Path(root).resolve()
        self.headless = headless
        self.timeout = timeout
        self.records: list[ItemRecord] = []
        self.seen_ids: set[str] = set()
        self.total_found: int = 0

    def run(self):
        """执行完整爬取流程."""
        from scrapling.fetchers import StealthySession

        self.root.mkdir(parents=True, exist_ok=True)
        print(f"🔍 LOC 图片爬虫启动")
        print(f"   query={self.query}")
        print(f"   limit={self.limit}/page, max_pages={self.max_pages or 'all'}, max_items={self.max_items or 'all'}")
        print(f"   output={self.root}")
        print()

        start_time = time.time()

        with StealthySession(headless=self.headless) as session:
            page_num = 1
            page_empty = 0

            while True:
                if self.max_pages and page_num > self.max_pages:
                    print(f"\n📄 已达到最大页数限制 ({self.max_pages})")
                    break

                if self.max_items and len(self.records) >= self.max_items:
                    print(f"\n📦 已达到最大 item 数限制 ({self.max_items})")
                    break

                url = build_search_url(self.query, page_num, self.limit)
                print(f"\n📄 搜索页 {page_num}: {url}")

                try:
                    resp = session.fetch(url, solve_cloudflare=True, network_idle=True, timeout=self.timeout)
                except Exception as e:
                    print(f"  ❌ 请求失败: {e}")
                    break

                if resp.status not in (200, 403):
                    print(f"  ❌ HTTP {resp.status}, 停止")
                    break

                # 提取 items
                items, total = extract_search_items(resp)
                if page_num == 1:
                    self.total_found = total
                    print(f"  总结果数: {total}")

                if not items:
                    page_empty += 1
                    if page_empty >= 2:
                        print("  连续两页无结果,停止")
                        break
                    print("  本页无结果,跳过")
                    page_num += 1
                    continue

                page_empty = 0
                print(f"  本页提取 {len(items)} 个 items")

                # 处理每个 item
                for idx, item in enumerate(items, 1):
                    if self.max_items and len(self.records) >= self.max_items:
                        break

                    item_id = item['item_id']
                    if item_id in self.seen_ids:
                        continue
                    self.seen_ids.add(item_id)

                    title = item.get('title', '') or f'item_{item_id}'
                    print(f"  [{idx}/{len(items)}] 处理: {title} ({item_id})")

                    record = self._process_item(session, item)
                    self.records.append(record)

                page_num += 1
                # 礼貌延迟
                time.sleep(1)

        # 写入汇总
        elapsed = time.time() - start_time
        self._write_summary(elapsed)
        print(f"\n✅ 完成! 共处理 {len(self.records)} 个 items, 用时 {elapsed:.1f}s")
        print(f"   输出目录: {self.root}")

    def _process_item(self, session, item: dict) -> ItemRecord:
        """访问详情页,提取图片并下载."""
        item_id = item['item_id']
        item_url = item['url']
        title = item.get('title', '') or f'item_{item_id}'
        safe_title = safe_name(title)

        try:
            # 访问详情页 — 用 session.fetch (纯 HTTP, 速度快)
            detail_resp = session.fetch(item_url, timeout=self.timeout)
        except Exception as e:
            print(f"    ⚠ 详情页请求失败: {e}")
            return ItemRecord(
                item_id=item_id,
                title=title,
                source_url=item_url,
                error=f'detail_page_fetch_failed: {e}',
            )

        # 提取元数据 + 图片
        record = extract_item_images_and_metadata(detail_resp, item_id)

        if not record.best_jpg.url:
            print(f"    ⚠ 未找到 JPG 图片")
            record.error = 'no_jpg_found'
            return record

        best = record.best_jpg
        print(f"    📷 最佳 JPG: {best.url.split('#')[0]} ({best.width}x{best.height})")
        print(f"    共找到 {len(record.all_jpgs)} 张 JPG")

        # 下载
        folder = self.root / safe_name(safe_title, 80)
        dest = folder / f"{safe_title}.jpg"

        if dest.exists():
            print(f"    ⏭ 已存在,跳过下载: {dest.name}")
            record.downloaded_path = str(dest)
            record.download_success = True
        else:
            ok = download_image(best.url, dest, timeout=60)
            if ok:
                print(f"    ✓ 已下载: {dest.name}")
                record.downloaded_path = str(dest)
                record.download_success = True
            else:
                print(f"    ✗ 下载失败")
                record.error = 'download_failed'

        # 写入 item 元数据
        meta_path = folder / 'metadata.json'
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(
            json.dumps(self._record_to_dict(record), ensure_ascii=False, indent=2),
            encoding='utf-8',
        )

        return record

    def _record_to_dict(self, r: ItemRecord) -> dict:
        d = asdict(r)
        # ImageInfo dataclass 嵌套序列化
        if isinstance(d.get('best_jpg'), ImageInfo):
            d['best_jpg'] = asdict(d['best_jpg'])
        if isinstance(d.get('all_jpgs'), list) and d['all_jpgs']:
            d['all_jpgs'] = [asdict(i) if isinstance(i, ImageInfo) else i for i in d['all_jpgs']]
        return d

    def _write_summary(self, elapsed: float):
        """写入汇总文件."""
        # JSONL 记录
        jsonl_path = self.root / 'image_record.jsonl'
        with open(jsonl_path, 'w', encoding='utf-8') as f:
            for r in self.records:
                f.write(json.dumps(self._record_to_dict(r), ensure_ascii=False) + '\n')

        # summary.json
        summary = {
            'query': self.query,
            'total_found': self.total_found,
            'total_processed': len(self.records),
            'total_downloaded': sum(1 for r in self.records if r.download_success),
            'total_errors': sum(1 for r in self.records if r.error),
            'elapsed_seconds': round(elapsed, 1),
            'fetched_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'items': [
                {
                    'item_id': r.item_id,
                    'title': r.title,
                    'source_url': r.source_url,
                    'best_jpg_url': r.best_jpg.url.split('#')[0] if r.best_jpg.url else '',
                    'downloaded': r.download_success,
                    'error': r.error,
                }
                for r in self.records
            ],
        }
        summary_path = self.root / 'summary.json'
        summary_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )


# ---------------------------------------------------------------------------
# CLI 入口
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description='LOC (Library of Congress) 图片批量爬虫 — 基于 Scrapling',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument('--query', default='china buddhist', help='搜索关键词 (默认: china buddhist)')
    parser.add_argument('--limit', type=int, default=50, help='每页条数 1-100 (默认: 50)')
    parser.add_argument('--max-pages', type=int, default=0, help='最多处理页数, 0=全部 (默认: 0)')
    parser.add_argument('--max-items', type=int, default=0, help='最多处理 item 数, 0=全部 (默认: 0)')
    parser.add_argument('--root', default='./LOC_downloads', help='下载根目录 (默认: ./LOC_downloads)')
    parser.add_argument('--headless', action='store_true', help='无头浏览器模式')
    parser.add_argument('--timeout', type=int, default=60000, help='单步超时毫秒 (默认: 60000)')
    args = parser.parse_args()

    # 检查 scrapling 是否可用
    try:
        from scrapling.fetchers import StealthySession  # noqa: F401
    except ImportError as e:
        print(f"❌ 无法导入 scrapling. 请用安装了 scrapling[fetchers] 的 Python 运行:")
        print(f"   {e}")
        print(f"   示例: D:\\desktop\\1\\Scrapling\\.venv\\Scripts\\python.exe loc_image_scraper.py")
        sys.exit(1)

    scraper = LOCScraper(
        query=args.query,
        limit=args.limit,
        max_pages=args.max_pages,
        max_items=args.max_items,
        root=args.root,
        headless=args.headless,
        timeout=args.timeout,
    )
    scraper.run()


if __name__ == '__main__':
    main()
