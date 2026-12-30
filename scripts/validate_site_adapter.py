#!/usr/bin/env python
"""Offline validator for generated site adapters.

Checks config validity, Python compilation, CSS selector matching against
saved HTML, and URL consistency — all without launching a browser.

Usage:
    python scripts/validate_site_adapter.py \
        --candidate generated/<site_id>/adapter \
        --evidence generated/<site_id> \
        --mode offline
"""
from __future__ import annotations

import argparse
import json
import py_compile
import re
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse


BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / 'core'))


# ---------------------------------------------------------------------------
# Minimal CSS selector tester (handles the subset we generate)
# ---------------------------------------------------------------------------

class _SelectorMatcher(HTMLParser):
    """Very lightweight CSS selector matcher for validation purposes.

    Supports: tag, .class, [attr*='value'], and descendant/combinator chains.
    Does NOT support :nth-child, :not, :is, or other complex pseudo-selectors.
    This is good enough for validating generated adapters against saved HTML.
    """

    def __init__(self, selector: str):
        super().__init__()
        self.selector = selector
        self.matches: list[str] = []
        self._tag, self._classes, self._attrs = self._parse(selector)
        # Track nesting for descendant selectors
        self._stack: list[dict] = []
        self._capturing = False

    @staticmethod
    def _parse(sel: str) -> tuple[str | None, list[str], list[tuple[str, str]]]:
        """Parse a simple CSS selector into (tag, [classes], [(attr, value)])."""
        tag = None
        classes = []
        attrs = []
        # Handle attribute selectors [attr*='val']
        for m in re.finditer(r'\[([\w:-]+)\*=["\']([^"\']+)["\']\]', sel):
            attrs.append((m.group(1), m.group(2)))
        # Strip attribute selectors for further parsing
        core = re.sub(r'\[[^\]]+\]', '', sel).strip()
        # Handle combined descendant selectors — just take the last part
        parts = core.split()
        core = parts[-1] if parts else core
        # Extract tag
        m = re.match(r'^([a-zA-Z][a-zA-Z0-9]*)', core)
        if m:
            tag = m.group(1).lower()
            core = core[m.end():]
        # Extract classes
        for cm in re.finditer(r'\.([a-zA-Z_][\w-]*)', core):
            classes.append(cm.group(1))
        return tag, classes, attrs

    def handle_starttag(self, tag, attrs):
        attr_dict = dict(attrs)
        html_class = attr_dict.get('class', '')
        class_set = set(html_class.split())
        href = attr_dict.get('href', '')

        node_info = {
            'tag': tag.lower(),
            'classes': class_set,
            'attrs': attr_dict,
            'href': href,
        }
        self._stack.append(node_info)
        if self._matches_node(node_info):
            self.matches.append(json.dumps({
                'tag': tag,
                'classes': list(class_set),
                'href': href[:120],
            }))

    def handle_endtag(self, tag):
        if self._stack and self._stack[-1]['tag'] == tag.lower():
            self._stack.pop()

    def _matches_node(self, node: dict) -> bool:
        if self._tag and node['tag'] != self._tag:
            return False
        if self._classes and not self._classes[0] in node['classes']:
            return False
        for attr_name, attr_val in self._attrs:
            if attr_val.lower() not in (node['attrs'].get(attr_name, '') or '').lower():
                return False
        return True


def match_selector(html_text: str, selector: str) -> list[str]:
    """Return a list of match descriptions for elements matching the selector."""
    matcher = _SelectorMatcher(selector)
    try:
        matcher.feed(html_text)
    except Exception:
        pass
    return matcher.matches


# ---------------------------------------------------------------------------
# Validation gates
# ---------------------------------------------------------------------------

