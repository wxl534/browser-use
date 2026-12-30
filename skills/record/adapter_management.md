# 适配器管理菜单：测试与使用记录

## 功能

运行 `runner.py` 且不传 `--site` 或 `--operation` 时，会先显示三个选项：

1. 对已有网站爬虫
2. 对新网站构建适配器并爬虫
3. 删除已有适配器

删除列表只包含生成的、新建的或遗留 draft 适配器。`idp`、`loc`、`kyohaku`、`cadai` 四个内置适配器不能删除。输入适配器编号后立即执行删除，输入 `0` 返回菜单；删除操作不再额外询问确认。

删除会清理适配器源码、配置、注册项、生成证据和对应 skill，同时保留工作区里的历史下载目录（如 `Images`、`ImagesCache`）。删除前会检查运行锁、路径越界、符号链接/目录联接，以及共享注册文件中是否存在无法安全判断的引用。检查失败时会停止并保留原文件。

## 推荐测试顺序

以下命令请在 PowerShell 中由用户执行；本次修改未在这里启动 pytest、浏览器或 LLM。

```powershell
Set-Location D:\desktop\1\browser-use-main

# 1. 语法检查（不会启动浏览器）
uv run --no-sync python -m py_compile runner.py core\site_adaptation\management.py tests\test_adapter_management.py

# 2. 适配器管理回归测试（全部使用 pytest 临时目录）
uv run --no-sync python -m pytest tests\test_adapter_management.py -o addopts="" -q
```

回归测试会覆盖清单发现、注册项精确删除、历史目录保留、活动锁阻止、恶意路径字段忽略、符号链接阻止、冲突元数据、失败回滚、仅有 profile 的孤立适配器，以及启动菜单分支。测试不会删除项目中的真实适配器。

## 手动菜单测试

```powershell
# 显示启动菜单；输入 0 应安全退出
uv run --no-sync python runner.py

# 直接进入删除菜单；输入 0 应返回并退出
uv run --no-sync python runner.py --operation delete
```

确认删除真实新增适配器前，先查看菜单列出的编号、站点 ID 和状态。选中编号后删除会立即发生；代码和配置不可由此操作恢复，请先自行备份。历史下载目录按设计保留。

命令行兼容入口仍可使用：`uv run --no-sync python runner.py --site <已有站点 URL 或 site_id>`。新站点入口为 `uv run --no-sync python runner.py --operation adapt --site https://example.com`；它仍遵守 P0 的 draft、离线校验和安装门禁，候选适配器未验证通过时不会被当作可爬虫站点。

## 预期结果

- `py_compile` 无输出并返回 0。
- pytest 显示本文件的测试全部通过。
- 启动菜单输入 `0` 不修改任何适配器。
- 删除成功后，选中的新增适配器不再出现在删除列表；内置适配器仍可正常选择爬虫。

如果命令失败，请把完整命令和完整错误输出贴回，我再根据具体环境修正；不要只贴最后一行异常。
