# 单目录图片重命名与 SQLite 导入

下载入口默认会执行整理。只有需要处理历史目录、补做整理或修改命名时，才需单独运行此脚本。它会使用指定的站点简称整理整个文件夹。先用[目录管理器](../CATALOG_MANAGER.md)检查混站，避免把不同来源统一标成同一站点。

## 预览改名

在项目根目录运行。示例使用 Huntington 的默认无 Agent 目录，实际使用时请同时替换目录、站点和关键词。

```powershell
$folder = '.\Huntington\Images\DirectCache'
.\.venv\Scripts\python.exe scripts/prefix_images_and_import.py --folder $folder --site huntington --keyword buddha --remove-sequence --dry-run
```

- 需要图片和 `image_record.jsonl`。先备份两者，确保没有下载任务正在写入。
- `--site` 必填，`--keyword` 可选。已有匹配前缀时会先清理再生成目标名称。
- `--remove-sequence` 可去掉三位以上序号。例如 `kyohaku_buddhist_013_Gatten_b8de84ab.jpg` 整理后为 `kyohaku_buddhist_Gatten_b8de84ab.jpg`。
- 去掉序号后若目标完整文件名相同，原序号可区分时按原序号排序添加 `_1`、`_2` 等后缀。无法安全区分时会报冲突。文件名相似不代表内容相同。

## 执行并检查

确认预览正确后去掉 `--dry-run`。下面的命令会更新实际文件名和记录，再调用现有导入器。

```powershell
.\.venv\Scripts\python.exe scripts/prefix_images_and_import.py --folder $folder --site huntington --keyword buddha --remove-sequence
```

检查 `image_catalog.sqlite3` 的导入结果。若入库失败，请先检查已经改名的文件和 JSONL。确认分库正常后运行 `python catalog_manager.py --merge` 更新项目总库。

如果只需为缺库目录建库且不希望改名，可使用 `python catalog_manager.py --root $folder --build --large 0`。这个命令不会刷新已有分库。已有分库需重新导入时，先确认 JSONL 中的路径仍指向本目录。
