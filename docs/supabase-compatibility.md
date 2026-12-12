# Supabase 高频能力兼容性验证

**2026-12-12 复测：HarborBase 通过全部 28 项用例。Supabase CLI 本地对照环境通过 27 项，唯一差异是浏览器样式请求携带 secret key 时的返回。** Supabase 本地对照返回 200；HarborBase 返回 401，符合 [Supabase 托管文档对 secret key 的说明](https://supabase.com/docs/guides/getting-started/api-keys#secret-keys-and-elevated-access)。Google、GitHub、Apple 的真实账号回调和 R2 实际读写尚待凭据验证。

首轮基线为 Supabase 24 项通过，HarborBase 12 项通过、10 项失败、2 项受阻。保留原用例，新增用户登录后的新版密钥、浏览器 secret key、Magic Link PKCE 和重设密码四项。

## 1. 高频能力清单

按开发和迁移流程选取，频率来自产品场景判断，未使用 Supabase 用户统计。

| 能力 | 必须兼容的常见操作 |
| --- | --- |
| 数据库 / Data API | PostgreSQL、CRUD、过滤排序、分页及计数、关系查询、RPC、自定义 schema、RLS |
| Auth | 邮箱注册及验证、密码登录、会话刷新、退出、找回密码、OTP、Google / GitHub / Apple、服务端用户管理 |
| Storage | 公私有 bucket、上传下载、列表删除、公开 URL、签名 URL、对象权限 |
| Realtime | `.channel()`、Broadcast、Presence、Postgres Changes、私有频道与重连 |
| Edge Functions | `functions.invoke()`、HTTP 子路由、业务请求及响应头、项目环境变量、鉴权与常见部署配置 |
| API 密钥及开发流程 | `sb_publishable_` / `sb_secret_`、旧 JWT 密钥、迁移 SQL、类型生成、函数源码和配置迁移 |

接口范围参考 [Supabase JavaScript SDK](https://supabase.com/docs/reference/javascript/introduction)、[API 密钥](https://supabase.com/docs/guides/getting-started/api-keys) 和 [Supabase CLI](https://supabase.com/docs/guides/local-development/cli/getting-started)。

## 2. 验证方法

- 使用同一份 SQL、函数源码和 `@supabase/supabase-js` 2.120.0 运行两套本地环境。代码保持一致，分别注入各自的项目 URL 和密钥。
- 对照环境为 Supabase CLI 3.5.0，PostgreSQL 17.12、PostgREST v16.6、Auth v2.199.0、Edge Runtime v1.80.0、Storage v1.103.0、Realtime v2.181.0。显式将测试 schema 加入 API 暴露列表并将测试表加入 `supabase_realtime` publication。
- HarborBase 使用 PostgreSQL 16、PostgREST v14.18、Auth v2.199.0、Edge Runtime v1.80.0。用管理 API 创建独立测试组织和项目，启用测试 SMTP 和邮箱确认。Storage 使用项目的 Docker 文件卷，Realtime 使用项目数据库和启用逻辑复制的 PostgreSQL 16。
- 通过表示该用例的断言在两边均通过。失败表示实际结果与对照预期有差异。阻塞表示前置用例失败，未测试后续操作。未验证的能力单列。
- 本轮对照范围为 Supabase 本地开发栈和公开 API 文档。托管平台的部署、配额及故障行为需要独立验证。

## 3. 分阶段复测结果

| 阶段 | HarborBase 结果 | 变更 |
| --- | --- | --- |
| 首次对照 | 12/24 通过，10 项失败、2 项受阻 | 记录 REST、Functions、密钥、Storage、Realtime 差异 |
| REST 与 Functions | 16/24 通过 | 修复 HEAD 计数、CORS、自定义 schema、函数子路由、业务头和环境变量 |
| 密钥、认证与 Storage | 26/28 通过 | 发布 / 服务端密钥、邮箱确认、Magic Link PKCE、密码恢复及公私有文件流程通过 |
| Realtime 与完整复测 | 28/28 通过 | WebSocket、Broadcast、Presence 和 PostgreSQL 变更订阅通过 |

最终 Supabase 参考端通过 27/28，浏览器 secret key 用例返回 200。严格对照模式仍将它报告为差异。其余 27 项在两个目标均通过。

| 能力 | 通过范围与观察结果 |
| --- | --- |
| Auth（6 项） | 邮箱确认后登录、getUser / refreshSession、用户管理查询、退出、Magic Link PKCE 及一次性 code、重设密码后新旧密码行为 |
| REST（10 项） | CRUD、过滤、关系查询、RPC、auth.uid/role/jwt、分页及总数、HEAD、自定义 schema、浏览器预检、RLS 和匿名拒绝 |
| Functions（2 项） | SDK JSON 调用，子路由、双向自定义头及项目 URL 注入 |
| Storage（4 项） | 私有 / 公开 bucket、私有上传列表下载、签名 URL、拒绝其他用户、删除与公开 URL |
| Realtime（2 项） | Channel、Broadcast、Presence、已加入 publication 的表变更 |
| API 密钥（4 项） | Publishable key 触发匿名 RLS、登录后仍以用户身份访问、secret key 服务端访问、浏览器样式 secret key 拒绝 |

另外，8 项平台集成测试通过，包括项目角色、备份恢复、密钥轮换及跨项目拒绝，以及 Google / GitHub / Apple 授权跳转地址。OAuth 测试验证了跳转目的地和项目回调地址，完整账号授权需使用真实凭据。Realtime 上游管理接口拒绝项目 JWT，公开网关也不提供管理路由。启用 Storage 与 Realtime 的测试项目可创建并恢复数据库快照，恢复后服务重新就绪。快照范围是数据库及对象元数据，文件内容使用独立备份。

新版密钥测试使用各目标自行签发的密钥。旧 JWT 格式仍覆盖在 Auth、REST、Storage 等用例中。

### Realtime 私有频道授权

2026-12-12 补测，HarborBase 与 Supabase CLI 本地对照各通过 7/7 项。沿用 `@supabase/supabase-js` 2.120.0，每端使用两个项目和各自签发的用户 JWT，在 `realtime.messages` 上安装同一套 RLS 策略。策略用 `realtime.topic()` 和 `auth.uid()` 校验频道成员资格，分别控制接收、发送 Broadcast 和发布 Presence。参见 [Supabase Realtime Authorization](https://supabase.com/docs/guides/realtime/authorization)。

| 用例 | 预期 |
| --- | --- |
| 已授权成员 | 能加入频道，发送和接收 Broadcast，接收 Presence |
| 只读成员 | 能加入并接收消息，发送 Broadcast、发布 Presence 和创建成员资格均无法生效 |
| 已登录非成员 | SDK 收到明确的权限拒绝 |
| 匿名用户 | SDK 收到明确的权限拒绝 |
| 成员尝试加入另一频道 | SDK 收到明确的权限拒绝 |
| 两项目使用同名私有频道 | 两边都收到自己的广播，任何一边都收不到对方的广播 |
| 跨项目用户 JWT | 即使目标项目为该用户 ID 建立成员资格，也会拒绝对方项目签发的 JWT |

HarborBase 新启用 Realtime 时曾在首次私有频道授权上返回 `MissingPartition`。启用流程现在在租户迁移完成后初始化 UTC 消息分区（前一天至后三天），后续由上游 Realtime 维护。策略安装需要数据库运维账号，项目 SQL 编辑器没有 `realtime` schema 的 DDL 权限。

### 私有频道断线重连与令牌刷新

2026-12-12 补测，**HarborBase 与 Supabase CLI 本地对照各通过 11/11 项**，包含原有 7 项授权用例和下表 4 项新增用例。两端沿用 `@supabase/supabase-js` 2.120.0 和同一套 RLS 策略。

用例主动关闭测试客户端的 WebSocket，等待 SDK 自动建立新连接并重订阅原频道。令牌刷新用例显式调用 `auth.refreshSession()`，并检查当前连接的 `access_token` 消息与重新加入时的 `phx_join` 是否携带 Auth 签发的新 JWT。测试只在内存中比对令牌指纹。

| 用例 | 两端实测结果 |
| --- | --- |
| 成员与只读成员断线重连 | 两者都自动重订阅。成员发送的 Broadcast 和 Presence 到达只读成员，只读成员发送的两类消息均未送达 |
| 连接中刷新 JWT，随后断线重连 | 原连接继续收消息。重订阅使用新 JWT，重连后仍能收到广播 |
| 撤销成员资格后断开 WebSocket | 自动重订阅收到明确的权限拒绝。授权对照订阅者仍能收到新广播，已撤权用户收不到 |
| 撤销成员资格后在当前连接刷新 JWT | 频道发出权限错误并关闭，已撤权用户收不到后续广播 |

Realtime 会缓存已连接客户端的频道权限，并在加入频道或收到新令牌时重新评估。此处验证了这两个触发时点。自然过期触发的自动刷新及长时间断网后的恢复待验证。参见 [Supabase Realtime 授权缓存](https://supabase.com/docs/guides/realtime/authorization#updating-rls-policies) 和 [令牌刷新协议](https://supabase.com/docs/guides/realtime/protocol#access-token-refresh)。

## 4. 尚待验证

| 能力 | 当前证据与下一步 |
| --- | --- |
| 邮件生产投递及验证码模板 | 邮箱确认、Magic Link 与密码重设已在 Mailpit 实测。真实 SMTP 投递、纯数字 OTP 模板和生产域名仍需验证 |
| Google、GitHub、Apple | 已验证授权跳转及项目回调 URL。需要独立测试凭据覆盖真实回调、PKCE、取消和失败流程 |
| SSR 会话与同域多项目 | 本轮 Node 测试关闭会话持久化。SDK 2.120.0 默认会话存储键从 hostname 生成，同一 hostname 的不同项目路径需验证共享浏览器存储场景。评估项目子域名作为默认入口 |
| CLI / SQL 迁移 / 生成类型 | HarborBase `hb` 管理命令与 Supabase CLI 命令不同。需要选取真实应用的迁移目录和函数项目，验证能否应用、回滚、生成类型和重新部署 |
| 扩展、连接池与导入 | PostgreSQL 主版本与扩展集合有差异。应测试常用扩展、直连 / 池化连接与 SQL dump 恢复 |
| Storage 与 R2 | 本轮使用本地文件后端。R2 真实账户读写、断点续传、签名上传和文件一致性备份待验证 |
| Realtime 授权与韧性 | 已验证频道隔离、自动重订阅、显式刷新 JWT，以及重连或刷新时重新判权。令牌自然过期与自动刷新、长时间断网恢复、跨项目 Postgres Changes 待验证 |
| 函数发布和错误 | 覆盖 SDK 调用及请求转发。仍需验证公开 Webhook、二进制 / 流式响应、依赖和版本回退。函数与管理端共享域名时，网关过滤上游 Cookie 等敏感响应头，并给函数响应加沙箱策略 |

## 5. 兼容验收门槛

兼容声明限定在本报告已验证的场景。完整应用迁移仍需验证真实 OAuth 和 R2 凭据、OAuth 浏览器和 SSR 会话、Storage 高级上传及实际应用长时间断网后的恢复行为。

至少迁移两个代表应用。一个覆盖 Auth、CRUD 和 Storage，另一个覆盖 Realtime 和 Edge Functions。保留原 SDK 调用，核对 SQL 迁移、类型生成、文件数据、域名切换和回滚。

R2 是可选数据后端，Supabase Storage API 负责认证、签名、权限及项目文件路径。VPS 接入可用 Cloudflare Tunnel，管理入口可用 Access。配置和已知边界见 [兼容服务配置](supabase-services.md)。

## 6. 复现

用当前 HarborBase 的本地预览和一个独立 Supabase CLI 项目。CLI 项目 ID 固定为 `harborbase-parity-ref`，避免向现有项目写入测试表。给它配置未占用端口，打开 Auth、REST、Functions、Storage 和 Realtime，开启邮箱确认，启用 Mailpit，将 `parity_extra` 添加到 API schemas。把 `tests/supabase-compat/function.ts` 复制到参考项目 `supabase/functions/parity-echo/index.ts` 后启动。测试参考 Mailpit 需要同时加入 HarborBase Docker 网络，使 HarborBase Auth 能连接其 SMTP 端口。也可通过参数指定单独测试 Mailpit 的 HTTP 地址和 SMTP 容器名。

使用独立目录安装固定 SDK 版本，并设置 `SUPABASE_JS_ENTRY` 指向其 `dist/index.mjs`。在 HarborBase 仓库根目录执行：

```bash
.venv/bin/python tests/supabase-compat/compare.py \
  --reference-dir /path/to/disposable-supabase \
  --supabase-cli /path/to/supabase \
  --mailpit-url http://127.0.0.1:56924 \
  --enable-storage --enable-realtime
```

先按 [兼容服务配置](supabase-services.md) 启用 PostgreSQL 逻辑复制，再运行命令。脚本读取现有本地管理员令牌，通过 stdin 将测试凭据传给 SDK，输出每端 JSON 结果。每次会创建新的 HarborBase 测试组织和项目。重复使用同一个已初始化的 Supabase 对照环境时加 `--skip-reference-fixture`。需要让 CI 在任一用例失败、阻塞或对照不完整时返回非零，请加 `--require-parity`。

### 私有 Realtime 频道

启动两个相互独立的 Supabase CLI 测试项目，ID 分别为 `harborbase-parity-ref` 和 `harborbase-parity-peer`。为两个项目配置不同端口，启用数据库、Auth、REST 和 Realtime。为第二个项目设置独立的 `auth.jwt_secret`。如果启用了非对称签名，也要用 `supabase gen signing-key` 生成独立的密钥文件并设置 `auth.signing_keys_path`。默认本地签名配置可能在两个项目间复用，无法验证跨项目 JWT 拒绝。

```bash
.venv/bin/python tests/supabase-compat/private_realtime.py \
  --reference-dir /path/to/disposable-supabase \
  --peer-dir /path/to/disposable-supabase-peer \
  --supabase-cli /path/to/supabase
```

沿用上述 `SUPABASE_JS_ENTRY`，使用 Node.js 22 或更新版本。脚本在 HarborBase 创建两个独立组织和项目，并在四个测试数据库中安装同一套 RLS 策略。一次运行覆盖 7 项基础授权和 4 项重连与刷新用例。输出按目标分组，命令在任何用例失败时返回非零。测试会创建临时用户和成员记录，请使用可丢弃的本地环境。
