"""loc.gov (Library of Congress) 站点插件.

与 sites/idp.py 对称:把 LOC 特有的参数模型定义在此,并通过
`run_search_page_batch` + `LOCAdapter` 暴露批量下载工具.

同时把 LOC 的下载 hint 注册到通用工具链,使 `next_search_item` / 通用下载器
知道该站点的 item 详情链接选择器,从而与 IDP 的注册方式保持一致.
"""
from pydantic import BaseModel, Field

try:
    from tools_registry import register_download_site_hint
except ImportError:  # pragma: no cover - partial runtime or isolated import
    def register_download_site_hint(*args, **kwargs):
        return None


class NavigateLocSearchPageParams(BaseModel):
    """跳转 LOC 搜索结果页的参数模型."""
    keyword: str = Field(default='china buddhist', description='搜索关键词,默认 china buddhist')
    page: str | int = Field(default=1, description='页码;工具会从类似 2D 的脏值中提取数字')
    limit: str | int = Field(default=50, description='每页条数;工具会限制到 1-100')


class DownloadCurrentLocSearchPageImagesParams(BaseModel):
    """批量下载当前 LOC 搜索结果页中的图片."""
    target_count: int = Field(default=100, ge=1, description='总目标有效记录数,达到后自动停止')
    max_items: int = Field(default=50, ge=1, le=100, description='当前搜索页最多处理多少个藏品结果')
    start_index: int = Field(default=0, ge=0, description='从当前搜索页第几个结果开始处理,0 表示第一个')
    images_per_item: int = Field(default=1, ge=1, le=5, description='每个藏品最多保存几张图片,默认只保存主图')
    file_prefix: str = Field(default='temple', description='保存文件名前缀,例如 temple')
    title_prefix: str = Field(default='loc', description='图片标题/文件名前缀')
    allowed_host_suffixes: list[str] = Field(
        default_factory=lambda: ['loc.gov', 'tile.loc.gov', 'cdn.loc.gov'],
        description='允许下载的官方域名后缀',
    )
    record_filename: str = Field(default='image_record.jsonl', description='结构化记录文件名')
    info_filename: str = Field(default='temple_photo_info.md', description='Markdown 信息表文件名')
    timeout_seconds: int = Field(default=120, ge=30, le=900, description='Python 直接下载单张图片的超时时间')


register_download_site_hint(
    ['loc.gov', 'tile.loc.gov', 'cdn.loc.gov'],
    item_link_selector='a[href*="/item/"]',
)
