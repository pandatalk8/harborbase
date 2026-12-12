# 更新记录

## 未发布

- 对齐 REST 的 HEAD、计数、跨域预检和项目自定义 schema。
- 处理 Edge Functions 子路由、请求及响应头、项目环境变量与可配置鉴权。
- 支持可轮换的新版发布 / 服务端密钥，验证邮箱确认、Magic Link 与密码重设。
- 按项目启用 Supabase Storage 与 Realtime，增加 Cloudflare R2 配置及 PostgreSQL 16 的逻辑复制镜像。
- 增加可复现的 Supabase SDK 对照测试，覆盖 28 项本地验收用例。

## 0.1.0 — 2026-12-05

### 初始预览

- 多组织、多项目管理和独立 PostgreSQL 数据库。
- Supabase Auth、PostgREST 自动 API 与 RLS 默认建表模板。
- 第三方登录配置、应用用户管理及受限成员令牌。
- Supabase Edge Runtime 函数部署与项目 JWT 验证。
- 加密数据库快照、恢复前备份、重建数据库恢复。
- Dashboard、JSON CLI、管理 API 与操作审计。
- 快速开始、应用教程、架构、部署、运维及贡献文档。

### 验证与限制

- 六项真实集成测试及浏览器核心流程已通过，详见验证记录。
- 第三方 OAuth、SMTP 投递、100 项目容量、完整容器部署和 VPS HTTPS 尚待验证。
- 未提供 Storage / Realtime 完整实现、PITR、定时异机备份、MCP 或公共租户隔离。
