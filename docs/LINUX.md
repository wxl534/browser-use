# Linux 代码部署和历史路径迁移

[队列、磁盘保护和后台服务](OPERATIONS.md)

## 准备代码

在原项目下执行 `python scripts/package_server.py`，将 dist 下的压缩包和同名 .sha256 文件传到服务器的空目录。脚本按清单打包本地修改版 browser_use、五站点配置、命令行入口、Web 源码和回归测试。历史实验、个人 .env、已下载图像、SQLite 和浏览器状态不随包迁移。打包前检查自定义配置中是否包含私密信息。

在服务器用普通用户运行，准备 uv 和 Python 3.12。下载还需主机上可启动的 Chrome 或 Chromium 及其系统依赖。只做数据库管理时无需浏览器。

```bash
sha256sum -c image-crawler-linux.tar.gz.sha256
tar -xzf image-crawler-linux.tar.gz
cd image-crawler
uv sync --frozen --no-dev --python 3.12
source .venv/bin/activate
cp -n .env.server.example .env
```

编辑 .env，将两个目录改为自己有写权限的绝对路径。建议把数据放在大容量持久盘，把运行状态放在本机持久目录。检查组内配额和备份策略。shell 已导出的变量会覆盖 .env。不要同步正在写入的数据库，先将 OneDrive 文件完整下载到服务器本地，再启动维护任务。

## 路径和入口

- `configs/sites/<site>/task_config.json` 保存各站点任务默认值。模板在 `configs/templates/`。通过 runner.py 生成任务，避免手改生成文件。
- `IMAGE_RUNTIME_ROOT` 下的 tasks 存放生成任务，logs 存放框架日志。默认使用项目下的 runtime。同一运行目录一次只启动一个 Agent 调度器。
- `IMAGE_DATA_ROOT/collections/<site>/<direct 或 agent>/current` 存放当前任务的图片、记录、进度和任务日志。未设置数据根时保留原缓存布局。显式指定缓存或扫描路径时请检查实际目录。
- `direct_runner.py` 适合服务器批量采集，无需模型密钥。Agent 入口为 runner.py，需另配模型。Web 后端按 IDP Agent 缓存读取。
- 站点实现统一在 adapters，通用下载和路径处理在 core，数据库实现位于 database。旧导入、改名及管理命令仍可用。

先在空数据目录做小批验证。遇到站点要求交互时，停止无人值守任务并检查访问条件。

```bash
python direct_runner.py --list-sites
python direct_runner.py --site huntington --keyword buddha --target 3 --headless
python catalog_manager.py
```

核对图片、image_record.jsonl 和分库后，再增加目标。需要不同任务时可另设数据根，避免把历史目录作为当前下载缓存。

## 转换已有记录

把历史文件夹放到 collections 下的单独子目录，保留图片、记录和分库之间的原有层级。也可以给下列命令逐条追加 `--root /实际目录`。总库位置以扫描根为准。先停写并保留独立备份。

```bash
python catalog_manager.py --migrate-paths
```

预览不改原记录。检查混站、缺失文件、尺寸不符或忙碌目录，处理异常后再应用。应用时各修改目录会在 .path-backups 下保存原记录或分库。完成后重新生成总库并核验图片哈希，大库可能较慢。

```bash
python catalog_manager.py --migrate-paths --apply
python catalog_manager.py --merge --verify
```

JSONL 中 file_path 以图片目录为基准，SQLite 中 file_path 和来源分库路径以该数据库所在目录为基准，使用正斜杠。外部读取程序应将相对路径拼到对应基准目录。移动整个集合时保留层级，若改变内部层级请重建总库。迁移不负责补下载、重命名或恢复缺失文件。

