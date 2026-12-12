# HarborBase

面向独立开发者和 AI 智能体的开源自托管后端平台。提供多项目 Dashboard、PostgreSQL、自动 REST API、项目独立认证、容器函数、文件存储、实时订阅和数据库快照恢复。

当前版本：**0.1.0，本地预览**。自研管理平台复用 Supabase Auth、PostgREST 和 Supabase Edge Runtime。它是对开源组件的组合与管理能力扩展，尚未完整 fork Supabase Studio，也不宣称与 Supabase 全部功能兼容。

## 文档

[快速开始](docs/quickstart.md) · [基础教程](docs/tutorial.md) · [架构设计](docs/architecture.md) · [CLI](docs/cli.md) · [部署](docs/deployment.md) · [运维](docs/operations.md) · [贡献指南](CONTRIBUTING.md) · [English](README.en.md)

[Supabase SDK 兼容性实测](docs/supabase-compatibility.md) · [API 密钥、R2 和 Realtime 配置](docs/supabase-services.md)

![HarborBase Dashboard](docs/dashboard.png)

## 快速启动

需要 Docker、Docker Compose、Python 3.13 或 3.14、Node.js 22+。

```bash
git clone https://github.com/pandatalk8/harborbase.git
cd harborbase
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock
python3 scripts.py up
python3 scripts.py dev
```

打开 <http://localhost:5680>。管理员令牌在 `.data/admin-token`，仅用于本机登录和创建受限访问令牌。不要提交或公开此文件。

Dashboard 从空白平台开始：创建组织 → 创建项目 → 创建数据表 → 设置认证 → 应用连接 REST API。测试运行后会保留真实的测试组织、项目和数据，供检查。

开发模式仅绑定回环地址，不会修改或停止其他 Supabase 项目。

日常操作：`python3 scripts.py status` 查看数据库状态；`python3 scripts.py down` 停止本项目的数据库和受管容器；`python3 scripts.py up` 重新启动它们。开发管理端用终端 Ctrl+C 停止，再以 `dev` 启动。更换 `HB_PUBLIC_URL` 后，应重启管理端并重启各项目服务，使 OAuth 回调配置生效。

## 第一版功能

| 能力 | 实现 |
| --- | --- |
| 组织 / 项目 | 多组织、每组织多项目、组织与项目范围权限 |
| 数据库 | 共享 PostgreSQL 16 实例，每项目独立数据库和登录角色 |
| 自动 API | PostgREST；SDK 可直接对接 REST；默认安全建表模板启用 RLS |
| 认证 | 每项目独立 Supabase Auth、JWT 密钥、邮箱认证和用户列表 |
| 第三方登录 | 配置 Google、GitHub、Apple、Azure、Discord；须提供自有凭据 |
| 应用用户管理 | 列表、停用和重新启用；数据访问通过数据库策略控制 |
| 平台权限 | 管理员 Dashboard 登录；具名令牌，viewer / developer / admin |
| 智能体 CLI | JSON 输出、稳定退出码、命令 schema、无交互、有限期受限令牌 |
| 函数 | TypeScript / Deno；独立受限容器；项目 JWT 验证 |
| 文件与实时 | 可按项目启用 Supabase Storage 和 Realtime，文件后端支持本地卷或 Cloudflare R2 配置 |
| 数据库运维 | 加密 pg_dump 快照、校验、恢复前自动备份、数据库重建恢复 |
| 审计 | 管理操作记录；不记录 SQL 正文、令牌和第三方秘密 |

“平台成员”与“应用用户”是两套身份：前者管理项目，后者使用你的应用。第一版平台成员使用具名访问令牌，尚无多人密码登录、邀请邮件或平台 OAuth 登录。

## 架构

```text
浏览器 Dashboard / hb CLI / HTTP 智能体
                  │
           HarborBase 管理 API
       ┌──────────┼──────────┐
    组织权限    审计与快照   容器编排
                  │
           项目 API 网关 /p/{id}
       ┌──────────┼──────────┐
   Supabase Auth  PostgREST  Edge Runtime
       └──────────┼──────────┘
      共享 PostgreSQL / 独立项目数据库
```

管理数据保存在本地 SQLite，项目业务数据保存在 PostgreSQL。项目配置通过 Fernet 加密；访问令牌只存 SHA-256 摘要。数据库没有为公共角色授予跨项目连接权限；SQL 工作台以非超级用户的项目所有者执行。

共享集群减少重复数据库实例开销，但不提供 CPU / I/O 的项目级硬隔离，也没有高可用性。每个项目仍有 Auth、REST 常驻服务，函数也占用容器资源；尚未做 100 项目容量测试。

## CLI 与智能体

```bash
export HB_URL=http://localhost:5680
# 从安全环境注入 Dashboard 创建的受限令牌
export HB_TOKEN=你的项目令牌

node bin/hb.mjs schema
node bin/hb.mjs doctor
node bin/hb.mjs orgs list
node bin/hb.mjs projects list --json
node bin/hb.mjs db tables --project PROJECT_ID
node bin/hb.mjs db create-table --project PROJECT_ID --name notes
node bin/hb.mjs db query --project PROJECT_ID --file query.sql
node bin/hb.mjs functions deploy --project PROJECT_ID --name hello --file hello.ts
node bin/hb.mjs backups create --project PROJECT_ID
node bin/hb.mjs backups restore --project PROJECT_ID --id BACKUP_ID --confirm PROJECT_ID
```

