# site_profiles

每个站点使用一个 JSON 文件。`adapters/registry.py` 的 `load_config_adapters()` 读取可用配置并构造 `ConfigIIIFAdapter`。可以用 `adapters/profile_site.py` 生成草稿，人工核对结果页 URL、分页、详情链接、藏品 ID、manifest 和图片域名。

仅放入 JSON 不会在 `direct_runner.py --list-sites` 中新增选项。还需接入站点工厂、批量参数模型和工具注册。详见[通用下载入口](../../docs/DIRECT_RUNNER.md)和[站点适配说明](../../README.md#接入新站点)。
