"""loc_tool.py

Lightweight, configuration-friendly downloader for loc.gov (MVP).
Features:
- JSON-fallback for search (?fo=json)
- Detail page parsing for og:image and <img>
- StealthyFetcher download with requests fallback
- Basic dedupe by page_url or content_hash, writes image_record.jsonl with status='downloaded'
- Reads IDP_STORAGE_STATE to inject cookies/user-agent (Scheme C)

Usage:
  python loc_tool.py --term "china buddhist" --target 100

"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import time
from pathlib import Path
from typing import List, Optional

try:
    from scrapling.fetchers import StealthyFetcher
except Exception:
    StealthyFetcher = None

BASE_URL = "https://www.loc.gov/"
BASE_DIR = Path(__file__).resolve().parent
# save images under project Images folder to match IDP layout
IMAGES_CACHE_DIR = BASE_DIR.parent.parent / "Images" / "ImagesCache"
BROWSERUSE_DATA_DIR = BASE_DIR / "browseruse_agent_data"
IMAGE_RECORD_FILE = BROWSERUSE_DATA_DIR / "image_record.jsonl"
# minimum bytes to consider a real image (skip icons/logos/thumbnails)
MIN_IMAGE_SIZE = 10 * 1024  # 10 KB

# load storage_state if present
STORAGE_STATE = os.environ.get('IDP_STORAGE_STATE', '').strip()
STORED_COOKIES = None
STORED_USER_AGENT = None
if STORAGE_STATE:
    try:
        p = Path(STORAGE_STATE)
        if p.exists():
            d = json.loads(p.read_text(encoding='utf-8'))
            STORED_COOKIES = d.get('cookies') or None
            STORED_USER_AGENT = (d.get('_meta') or {}).get('user_agent')
    except Exception:
        STORED_COOKIES = None
        STORED_USER_AGENT = None


def ensure_dirs():
    IMAGES_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    BROWSERUSE_DATA_DIR.mkdir(parents=True, exist_ok=True)


def append_jsonl(record: dict):
    with IMAGE_RECORD_FILE.open('a', encoding='utf-8') as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def compute_hash(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def save_image_bytes(seq: int, prefix: str, title_for_name: str, img_bytes: bytes, ext: str = 'jpg'):
    h = compute_hash(img_bytes)
    safe_title = ''.join(c for c in title_for_name if c.isalnum() or c in (' ', '-', '_')).strip().replace(' ', '_')[:60]
    base = f"{prefix}_{seq:03d}_{safe_title}_{h[:8]}"
    fname = f"{base}.{ext}"
    path = IMAGES_CACHE_DIR / fname
    # ensure parent exists
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('wb') as f:
        f.write(img_bytes)
    # return file name, content hash, full path
    return fname, h, path


def is_already_saved(page_url: Optional[str] = None, content_hash: Optional[str] = None) -> bool:
    if not IMAGE_RECORD_FILE.exists():
        return False
    try:
        for line in IMAGE_RECORD_FILE.read_text(encoding='utf-8').splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if page_url and rec.get('page_url') == page_url:
                return True
            if content_hash and rec.get('content_hash') == content_hash:
                return True
    except Exception:
        return False
    return False


def extract_candidates_from_response(resp) -> List[str]:
    cands: List[str] = []
    try:
        og = resp.css("meta[property='og:image']::attr(content)")
        if og:
            cands.extend([str(x) for x in og])
    except Exception:
        pass
    try:
        imgs = resp.css('img')
        for img in imgs:
            src = img.attrib.get('src') or img.attrib.get('data-src')
            if src:
                cands.append(resp.urljoin(src))
    except Exception:
        pass
    # links
    try:
        links = resp.css('a::attr(href)')
        for l in links:
            ls = str(l)
            if 'manifest' in ls or 'iiif' in ls or '/image-services/' in ls:
                cands.append(resp.urljoin(ls))
    except Exception:
        pass
    # dedupe preserve order
    seen = set()
    out = []
    for x in cands:
        if not x:
            continue
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def download_image_via_stealth(url: str, timeout_ms: int = 60000) -> Optional[bytes]:
    # prefer StealthyFetcher if available
    if StealthyFetcher:
        try:
            r = StealthyFetcher.fetch(url, headless=True, load_dom=False, disable_resources=True, network_idle=False, timeout=timeout_ms, wait=500, real_chrome=True, user_data_dir=str(BASE_DIR / 'playwright_user_data_loc'), cookies=STORED_COOKIES, useragent=STORED_USER_AGENT)
            body = None
            if hasattr(r, 'body'):
                body = r.body
            elif hasattr(r, 'content'):
                body = r.content
            if isinstance(body, (bytes, bytearray)) and len(body) > 100:
                return bytes(body)
        except Exception:
            pass
    # fallback to requests
    try:
        import requests
        rr = requests.get(url, timeout=20)
        if rr.status_code in (200, 206) and len(rr.content) > 100:
            return rr.content
    except Exception:
        pass
    return None


def _find_image_urls_in_obj(obj) -> List[str]:
    out = []
    if isinstance(obj, str):
        s = obj.strip()
        if s.startswith('http') and (s.lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.webp')) or 'tile.loc.gov' in s or '/image-services/' in s or 'iiif' in s or 'manifest' in s):
            out.append(s)
        return out
    if isinstance(obj, dict):
        for v in obj.values():
            out.extend(_find_image_urls_in_obj(v))
        return out
    if isinstance(obj, list):
        for v in obj:
            out.extend(_find_image_urls_in_obj(v))
        return out
    return out


def _normalize_url(u: str) -> str:
    if not u:
        return u
    u = u.strip()
    # scheme-relative (//example.com/path)
    if u.startswith("//"):
        return "https:" + u
    # root-relative (/item/xxx)
    if u.startswith("/"):
        return BASE_URL.rstrip('/') + u
    return u


def search_and_collect(term: str, max_pages: int = 3) -> List[dict]:
    results = []
    # try JSON fallback
    search_url = f"{BASE_URL}search/?q={term.replace(' ', '+')}&fo=json"
    if StealthyFetcher:
        try:
            r = StealthyFetcher.fetch(search_url, headless=True, load_dom=False, timeout=60000, wait=500, real_chrome=True, user_data_dir=str(BASE_DIR / 'playwright_user_data_loc'), cookies=STORED_COOKIES, useragent=STORED_USER_AGENT)
            if getattr(r, 'status', 0) == 200:
                try:
                    j = json.loads(r.body.decode('utf-8')) if hasattr(r, 'body') else json.loads(r.content.decode('utf-8'))
                    items = j.get('results') or j.get('items') or []
                    for it in items:
                        href = it.get('url') or it.get('link') or it.get('id')
                        title = it.get('title') or ''
                        # find inline image candidates in the JSON item
                        image_cands = []
                        try:
                            image_cands = list(dict.fromkeys(_find_image_urls_in_obj(it)))
                        except Exception:
                            image_cands = []
                        if href:
                            href = _normalize_url(href)
                            results.append({'page_url': href, 'title': title, 'image_candidates': image_cands})
                    if results:
                        return results
                except Exception:
                    pass
        except Exception:
            pass
    # fallback to HTML search
    search_url_html = f"{BASE_URL}search/?q={term.replace(' ', '+')}"
    if StealthyFetcher:
        try:
            r = StealthyFetcher.fetch(search_url_html, headless=True, network_idle=True, timeout=60000, wait=1000, real_chrome=True, user_data_dir=str(BASE_DIR / 'playwright_user_data_loc'), cookies=STORED_COOKIES, useragent=STORED_USER_AGENT)
            if getattr(r, 'status', 0) == 200:
                # collect /item/ links
                anchors = [str(x) for x in r.css('a::attr(href)')]
                for a in anchors:
                    if '/item/' in a:
                        url = r.urljoin(a)
                        url = _normalize_url(url)
                        results.append({'page_url': url, 'title': '', 'image_candidates': []})
                if results:
                    return results
        except Exception:
            pass
    return results


def run(term: str, target_total: int = 50, max_pages: int = 5, prefix: str = 'loc'):
    ensure_dirs()
    seq = 1
    # if existing records, set seq
    if IMAGE_RECORD_FILE.exists():
        try:
            seq = sum(1 for _ in IMAGE_RECORD_FILE.open(encoding='utf-8')) + 1
        except Exception:
            seq = 1
    downloaded = 0
    page = 1
    while downloaded < target_total and page <= max_pages:
        print(f"[+] Searching page {page} for '{term}'")
        items = search_and_collect(term, max_pages=1)
        if not items:
            print("[-] No items found, stopping")
            break
        for it in items:
            if downloaded >= target_total:
                break
            page_url = it.get('page_url')
            if not page_url:
                continue
            page_url = _normalize_url(page_url)
            if is_already_saved(page_url=page_url):
                print(f"[=] Already have {page_url}, skipping")
                continue
            # If JSON search provided inline image candidates, try them first
            inline_cands = it.get('image_candidates') or []
            tried_inline = False
            success = False
            if inline_cands:
                print(f"[>] Found {len(inline_cands)} inline candidates for {page_url}, trying them first")
                tried_inline = True
                for c in inline_cands:
                    print(f"    trying inline candidate {c}")
                    # skip obvious logos/branding by URL
                    lowc = str(c).lower()
                    if 'logo' in lowc or '/logo' in lowc or 'static/images/logo' in lowc:
                        print("    skipping likely logo/branding image")
                        continue
                    b = download_image_via_stealth(c)
                    if not b:
                        print("    download failed")
                        continue
                    # skip very small images (icons/thumbnails)
                    if len(b) < MIN_IMAGE_SIZE:
                        print(f"    skipping small image ({len(b)} bytes)")
                        continue
                    ch = compute_hash(b)
                    if is_already_saved(content_hash=ch):
                        print("    duplicate content, skipping")
                        success = True
                        break
                    ext = 'jpg'
                    if str(c).lower().endswith('.png'):
                        ext = 'png'
                    fname, content_hash = save_image_bytes(seq, prefix, term, b, ext=ext)
                    record = {
                        'sequence': seq,
                        'file_name': str(fname),
                        'title': term,
                        'collection_title': '',
                        'page_url': page_url,
                        'image_url': c,
                        'content_hash': content_hash,
                        'status': 'downloaded',
                        'captured_at': time.time(),
                    }
                    append_jsonl(record)
                    print(f"[+] Saved {fname}")
                    seq += 1
                    downloaded += 1
                    success = True
                    break
                if success:
                    # move to next item
                    continue
            # fallback: fetch detail page and extract images
            print(f"[>] Fetching detail {page_url}")
            detail_resp = None
            try:
                if StealthyFetcher:
                    detail_resp = StealthyFetcher.fetch(page_url, headless=True, network_idle=True, timeout=60000, wait=1000, real_chrome=True, user_data_dir=str(BASE_DIR / 'playwright_user_data_loc'), cookies=STORED_COOKIES, useragent=STORED_USER_AGENT)
            except Exception:
                detail_resp = None
            if not detail_resp:
                print("[!] Detail fetch failed, skipping")
                continue
            cands = extract_candidates_from_response(detail_resp)
            if not cands:
                print("[.] No image candidates on detail page")
                continue
            # try each candidate
            for c in cands:
                print(f"    trying candidate {c}")
                lowc = str(c).lower()
                if 'logo' in lowc or '/logo' in lowc or 'static/images/logo' in lowc:
                    print("    skipping likely logo/branding image")
                    continue
                b = download_image_via_stealth(c)
                if not b:
                    print("    download failed")
                    continue
                if len(b) < MIN_IMAGE_SIZE:
                    print(f"    skipping small image ({len(b)} bytes)")
                    continue
                ch = compute_hash(b)
                if is_already_saved(content_hash=ch):
                    print("    duplicate content, skipping")
                    success = True
                    break
                ext = 'jpg'
                if str(c).lower().endswith('.png'):
                    ext = 'png'
                fname, content_hash = save_image_bytes(seq, prefix, term, b, ext=ext)
                record = {
                    'sequence': seq,
                    'file_name': str(fname),
                    'title': term,
                    'collection_title': '',
                    'page_url': page_url,
                    'image_url': c,
                    'content_hash': content_hash,
                    'status': 'downloaded',
                    'captured_at': time.time(),
                }
                append_jsonl(record)
                print(f"[+] Saved {fname}")
                seq += 1
                downloaded += 1
                success = True
                break
            if not success:
                print(f"[-] All candidates failed for {page_url}")
        page += 1
    print(f"Done. downloaded={downloaded}")


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--term', default='china buddhist')
    p.add_argument('--target', type=int, default=50)
    p.add_argument('--max-pages', type=int, default=5)
    args = p.parse_args()
    run(args.term, target_total=args.target, max_pages=args.max_pages)
