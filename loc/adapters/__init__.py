"""LOC 站点适配器."""
from adapters.base import ItemImageResolution, SearchPageResult, SiteAdapter
from loc.adapters.loc import LOCAdapter

__all__ = ['ItemImageResolution', 'SearchPageResult', 'SiteAdapter', 'LOCAdapter']
