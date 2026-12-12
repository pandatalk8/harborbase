# Supabase 兼容服务配置

这些配置使用 HarborBase 管理员会话或项目级管理员令牌。应用继续使用官方 `supabase-js`，创建客户端时填写 HarborBase 的项目 URL 和该项目的 API 密钥。

## REST 自定义 schema

先用 SQL 创建项目拥有的 schema、开启相应表的 RLS，并给业务角色授予最小权限。再更新暴露列表：

```bash
node bin/hb.mjs db expose --project PROJECT_ID --schemas public,app_data
node bin/hb.mjs db schemas --project PROJECT_ID
```

列表的首项为默认 schema，更新会重启项目 PostgREST。客户端可显式使用 `supabase.schema('app_data').from('items')`。平台保留 schema（Auth、Storage、Realtime 等）不接受作为 Data API 的暴露项。参考 [Supabase 自定义 schema 文档](https://supabase.com/docs/guides/api/using-custom-schemas)。

## 密钥与函数

项目连接信息同时提供 `publishable_key`、`secret_key`、旧 `anon_key` 和 `service_role_key`。浏览器使用 publishable key，服务端需要提升权限时使用 secret key。除用户 JWT 外，`supabase-js` 会发送 `apikey`。有效的用户 JWT 保留其 RLS 角色。项目管理员可以单独轮换新版密钥：

```bash
node bin/hb.mjs projects rotate-key --project PROJECT_ID --kind secret
```

轮换会立即阻断新 HTTP 请求使用旧版该密钥。已建立的 WebSocket 连接按上游会话生命周期结束。旧 JWT 密钥不随此操作轮换。

函数默认注入 `SUPABASE_URL`、`SUPABASE_PUBLIC_URL`、`SUPABASE_ANON_KEY`、`SUPABASE_PUBLISHABLE_KEY` 和运行时标识。管理端运行在 Docker Compose 内时，函数调用 `SUPABASE_URL` 会走 Docker 内部网络。本机开发默认使用 `host.docker.internal`，其他拓扑可用 `HB_FUNCTION_API_URL` 指定可信的管理端根地址。

项目管理员可用 `--privileged true` 额外注入服务端密钥与项目数据库连接串。第三方 Webhook 可由管理员以 `--verify-jwt false` 部署，再在函数内验证提供商签名。修改这两种函数仍需要项目管理员权限。轮换新版密钥后，依赖该密钥的函数需重新部署以刷新环境变量。

## Storage 与 Cloudflare R2

先对测试项目启用本地文件模式。在临时私有目录创建 `storage.local.json`，内容为 `{"backend":"file"}`，再执行：

```bash
node bin/hb.mjs storage configure --project PROJECT_ID --file /path/to/storage.local.json
node bin/hb.mjs storage get --project PROJECT_ID
```

使用 R2 时，创建私有 bucket，签发只允许访问这个 bucket 的 S3 凭据，使用 `0600` 权限将以下值保存在仓库之外：

```json
{
  "backend": "r2",
  "account_id": "YOUR_32_HEX_ACCOUNT_ID",
  "bucket": "your-project-bucket",
  "access_key_id": "YOUR_BUCKET_SCOPED_ACCESS_KEY_ID",
  "secret_access_key": "YOUR_BUCKET_SCOPED_SECRET_ACCESS_KEY"
}
```

用同一条 `storage configure` 命令传入该文件。HarborBase 将密钥加密保存，给上游 Storage 配置 R2 的 S3 端点、`auto` 区域、路径样式和兼容校验选项。Storage 仍负责对外 API、数据库对象元数据、RLS 和签名链接。应用看到的 bucket 是逻辑资源，R2 bucket 是底层存储。R2 凭据始终由服务器使用。参考 [Supabase 自托管 S3](https://supabase.com/docs/guides/self-hosting/self-hosted-s3) 和 [Cloudflare R2 S3 API](https://developers.cloudflare.com/r2/api/s3/api/)。

同一个项目已有对象时，切换存储目的地会被拒绝。迁移需要协调文件副本与对象元数据，当前数据库快照只包含元数据。文件模式的 `harborbase-<项目 ID>-storage` 数据卷和 R2 对象应分别纳入灾备。R2 路径需要用真实账户执行上传、下载、删除和签名链接验证后再上线。

## Realtime

在 PostgreSQL 16 的现有数据卷上启用逻辑复制时，安排 HarborBase 数据库重启窗口。构建同一 PostgreSQL 主版本的镜像：

```bash
docker build -f Dockerfile.postgres -t harborbase-postgres-realtime:16 .
```

在现有 `.env` 添加以下设置并执行 `python3 scripts.py up`。此操作保留数据卷，并会在配置改变时重建本平台数据库容器：

```dotenv
HB_DB_IMAGE=harborbase-postgres-realtime:16
HB_WAL_LEVEL=logical
HB_REPLICATION_SLOTS=40
HB_MAX_SLOT_WAL_KEEP_SIZE=1024MB
```

```bash
node bin/hb.mjs realtime enable --project PROJECT_ID
node bin/hb.mjs realtime get --project PROJECT_ID
```

启用后将需要订阅的业务表加入 `supabase_realtime` publication：

```sql
alter publication supabase_realtime add table public.notes;
```

应用从原客户端创建 Realtime channel。每个启用项目单独运行上游 Realtime 容器，并使用该项目的 publication 和加后缀的复制槽。按实际启用项目数设置复制容量，观测空闲槽和 WAL 留存。40 个槽是示例配置，不能据此承诺承载 100 个活跃项目。收紧留存上限可能使长期离线的复制槽失效。

私有频道由应用使用 `supabase.channel(topic, { config: { private: true } })` 加入。为项目数据库中的 `realtime.messages` 配置 RLS。通过 `realtime.topic()` 和 `auth.uid()` 检查频道成员资格，用 `SELECT` 策略控制接收，用 `INSERT` 策略控制发送 Broadcast 和发布 Presence。当前由 VPS 上的数据库运维账号执行这类策略迁移，HarborBase Dashboard 和 CLI 的普通项目 SQL 接口缺少 `realtime` schema 的 DDL 权限。策略示例见 [隔离测试 SQL](../tests/supabase-compat/private-realtime.sql) 和 [Supabase Realtime Authorization](https://supabase.com/docs/guides/realtime/authorization)。

## Cloudflare Tunnel 与 Access

部署到自己的服务器时可以通过 Cloudflare Tunnel 对接 `127.0.0.1:5680`，将 `HB_PUBLIC_URL` 设成正式 HTTPS 地址。Cloudflare Access 可保护管理页面及 `/api/*`，应用的 `/p/*` 需要继续按项目 API 或 JWT 认证。针对公开 Auth 回调、对象下载和 Realtime WebSocket，检查是否被 Access 重定向或缓存规则拦截。按实际方案验证 Tunnel、回调和连接续期。参考 [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/) 和 [Access 的公开路径规则](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/)。