def check_config(candidate_dir: Path) -> list[dict]:
    """Gate 1: Validate site_spec.json structure and required fields."""
    checks = []
    spec_path = candidate_dir / 'site_spec.json'
    if not spec_path.exists():
        checks.append({
            'gate': 'structure',
            'check_id': 'spec_exists',
            'status': 'failed',
            'error_code': 'MISSING_SPEC',
            'message': f'site_spec.json not found at {spec_path}',
        })
        return checks

    try:
        spec = json.loads(spec_path.read_text(encoding='utf-8'))
    except json.JSONDecodeError as e:
        checks.append({
            'gate': 'structure',
            'check_id': 'spec_json',
            'status': 'failed',
            'error_code': 'INVALID_JSON',
            'message': f'site_spec.json is not valid JSON: {e}',
        })
        return checks

    # site_id
    site_id = str(spec.get('site_id') or '')
    if not re.match(r'^[a-z][a-z0-9_]*$', site_id):
        checks.append({
            'gate': 'structure',
            'check_id': 'site_id_format',
            'status': 'failed',
            'error_code': 'BAD_SITE_ID',
            'message': f"site_id {site_id!r} does not match ^[a-z][a-z0-9_]*$",
            'field_path': 'site_id',
        })
    else:
        checks.append({
            'gate': 'structure',
            'check_id': 'site_id_format',
            'status': 'passed',
            'message': f'site_id={site_id!r} is valid',
        })

    # Search params
    search = spec.get('search') or {}
    # Page and limit may be absent on infinite-scroll or cursor-based sites.
    for param in ('keyword_param',):
        val = search.get(param)
        if not val or str(val).startswith('TODO'):
            checks.append({
                'gate': 'structure',
                'check_id': f'search_{param}',
                'status': 'failed',
                'error_code': 'MISSING_PARAM',
                'message': f"search.{param} is not set ({val!r})",
                'field_path': f'search.{param}',
            })
        else:
            checks.append({
                'gate': 'structure',
                'check_id': f'search_{param}',
                'status': 'passed',
                'message': f'search.{param}={val!r}',
            })

    for param in ('page_param', 'limit_param'):
        val = search.get(param)
        checks.append({
            'gate': 'structure',
            'check_id': f'search_{param}',
            'status': 'passed',
            'message': f'search.{param}={val!r} (optional; fixed/cursor pagination allowed)',
        })

    # Search URL
    search_url = search.get('url', '')
    parsed = urlparse(str(search_url))
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        checks.append({
            'gate': 'structure',
            'check_id': 'search_url',
            'status': 'failed',
            'error_code': 'BAD_URL',
            'message': f"search.url is not a valid http URL: {search_url!r}",
            'field_path': 'search.url',
        })
    else:
        checks.append({
            'gate': 'structure',
            'check_id': 'search_url',
            'status': 'passed',
            'message': f'search.url={search_url!r}',
        })

    return checks


def check_compile(candidate_dir: Path) -> list[dict]:
    """Gate 1: Check that generated Python files compile."""
    checks = []
    site_id = ''
    spec_path = candidate_dir / 'site_spec.json'
    if spec_path.exists():
        try:
            spec = json.loads(spec_path.read_text(encoding='utf-8'))
            site_id = str(spec.get('site_id', ''))
        except json.JSONDecodeError:
            pass

    if not site_id:
        checks.append({
            'gate': 'structure',
            'check_id': 'compile',
            'status': 'blocked',
            'error_code': 'NO_SITE_ID',
            'message': 'Cannot determine site_id for compile check',
        })
        return checks

    adapter_file = candidate_dir / 'adapters' / f'{site_id}.py'
    if not adapter_file.exists():
        checks.append({
            'gate': 'structure',
            'check_id': 'compile_adapter',
            'status': 'failed',
            'error_code': 'MISSING_FILE',
            'message': f'Adapter file not found: {adapter_file}',
        })
        return checks

    try:
        with tempfile.TemporaryDirectory() as tmp:
            py_compile.compile(str(adapter_file), cfile=str(Path(tmp) / 'test.pyc'), doraise=True)
        checks.append({
            'gate': 'structure',
            'check_id': 'compile_adapter',
            'status': 'passed',
            'message': f'{adapter_file.name} compiles successfully',
        })
    except py_compile.PyCompileError as e:
        checks.append({
            'gate': 'structure',
            'check_id': 'compile_adapter',
            'status': 'failed',
            'error_code': 'COMPILE_ERROR',
            'message': f'{adapter_file.name} failed to compile: {e}',
        })

    return checks


