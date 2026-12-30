import json
import time
from pathlib import Path

from idp_crawler.cf import cookie_header_for_url, load_valid_state, normalize_cookies


def test_cf_state_normalization_and_domain_scoped_cookie(tmp_path: Path):
    cookies = normalize_cookies([{"name": "cf_clearance", "value": "x", "domain": ".idp.bl.uk", "sameSite": "invalid"}])
    assert cookies[0]["sameSite"] == "Lax"
    state = {"cookies": cookies, "_meta": {"cf_clearance_expires": time.time() + 1000}}
    path = tmp_path / "cf_storage.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    assert load_valid_state(path, refresh_margin=10)
    assert cookie_header_for_url(state, "https://data.idp.bl.uk/image.jpg") == "cf_clearance=x"
    assert cookie_header_for_url(state, "https://example.com/image.jpg") == ""


def test_expired_cf_state_is_rejected(tmp_path: Path):
    path = tmp_path / "cf_storage.json"
    path.write_text(json.dumps({"cookies": [{"name": "cf_clearance", "value": "x", "domain": "idp.bl.uk", "expires": time.time() - 1}]}), encoding="utf-8")
    assert load_valid_state(path) is None
