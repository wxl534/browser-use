import json
from pathlib import Path

from idp_crawler.identity import image_identity, unique_image_urls
from idp_crawler.iiif import parse_manifest
from idp_crawler.models import CrawlerConfig
from idp_crawler.naming import safe_filename
from idp_crawler.storage import Store


def test_config_fingerprint_ignores_target_but_tracks_strategy():
    a = CrawlerConfig(keyword=" temple ", target_count=10)
    b = CrawlerConfig(keyword="temple", target_count=20)
    assert a.fingerprint() == b.fingerprint()
    assert CrawlerConfig(keyword="temple", target_count=20, images_per_item=2).fingerprint() != a.fingerprint()


def test_idp_variants_share_identity():
    full = "https://data.idp.bl.uk/image/iiif/3/6FA39984547448FB9DB69D9ACB5EE97D/full/max/0/default.jpg"
    mid = "https://data.idp.bl.uk/mediaLib/5/x/m/mid_6FA39984547448FB9DB69D9ACB5EE97D.jpg"
    assert image_identity(full) == image_identity(mid)
    assert unique_image_urls([mid, full]) == [full]


def test_parse_v2_and_v3():
    v2 = {"sequences": [{"canvases": [{"@id": "c1", "images": [{"resource": {"@id": "https://data.idp.bl.uk/image/iiif/3/ABC/full/max/0/default.jpg"}}]}]}]}
    v3 = {"items": [{"id": "c2", "items": [{"items": [{"body": {"id": "https://data.idp.bl.uk/image/iiif/3/DEF", "service": {"id": "https://data.idp.bl.uk/image/iiif/3/DEF"}}}]}]}]}
    assert parse_manifest(v2)[0].canvas_id == "c1"
    assert parse_manifest(v3)[0].url.endswith("/full/max/0/default.jpg")


def test_safe_windows_name():
    name = safe_filename("CON: temple?", 1, "id")
    assert name.startswith("000001_CON_ temple_")
    assert not any(char in name for char in '<>:"/\\|?*')


def test_store_resume_and_validation(tmp_path: Path):
    config = CrawlerConfig(keyword="temple", target_count=2, output=str(tmp_path))
    store = Store(tmp_path)
    run_id = store.create_or_resume(config)
    assert store.create_or_resume(config.model_copy(update={"target_count": 3})) == run_id
    assert store.reserve_image(run_id, "id1", "title", "https://example/a", 1)
    assert not store.reserve_image(run_id, "id1", "title", "https://example/a", 1)
    result = store.validate(run_id)
    assert result["unique_successes"] == 0
