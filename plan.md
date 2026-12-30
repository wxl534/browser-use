# 图片数据库项目路线图

项目目标是建立可追溯到原始藏品的图片数据库。运行说明见[首页](README.md)，组件职责见[工作流](WORKFLOW.md)。

## 当前能力

- [x] 通用无 Agent 下载入口支持 Huntington、IDP、Kyohaku、CADAI 和 LOC。LOC 复用专用流程。
- [x] Agent 菜单支持管理既有站点、探索新站、校验并安装生成的适配器。
- [x] 支持批次续跑、下载内容去重、文件名前缀整理、同名冲突处理和分库导入。
- [x] 支持混站排除及隔离、小目录逐项清理、补建缺失分库、跨库去重、来源追溯和 CSV 盘点。

## 1. 已完成（代码结构清理）
- [x] main.py → worker.py（单轮入口）、auto_run_until_target.py → runner.py（监工）
- [x] runner.py 加 RUN_ONCE 开关（默认 0 持续跑，改 1 单轮停）
- [x] 逐 item 兜底工具迁入 legacy/ 且默认不注册（download_image_from_url / next_search_item / extract_page_to_markdown），record_downloaded_image 受 BROWSER_USE_ENABLE_LEGACY_TOOLS 控制
- [x] 公共逻辑下沉 core/（task_parse.py、cache_layout.py），worker/runner 去重
- [x] 删死代码：worker 的 rotate_large_logs / 输入监听线程 / 重复 count；runner 6 个与 core 重复的函数
- [x] 注释 + 字符串全角中文标点 → 英文标点
- [x] info.md 删除；Information.md 移入 legacy/ 并清掉活跃引用

## 2. 待做（继续减负，低风险）
- [ ] runner.read_downloaded_count 与 core/cache_layout.count_downloaded_records 合并
- [ ] archive_cache / archive_cache_for_keyword_change 下沉公共模块
- [ ] 复核 legacy/ 是否还有可彻底删除的死工具

## 3. 后续工作建议

- [ ] 为来源不明、记录缺失和分库过期的目录提供人工复核清单与增量更新流程。
- [ ] 统一地点、年代、建筑类型和版权字段，保留原始元数据与来源网址。
- [ ] 对裁剪、压缩和不同尺寸的近似图片生成候选组，交由人工复核。当前内容去重只识别完全相同的文件。
- [ ] 为 IDP、Kyohaku 和 CADAI 验证可靠的末页信号后，再开放通用入口的 `--all`。
- [ ] 增加跨站点的真实小样本验证，覆盖多图藏品、断点恢复、末页与入库。

## 4. 维护须知（勿删）
- pyproject.toml：browser_use v0.11.9 包定义，.venv 由此 editable 安装，删则环境废
- Agent 的任务配置由 `runner.py` 和 `scripts/render_task.py` 管理，勿手改生成的 `task.md`。
- 无 Agent 下载由命令行参数控制。维护总库前请停止写入，保留原图、JSONL 和分库备份。
- 默认不 push GitHub
