"""LOC format preference and advertised download-size selection."""
from loc.adapters.loc import LOCImageOption, select_preferred_image


def option(name, label, format=''):
    return LOCImageOption(url=f'https://tile.loc.gov/{name}', label=label, format=format)


def test_tiff_beats_larger_jpeg():
    small = option('master.tif', 'TIFF (23.2 MB)')
    large = option('large.jpg', 'JPEG (30 MB)')
    assert select_preferred_image([large.url], [large, small]) == [small.url]


def test_largest_of_multiple_tiffs():
    small = option('a.tif', 'TIFF (900 KB)')
    large = option('b.TIFF?download=1', 'TIFF (23.2 MB)')
    assert select_preferred_image([], [small, large]) == [large.url]


def test_no_tiff_selects_largest_across_formats():
    options = [option('v.jpg', 'JPEG (900 KB)'), option('x.png', 'PNG (2 MB)'),
               option('x.jp2', 'JPEG2000 (1,024 KB)')]
    assert select_preferred_image([], options) == [options[1].url]


def test_format_attribute_identifies_extensionless_tiff():
    tiff = option('download?id=1', 'TIFF (2 MB)', 'TIFF')
    assert select_preferred_image(['https://tile.loc.gov/v.jpg'], [tiff]) == [tiff.url]


def test_unknown_sizes_and_empty_candidates():
    assert select_preferred_image([], []) == []
    assert select_preferred_image(['https://tile.loc.gov/r.jpg', 'https://tile.loc.gov/v.jpg'], []) == ['https://tile.loc.gov/v.jpg']
def test_iiif_fallback_does_not_corrupt_default_filename():
    from loc.adapters.loc import LOCAdapter
    url = 'https://tile.loc.gov/image-services/iiif/public:example/full/pct:12.5/0/default.jpg'
    assert LOCAdapter()._fallback_from_thumbnail({'thumbnail': url}).image_urls == [url]


def test_placeholder_and_thumbnail_are_not_download_candidates():
    from loc.adapters.loc import select_preferred_image
    assert select_preferred_image([
        'https://www.loc.gov/static/images/original-format/group-of-images.svg',
        'https://tile.loc.gov/example_150px.jpg',
    ], []) == []


def test_legacy_thumbnail_fallback_remains_supported():
    from loc.adapters.loc import LOCAdapter
    result = LOCAdapter()._fallback_from_thumbnail({
        'thumbnail': 'https://tile.loc.gov/storage-services/service/pnp/14586_150px.jpg',
    })
    assert result.image_urls == ['https://tile.loc.gov/storage-services/service/pnp/14586v.jpg']