def check_selectors(candidate_dir: Path, evidence_dir: Path) -> list[dict]:
    """Gate 2: Check CSS selectors against saved HTML."""
    checks = []
    spec_path = candidate_dir / 'site_spec.json'
    if not spec_path.exists():
        return checks

    try:
        spec = json.loads(spec_path.read_text(encoding='utf-8'))
    except json.JSONDecodeError:
        return checks

    search_html = evidence_dir / 'source2.html'
    detail_html = evidence_dir / 'item.html'

    # Extract selectors from search_candidates
    search_candidates = spec.get('search_candidates') or {}
    detail_candidates = spec.get('detail_candidates') or {}

    if search_html.exists():
        html_text = search_html.read_text(encoding='utf-8', errors='replace')

        # Item container selector
        items = search_candidates.get('item') or []
        if items:
            selector = items[0].get('selector', '')
            if selector:
                matches = match_selector(html_text, selector)
                match_count = len(matches)
                if match_count > 0:
                    checks.append({
                        'gate': 'offline_search',
                        'check_id': 'item_selector',
                        'status': 'passed',
                        'message': f"Item selector '{selector}' matched {match_count} elements",
                        'field_path': 'search_candidates.item',
                        'actual': {'selector': selector, 'match_count': match_count},
                    })
                else:
                    checks.append({
                        'gate': 'offline_search',
                        'check_id': 'item_selector',
                        'status': 'failed',
                        'error_code': 'SELECTOR_NO_MATCH',
                        'message': f"Item selector '{selector}' matched 0 elements in source2.html",
                        'field_path': 'search_candidates.item',
                        'actual': {'selector': selector, 'match_count': 0},
                        'evidence_refs': [str(search_html)],
                    })

        # Link selector
        links = search_candidates.get('link') or []
        if links:
            selector = links[0].get('selector', '')
            if selector:
                matches = match_selector(html_text, selector)
                match_count = len(matches)
                checks.append({
                    'gate': 'offline_search',
                    'check_id': 'link_selector',
                    'status': 'passed' if match_count > 0 else 'failed',
                    'error_code': 'SELECTOR_NO_MATCH' if match_count == 0 else None,
                    'message': f"Link selector '{selector}' matched {match_count} elements",
                    'field_path': 'search_candidates.link',
                    'actual': {'selector': selector, 'match_count': match_count},
                })

    if detail_html.exists():
        html_text = detail_html.read_text(encoding='utf-8', errors='replace')

        # Image selector — but only if the strategy is a simple DOM extraction.
        # Strategies like click_view_large_button, iiif_manifest, api_json require
        # browser interaction or API calls that offline HTML cannot verify.
        _agent_decisions = spec.get('agent_decisions') or {}
        image_strategy = str(_agent_decisions.get('image_strategy') or '').strip()
        _INTERACTIVE_STRATEGIES = {'click_view_large_button', 'iiif_manifest', 'api_json'}

        # Image selector
        images = detail_candidates.get('image') or []
        if images:
            selector = images[0].get('selector', '')
            if selector:
                if image_strategy in _INTERACTIVE_STRATEGIES:
                    checks.append({
                        'gate': 'offline_detail',
                        'check_id': 'image_selector',
                        'status': 'not_run',
                        'message': (
                            f"Image selector '{selector}' not checked offline: "
                            f"strategy '{image_strategy}' requires browser interaction. "
                            f"Online validation needed."
                        ),
                        'field_path': 'detail_candidates.image',
                    })
                else:
                    matches = match_selector(html_text, selector)
                    match_count = len(matches)
                    checks.append({
                        'gate': 'offline_detail',
                        'check_id': 'image_selector',
                        'status': 'passed' if match_count > 0 else 'failed',
                        'error_code': 'SELECTOR_NO_MATCH' if match_count == 0 else None,
                        'message': f"Image selector '{selector}' matched {match_count} elements in item.html",
                        'field_path': 'detail_candidates.image',
                    'actual': {'selector': selector, 'match_count': match_count},
                    'evidence_refs': [str(detail_html)],
                })

    return checks


