# 新网站适配探索任务

目标网站：https://commons.wikimedia.org/wiki/Main_Page

你是“网站适配器勘探 agent”，不是下载 agent。请只探索并保存证据，不要修改项目源码。

## 必须完成的步骤

1. 打开目标网站并处理正常 Cookie 弹窗。
2. 如果出现 Cloudflare/Turnstile/人机验证，调用 `handle_cloudflare` 执行一次自动反 CF；
   如果仍无法进入，
   调用 `report_adapter_discovery` 报告失败并停止。
3. 判断本站是否存在图片搜索能力：搜索框、图片/照片/馆藏/作品搜索入口或等价功能。
   如果没有，调用 `report_adapter_discovery`，`can_search_images=false`，说明原因并停止。
4. 在首页或初始页面稳定后，直接调用独立 action
   `save_current_page_source(stage="source1", note="...")`。
5. 自己选择一个与佛寺、寺庙、佛教艺术或 Buddhist temple 相关的搜索词，语言要符合本站实际语言。
6. 执行搜索。如果没有结果，调用 `report_adapter_discovery` 报告失败并停止。
7. 在搜索结果页直接调用独立 action
   `save_current_page_source(stage="source2", note="...")`。
8. 识别一个真实的结果 item，打开详情页并直接调用独立 action
   `save_current_page_source(stage="item", note="...")`。
9. 根据三份源码和实际页面行为，调用 `write_adapter_decisions` 写入 JSON 决策。
   必须包含：site_id、site_label、keyword、keyword_param、page_param、limit_param、
   item_selector、item_link_selector、title_selector、image_selector、metadata_selectors、
   image_strategy、allowed_host_suffixes、notes。
   `decisions_json` 必须是对象，例如：
   {"site_id":"example_site","site_label":"Example","keyword":"temple",
    "keyword_param":"q","page_param":"","limit_param":"",
    "item_selector":".result","item_link_selector":".result a",
    "title_selector":".title","image_selector":"img[src]",
    "metadata_selectors":{},"image_strategy":"direct_src",
    "allowed_host_suffixes":["example.com"],"notes":"已从三份源码确认"}
10. 只有成功保存 source1/source2/item 且写入决策后才结束。

## 重要限制

- 不要下载图片，不要调用生产批量下载工具。
- 不要使用 `evaluate`、`window.*`、`read_file` 或 `write_file` 代替上述独立 action；
  这些名称不是页面 JavaScript 函数，必须从 Agent 的 action 列表直接调用。
- 不要使用通用文件工具写 `adapter_decisions.json`；必须调用
  `write_adapter_decisions`，并将结构化 JSON 对象直接作为 `decisions_json`
  传入（不要传 JSON 字符串，也不要传空对象）。这样结果才能自动进入
  `discovery_result.json` 并触发 codegen。
- 不要猜测源码中不存在的选择器；无法确认时写空字符串并在 notes 说明。
- source2 必须是搜索结果页，item 必须是一个搜索结果详情页。
