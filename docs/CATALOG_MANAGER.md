# 图片目录与数据库管理

[Linux 部署和历史路径迁移](LINUX.md) · 下文旧缓存位置仅适用于未设置 `IMAGE_DATA_ROOT` 的环境。

在 browser-use-main 根目录运行。默认只读，递归扫描项目或 --root 指定的目录。每层仅统计直属图片，跳过隐藏目录、浏览器配置、虚拟环境和目录链接，单列 pending 临时图片。历史备份、文档和无下载标记的目录也可能出现在盘点表。

```powershell
python catalog_manager.py
python catalog_manager.py --csv catalog_inventory.csv
python catalog_manager.py --build --merge --csv catalog_inventory.csv
python catalog_manager.py --merge --verify
python catalog_manager.py --quarantine-mixed --merge
python catalog_manager.py --delete-small --merge
```

## 规则

- 检查 image_record.jsonl、image_catalog.sqlite3 和支持的 YDZT PDF 清单。优先根据本地文件对应的详情页域名判断来源，无记录时尝试已知文件名前缀。来源未知的图片不证明整个目录属于同一站点，请复核 CSV。文件名前缀可能是搜索词，因此隔离前需核对原始记录。
- 混站目录整夹排除，既不建分库也不合并。--quarantine-mixed 逐个输入 MOVE 后移至根目录下的 .catalog_quarantine/随机编号/原相对路径，恢复时按原相对路径移回。没有自动物理删除混站数据。
- --build 对超过 500 张且无库的非混站目录建库。--large 0 可处理扫描范围内所有有图片的目录，建议配合 --root 限定下载目录。已有分库不刷新。没有匹配记录的文件进入 orphan_images，记录错误会阻止发布该分库。
- --delete-small 仅逐个处理 1 到 14 张、有 JSONL 或分库标记的非混站目录。输入 DELETE 永久删除整个文件夹及全部内容，包括元数据、日志和浏览器配置，回车跳过。扫描根目录、含其他子目录或未完成下载的文件夹受保护。--small 和 --large 均为严格边界。请在下载任务停止后运行维护操作。
- --merge 重建扫描根目录下的 image_master.sqlite3。保留所有分库和图片原件。总库是派生快照，勿直接编辑。移动、删除目录或更新分库后须重新合并。合并时按当前分库所在位置纠正路径，核对大小，忽略失效及临时记录。默认采用分库已有的 SHA-256，--verify 会重读所有图片计算哈希，耗时较长。
- images 按哈希保留首条匹配的主记录。image_sources 保存所有参与合并的分库来源、当前路径和原始行。duplicates 视图列出跨库重复组。原始 JSON 中的历史路径保留作溯源，打开文件请使用 file_path。分库建库前已经丢失的来源无法恢复。

## 查询示例

```sql
SELECT source_site, count(*) FROM images GROUP BY source_site;

SELECT file_path, page_url, metadata_text FROM images
WHERE title LIKE '%temple%' OR metadata_text LIKE '%temple%';

SELECT s.sha256, s.source_db, s.file_path
FROM image_sources s JOIN duplicates d USING(sha256)
ORDER BY s.sha256;
```


## 增量更新

`python catalog_manager.py --build --incremental` 先按原阈值补建缺库，再更新总库。首次创建总库或首次接管没有来源状态表的旧库时，会处理所有可用分库。之后仍盘点文件、检查混站和读取分库，使用文件名、大小和时间信息判断哪些分库需要重新合并。分库移走或变成混站时，其旧来源将从总库移除，有其他副本时保留可用来源。空集合及异常情况拒绝发布。已有分库的元数据变化需要先重新导入分库。

更新前请确认挂载完整，停止同一图库的写入和同步。增量模式无法辨别临时掉线的子目录与主动移除。日常更新不会逐图重算哈希。迁移后及定期深度检查请使用 `python catalog_manager.py --merge --verify`。
