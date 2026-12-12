# 文档导航

HarborBase 0.1.0 是适合可信管理员本地试用的自托管后端平台。

| 目标 | 文档 |
| --- | --- |
| 补全产品需求、优先级、验收与目标设计 | [功能需求与设计补全稿](product-requirements-and-design.md) |
| 核对 Supabase 高频能力及实际兼容差异 | [Supabase 兼容性验证](supabase-compatibility.md) |
| 配置自定义 schema、API 密钥、Cloudflare R2 和 Realtime | [Supabase 兼容服务配置](supabase-services.md) |
| 第一次安装并打开 Dashboard | [快速开始](quickstart.md) |
| 从零实现用户私有笔记应用 | [基础教程](tutorial.md) |
| 理解组件、数据模型与隔离机制 | [架构设计](architecture.md) |
| 使用 CLI 与 AI 智能体协作 | [CLI 与权限](cli.md) |
| 在 VPS / Docker 上运行 | [部署指南](deployment.md) |
| 启停、备份、恢复与故障处理 | [运维手册](operations.md) |
| 理解权限和当前安全边界 | [安全说明](../SECURITY.md) |
| 查看已经实际验证的范围 | [验证记录](verification.md) |
| 提交代码和文档 | [贡献指南](../CONTRIBUTING.md) |
| 了解版本变化 | [更新记录](../CHANGELOG.md) |

推荐顺序：快速开始 → 基础教程 → CLI → 架构 → 部署与运维。

管理 API 的完整交互式参数说明由运行中的服务生成：访问 `/docs`；机器可读说明位于 `/openapi.json`。CLI 的命令清单由 `node bin/hb.mjs schema` 生成，应以当前版本输出为准。
