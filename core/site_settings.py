"""Built-in Agent sites. Direct downloaders use the same cache convention."""
import json

from core.paths import CONFIG, PROJECT, cache_path

# Keep old paths only as fallbacks for installs without IMAGE_DATA_ROOT.
BUILTINS = {
    'idp': ('IDP (British Library)', '.', True),
    'loc': ('LOC (Library of Congress)', 'loc/loc_new', True),
    'kyohaku': ('Kyohaku (京都国立博物館)', 'kyohaku.go', False),
    'cadai': ('CADAI (CADAL通用特藏平台)', 'CADAI', False),
    'huntington': ('Huntington Archive (亨廷顿亚洲艺术摄影档案)', 'Huntington', False),
}


def agent_sites() -> dict[str, dict]:
    result = {}
    for site, (label, directory, needs_cf) in BUILTINS.items():
        folder = CONFIG / 'sites' / site
        settings = json.loads((folder / 'task_config.json').read_text(encoding='utf-8'))
        if settings.get('site_id') != site:
            raise ValueError(f'Incorrect site_id in {folder}')
        result[site] = dict(settings, label=label, config_dir=folder, needs_cf=needs_cf,
                            cache_dir=cache_path(site, 'agent', PROJECT / directory / 'Images/ImagesCache'))
    return result