成功输出 `{ "ok": true, "data": ... }`；失败写 stderr，格式为 `{ "ok": false, "error": ... }`。退出码：0 成功、1 服务错误、2 参数错误、3 未认证、4 权限不足、5 网络错误。

CLI 支持 Codex、Claude Code 等能够执行命令的智能体。`schema` 可提供机器可读命令说明。第一版未实现 MCP 协议服务、OAuth 设备授权或自主审批机制。

应用接口前缀为 `/p/PROJECT_ID`：

```text
/auth/v1/signup
/auth/v1/token?grant_type=password
/auth/v1/authorize?provider=github
/rest/v1/notes
/functions/v1/hello
```

用 `supabase-js` 的 `createClient(projectUrl, publishableKey)` 连接项目。SDK 对照用例已覆盖 Auth、REST、Functions、Storage、Realtime 和新版密钥。`secret_key` 和旧 `service_role` 可绕过 RLS，只可保存在可信服务端。具体版本与实测边界见 [Supabase 兼容性实测](docs/supabase-compatibility.md)。

## 配置第三方登录

Dashboard → 用户与认证 → 提供商配置。Google、GitHub、Apple 等均需在提供商后台注册应用，并设置页面显示的精确回调地址。实际第三方登录只有在提供凭据并完成回调测试后才可标记为已验证。

Apple 的 secret 应填写自行签发的客户端 JWT，并在过期前更新；目前没有内置 Apple 私钥签发与自动轮换功能。SMTP 通过 CLI JSON 配置：

```json
{
  "site_url": "http://localhost:3000",
  "redirect_urls": "http://localhost:3000",
  "email_autoconfirm": false,
  "providers": {
    "github": {"enabled": true, "client_id": "YOUR_ID", "secret": "YOUR_SECRET"}
  },
  "smtp": {
    "host": "YOUR_SMTP_HOST", "port": 587,
    "user": "YOUR_SMTP_USER", "pass": "YOUR_SMTP_PASSWORD",
    "admin_email": "sender@example.com", "sender_name": "My app"
  }
}
```

```bash
node bin/hb.mjs auth configure --project PROJECT_ID --file auth.json
```

配置文件包含秘密，应限制文件权限并排除出版本库。默认不自动确认邮箱；本地测试可在 Dashboard 临时启用自动确认。

## Docker 容器部署

```bash
python3 scripts.py init
docker compose --profile container up -d --build
```

管理容器需要 Docker socket 才能创建项目服务，因此拥有主机级容器管理权限。此版本适合可信管理员管理自有项目，尚未作为不可信租户的公共托管平台加固。VPS 部署需额外配置 HTTPS 反向代理，并在 `.env` 中设置准确的 `HB_PUBLIC_URL`。管理端口和数据库端口默认仅绑定回环地址。

`.env` 中的 `HB_DATA_DIR` 必须是 Docker 主机上的绝对路径，确保管理容器启动的函数容器能够挂载代码目录。容器模式与本地开发模式不可同时占用 5680 端口。

## 备份与恢复范围

- 手动快照为项目数据库的 `pg_dump -Fc`，包含业务表与认证数据。
- 快照使用安装加密密钥加密并计算 SHA-256。
- 恢复需要 admin 权限和匹配的项目 ID，先创建 `before-restore` 快照，再暂停 Auth / REST、重建数据库、恢复快照并启动服务。
- 恢复过程中有短暂停机；恢复失败时项目标记为 error，可用恢复前快照重试。
- 函数代码、文件内容、OAuth / SMTP 配置和组织成员不随数据库快照回滚。Storage 数据卷或 R2 对象需要独立备份。
- 恢复不会使所有旧 JWT 立即失效，涉及敏感会话撤销时仍需相应设计。
- 本地快照不防主机损坏，需另行异机复制；当前无内置定时备份、保留策略、WAL 归档或 PITR。

整机备份需要同时保护 Docker PostgreSQL 数据卷、`.data`（尤其 encryption-key、control.db）及 `.env`。丢失 encryption-key 将无法解密配置和数据库快照。

## 验证

```bash
npm run check
.venv/bin/pytest tests/test_integration.py -v
```

集成测试连接真实本地平台，创建两个隔离项目；验证用户注册登录、RLS、跨项目 JWT 拒绝、数据库角色隔离、令牌撤销、完整快照恢复、函数鉴权与执行、CLI JSON 和退出码。每次执行都会新建测试资源，请使用专用本地环境。测试结果记录在 `docs/verification.md`。

## 下一阶段

容量压测、服务休眠、连接池、异步部署、多人 Dashboard 登录、MCP、异机备份、PITR、Storage 高级上传、Realtime 私有频道、项目资源回收、函数版本回滚及真实应用迁移。

## 开源

自研代码采用 MIT，依赖组件保留上游许可证，见 `NOTICE`。项目仍处于预览阶段，尚未发布到包仓库。贡献前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md) 和 [SECURITY.md](SECURITY.md)。
