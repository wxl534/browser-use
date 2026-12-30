"""Embedded LOC adapter package.

This package keeps the LOC-specific adapter/site-plugin/tool-action interface in a
single namespace under `loc.loc_new`, while reusing the canonical runtime in the root
project instead of duplicating the production logic.
"""

__all__ = ['build_loc_search_url', 'navigate_loc_search_page', 'run_loc_batch']


def build_loc_search_url(*args, **kwargs):
    from .runner import build_loc_search_url as _impl
    return _impl(*args, **kwargs)


def navigate_loc_search_page(*args, **kwargs):
    from .runner import navigate_loc_search_page as _impl
    return _impl(*args, **kwargs)


def run_loc_batch(*args, **kwargs):
    from .runner import run_loc_batch as _impl
    return _impl(*args, **kwargs)
