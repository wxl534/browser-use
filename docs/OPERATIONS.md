# 服务器采集与维护

先完成 [Linux 环境配置](LINUX.md)。批量采集优先使用 Direct，站点探索和需要模型决策时再使用 Agent。队列使用 Direct 无头模式，每个任务有独立缓存和断点。入队时指定目标图片总数。

## 命令行

```bash
python task_queue.py add --site loc --keyword monastery --target 100
python task_queue.py add --site idp --keyword temple --target 100
python task_queue.py list
python task_queue.py work --once
```

add 输出任务编号。work --once 只取一个任务，省略 --once 则常驻等待。已安装后台服务时只需入队。每个运行目录只允许一个工作进程，按编号串行执行，任务内继续使用下载并发设置。支持 loc、idp、cadai、kyohaku、huntington。

```bash
python task_queue.py pause 1
python task_queue.py list
python task_queue.py resume 1
```

将 1 换成实际编号。运行中暂停先显示 pausing，等当前批次结束后变成 paused。LOC 按页检查。最后一批已完成的任务可能直接显示 done。paused、failed、low_disk 可在排除问题后 resume。不自动重复失败任务。工作进程重启时自动恢复意外中断的 running 任务，用户主动暂停的任务保持暂停。

- 队列位于 IMAGE_RUNTIME_ROOT/queue.sqlite3，放在本机持久目录。不要让多台机器共享运行目录。
- 图片和断点位于 IMAGE_DATA_ROOT/collections/站点/direct/job-编号-唯一标识，未配置数据根时队列写入项目 data/collections。不同任务即便关键词相同也分开保存。续跑用 resume，避免重复 add。
- IMAGE_MIN_FREE_MB 以 MiB 计，缺省 1024，服务器样例预留 10240。设为 0 关闭。下载前检查数据分区剩余空间，已在传输的文件仍会占空间，请为并发大图、浏览器和数据库保留余量。退出码 75 表示暂停，76 表示空间不足。
- 任务正常结束会整理文件并导入分库。停止写入后运行 `python catalog_manager.py --build --incremental` 更新总库。参见 [总库维护](CATALOG_MANAGER.md)。

## systemd 用户服务

服务模板假设项目位于 ~/image-crawler。若路径不同，先修改 WorkingDirectory 和 ExecStart。确认数据盘已挂载且当前账号可写。需要主机提供 systemd 用户会话。

```bash
mkdir -p ~/.config/systemd/user
cp deploy/image-crawler.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now image-crawler.service
systemctl --user status image-crawler.service
journalctl --user -u image-crawler.service -f
```

停止服务使用 `systemctl --user stop image-crawler.service`。服务会请求当前任务保存进度并等待退出，超时 1800 秒后终止剩余进程。修改 .env 后重启服务。默认随用户会话启动，若需要无人登录时自动启动，请与服务器管理员确认账号已启用 lingering。没有 systemd 时可在组内调度系统中运行 work --once。

