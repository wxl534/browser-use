"""Configured homepages must resolve without search parameters or IDP fallback."""

import pytest

from adapters.registry import resolve_configured_adapter


@pytest.mark.parametrize('url', [
    'https://www.loc.gov/photos/',
    'https://www.loc.gov/photos/?q=monastery&sp=18',
])
def test_loc_homepage_and_resume_search(url):
    adapter = resolve_configured_adapter('loc', url)
    assert adapter.site_id == 'loc'
    assert adapter.navigate_tool_name() == 'navigate_loc_search_page'


@pytest.mark.parametrize('site_id,url', [
    ('loc', 'https://idp.bl.uk/collection/'),
    ('loc', 'https://loc.gov.example.org/photos/'),
    ('missing', 'https://www.loc.gov/photos/'),
])
def test_invalid_configuration_never_falls_back_to_idp(site_id, url):
    with pytest.raises(ValueError):
        resolve_configured_adapter(site_id, url)