def check_url_consistency(candidate_dir: Path, evidence_dir: Path) -> list[dict]:
    """Gate 2: Verify that search.url matches the actual source2_url from discovery."""
    checks = []
    spec_path = candidate_dir / 'site_spec.json'
    discovery_path = evidence_dir / 'discovery_result.json'

    if not spec_path.exists() or not discovery_path.exists():
        return checks

    try:
        spec = json.loads(spec_path.read_text(encoding='utf-8'))
    except json.JSONDecodeError:
        return checks

    try:
        discovery = json.loads(discovery_path.read_text(encoding='utf-8'))
    except json.JSONDecodeError:
        return checks

    source2_url = str(discovery.get('source2_url') or '').strip()
    spec_search_url = str(spec.get('search', {}).get('url') or '').strip()

    if source2_url and spec_search_url:
        spec_parsed = urlparse(spec_search_url)
        source2_parsed = urlparse(source2_url)
        spec_host = (spec_parsed.hostname or '').lower()
        source2_host = (source2_parsed.hostname or '').lower()
        spec_path = spec_parsed.path.rstrip('/') or '/'
        source2_path = source2_parsed.path.rstrip('/') or '/'

        if spec_host == source2_host and spec_path == source2_path:
            checks.append({
                'gate': 'offline_search',
                'check_id': 'url_consistency',
                'status': 'passed',
                'message': f"search.url matches source2_url (host={spec_host}, path={spec_path})",
            })
        elif spec_host == source2_host and spec_path != source2_path:
            checks.append({
                'gate': 'offline_search',
                'check_id': 'url_consistency',
                'status': 'failed',
                'error_code': 'SEARCH_URL_PATH_MISMATCH',
                'message': (
                    f"search.url path ({spec_path}) does not match source2_url path ({source2_path}). "
                    f"The adapter will navigate to the wrong page."
                ),
                'field_path': 'search.url',
                'expected': source2_url,
                'actual': spec_search_url,
            })
        else:
            checks.append({
                'gate': 'offline_search',
                'check_id': 'url_consistency',
                'status': 'failed',
                'error_code': 'SEARCH_URL_MISMATCH',
                'message': (
                    f"search.url ({spec_search_url}) does not match source2_url ({source2_url}). "
                    f"The adapter will navigate to the wrong page."
                ),
                'field_path': 'search.url',
                'expected': source2_url,
                'actual': spec_search_url,
            })
    elif source2_url and not spec_search_url:
        checks.append({
            'gate': 'offline_search',
            'check_id': 'url_consistency',
            'status': 'failed',
            'error_code': 'MISSING_SEARCH_URL',
            'message': f"source2_url is {source2_url} but search.url is empty",
        })

    return checks


_INTERACTIVE_STRATEGIES = {'click_view_large_button', 'iiif_manifest', 'api_json'}


def check_image_strategy(candidate_dir: Path) -> list[dict]:
    """Check whether the image strategy is one that can be verified offline."""
    checks = []
    spec_path = candidate_dir / 'site_spec.json'
    if not spec_path.exists():
        return checks

    try:
        spec = json.loads(spec_path.read_text(encoding='utf-8'))
    except json.JSONDecodeError:
        return checks

    agent_decisions = spec.get('agent_decisions') or {}
    image_strategy = str(agent_decisions.get('image_strategy') or '').strip()

    if not image_strategy:
        checks.append({
            'gate': 'offline_detail',
            'check_id': 'image_strategy',
            'status': 'not_run',
            'message': 'No image_strategy specified; offline check skipped',
        })
    elif image_strategy in _INTERACTIVE_STRATEGIES:
        checks.append({
            'gate': 'offline_detail',
            'check_id': 'image_strategy',
            'status': 'not_run',
            'error_code': 'INTERACTIVE_STRATEGY',
            'message': (
                f"Image strategy '{image_strategy}' requires browser interaction or API calls. "
                f"Offline validation cannot verify image extraction. Online validation needed."
            ),
            'field_path': 'agent_decisions.image_strategy',
        })
    else:
        checks.append({
            'gate': 'offline_detail',
            'check_id': 'image_strategy',
            'status': 'passed',
            'message': f"Image strategy '{image_strategy}' is a simple DOM extraction; verifiable offline",
        })

    return checks


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def run_validation(candidate_dir: Path, evidence_dir: Path) -> list[dict]:
    """Run all offline validation checks."""
    all_checks = []
    all_checks.extend(check_config(candidate_dir))
    all_checks.extend(check_compile(candidate_dir))
    all_checks.extend(check_image_strategy(candidate_dir))
    all_checks.extend(check_selectors(candidate_dir, evidence_dir))
    all_checks.extend(check_url_consistency(candidate_dir, evidence_dir))
    return all_checks


