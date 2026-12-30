# 本地图片数据库项目文档

[队列、磁盘保护和后台服务](OPERATIONS.md)

[Linux 部署和历史路径迁移](LINUX.md) · 下文旧缓存位置仅适用于未设置 `IMAGE_DATA_ROOT` 的环境。

| 任务 | 说明 |
|---|---|
| 准备环境、迁移已有图库 | [安装与运行](project/RUNNING.md) |
| 搜索、下载、断点续跑 | [通用入口](DIRECT_RUNNER.md) · [LOC 专用入口](LOC_DIRECT.md) |
| 检查文件名并整理一个目录 | [图片重命名与导入](project/README_IMAGE_TOOL.md) |
| 检查来源、隔离混站、合并分库 | [管理脚本与查询示例](CATALOG_MANAGER.md) |
| 新站点适配和组件职责 | [项目首页](../README.md) · [工作流](../WORKFLOW.md) |

## Browser Use upstream documentation

The official documentation for Browser Use. The docs are published to [Browser Use Docs](https://docs.browser-use.com).

### Development

Install the [Mintlify CLI](https://www.npmjs.com/package/mintlify) to preview the documentation changes locally. To install, use the following command

```
npm i -g mintlify
```

Run the following command at the root of your documentation (where mint.json is)

```
mintlify dev
```