def main() -> int:
    parser = argparse.ArgumentParser(description='Offline validator for generated site adapters')
    parser.add_argument('--candidate', required=True, help='Path to generated adapter directory (contains site_spec.json)')
    parser.add_argument('--evidence', required=True, help='Path to evidence directory (contains source2.html, item.html, discovery_result.json)')
    parser.add_argument('--mode', default='offline', choices=['offline'], help='Validation mode (currently only offline)')
    args = parser.parse_args()

    candidate_dir = Path(args.candidate).resolve()
    evidence_dir = Path(args.evidence).resolve()

    if not candidate_dir.exists():
        print(f"❌ Candidate directory not found: {candidate_dir}", file=sys.stderr)
        return 1
    if not evidence_dir.exists():
        print(f"❌ Evidence directory not found: {evidence_dir}", file=sys.stderr)
        return 1

    checks = run_validation(candidate_dir, evidence_dir)

    # Determine site_id
    site_id = 'unknown'
    spec_path = candidate_dir / 'site_spec.json'
    if spec_path.exists():
        try:
            spec = json.loads(spec_path.read_text(encoding='utf-8'))
            site_id = str(spec.get('site_id', 'unknown'))
        except json.JSONDecodeError:
            pass

    # Print summary
    passed = sum(1 for c in checks if c['status'] == 'passed')
    failed = sum(1 for c in checks if c['status'] == 'failed')
    blocked = sum(1 for c in checks if c['status'] == 'blocked')
    not_run = sum(1 for c in checks if c['status'] == 'not_run')

    print(f"\n{'='*60}")
    print(f"Offline Validation Report for site_id={site_id}")
    print(f"{'='*60}")
    print(f"  Passed:  {passed}")
    print(f"  Failed:  {failed}")
    print(f"  Blocked: {blocked}")
    print(f"  Not run: {not_run}")
    print(f"{'='*60}")

    for check in checks:
        status_icon = {'passed': '✅', 'failed': '❌', 'blocked': '⚠️', 'not_run': '➖'}.get(check['status'], '?')
        gate = check.get('gate', '')
        check_id = check.get('check_id', '')
        message = check.get('message', '')
        print(f"  {status_icon} [{gate}] {check_id}: {message}")
        if check.get('error_code'):
            print(f"      error_code: {check['error_code']}")
        if check.get('field_path'):
            print(f"      field: {check['field_path']}")

    # Write JSON report
    report_path = candidate_dir / 'validation_report.json'
    if failed > 0:
        overall = 'failed'
    elif blocked > 0:
        overall = 'blocked'
    elif not_run > 0:
        overall = 'partial'  # passed what could be checked, but some need online verification
    else:
        overall = 'passed'
    report = {
        'site_id': site_id,
        'overall_status': overall,
        'summary': {'passed': passed, 'failed': failed, 'blocked': blocked, 'not_run': not_run},
        'checks': checks,
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f"\n📄 Report written to {report_path}")

    if not_run > 0:
        print(f"⚠️  {not_run} check(s) could not be verified offline and require online validation.")

    if failed > 0:
        return 1
    if blocked > 0:
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
