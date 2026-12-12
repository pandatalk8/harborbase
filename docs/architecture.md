# 架构设计

版本基线为 0.1.0。兼容性迭代增加项目级 Storage 与 Realtime，详情见 [兼容服务配置](supabase-services.md)及[实测记录](supabase-compatibility.md)。

## 目标与约束

为一个可信管理员管理多个应用提供统一后端：减少重复数据库进程开销，保留项目数据与认证隔离，以 Dashboard、HTTP API 和无交互 CLI 管理。当前优先本地运行和可验证恢复；100 项目为容量目标，尚未压测。

不包含公共多租户托管、高可用、全球边缘节点、完整 Supabase 兼容性或 MCP 服务。

## 系统结构

```mermaid
flowchart TB
  UI[Dashboard] --> CP[FastAPI 管理 API]
  CLI[Node CLI / AI 智能体] --> CP
  CP --> META[(SQLite 控制元数据)]
  CP --> DOCKER[Docker 容器编排]
  CP --> SNAP[加密快照文件]
  APP[应用客户端] --> GW[项目网关 /p/id]
  GW --> AUTH[每项目 Supabase Auth]
  GW --> REST[每项目 PostgREST]
  GW --> EDGE[每函数 Edge Runtime]
  AUTH --> PG[(共享 PostgreSQL 集群)]
  REST --> PG
  DOCKER --> AUTH
  DOCKER --> REST
  DOCKER --> EDGE
  CP --> PG
```

控制平面负责组织、项目、配置、受限令牌、审计和生命周期。数据平面处理应用用户认证、REST 查询、函数执行、可选 Storage 和 Realtime。两者运行在同一个 FastAPI 进程的不同路由中。

启用 Storage 后，每个项目使用独立容器、数据库登录角色与文件卷，或使用设置的 R2 bucket 作为底层存储。Realtime 使用项目级容器和 PostgreSQL 逻辑复制，复制槽以项目 ID 区分。应用 API、管理 API 和 Realtime 管理签名使用不同鉴权边界。浏览器的 WebSocket 通过项目路径代理至项目 Realtime 容器。

## 模块与源码

| 路径 | 责任 |
| --- | --- |
| `server/app.py` | 权限、数据持久化、编排、网关、备份恢复及 OpenAPI |
| `web/` | 无构建依赖的 Dashboard，调用管理 API |
| `bin/hb.mjs` | 无交互 CLI，使用 HB_URL / HB_TOKEN |
| `scripts.py` | 初始化、数据库启停、本机管理端启动 |
| `compose.yaml` | 共享数据库、可选管理容器、网络与数据卷 |
| `tests/` | 连接真实 Docker 环境的集成验证 |

当前管理服务采用单模块以缩短第一版路径；后续应拆出认证、项目编排、恢复任务与持久化层。

## 控制数据模型

```mermaid
erDiagram
  ORGS ||--o{ PROJECTS : owns
  ORGS ||--o{ MEMBERS : grants
  PROJECTS o|--o{ MEMBERS : scopes
  PROJECTS ||--o{ BACKUPS : snapshots
  PROJECTS ||--o{ FUNCTIONS : deploys
  ORGS ||--o{ AUDIT : records
```

- `orgs`：名称、ID、创建时间。
- `projects`：组织、名称、状态、加密配置、创建时间。
- `members`：具名访问身份、组织 / 可选项目范围、角色、令牌摘要、有效期。
- `backups`：项目、快照标识、标签、大小、密文 SHA-256、创建时间。
- `functions`：项目、函数名、容器映射、更新时间；当前只保留最新源码。
- `audit`：执行者、组织、项目、操作类型、时间。

成员的组织及项目一致性由管理 API 校验。应用用户在对应项目 PostgreSQL 的 `auth` schema 中，由 Supabase Auth 管理，不存入 SQLite 成员表。

## 项目创建过程

1. 校验平台身份及组织 admin 权限。
2. 生成项目 ID、JWT 密钥和三组随机数据库密码，加密配置存入 SQLite，状态置为 `provisioning`。
3. 创建项目数据库、owner / auth / api 登录角色。公共 anon、authenticated、service_role 角色由集群共享。
4. 撤销数据库 PUBLIC CONNECT，仅授权该项目登录角色连接；初始化 public / auth schema 和 auth.uid()。
5. 启动 Auth 与 PostgREST 容器，分别配置项目数据库及 JWT 密钥。
6. 等待服务健康后置为 `running`；异常置为 `error`。

Auth 角色的 search_path 为 auth、public，确保其迁移在认证 schema 内执行。当前创建为同步请求，无持久任务队列；失败可能留下资源，重试、幂等及自动回收是后续工作。

## 权限设计

平台 owner 使用安装管理员令牌，Dashboard 换取 8 小时会话。受限令牌带组织、可选项目范围、角色和到期时间；数据库只保存摘要。平台与应用 JWT 密钥互不相同。

| 操作 | viewer | developer | admin |
| --- | --- | --- | --- |
| 读取范围内项目、表结构、备份元数据 | 是 | 是 | 是 |
| SQL、建表、函数部署、创建备份 | 否 | 是 | 是 |
| 查看密钥、用户管理、认证配置、恢复 | 否 | 否 | 是 |
| 组织级创建项目、管理成员令牌 | 否 | 否 | 仅组织范围令牌 |

只有平台 owner 创建组织。项目范围令牌不能借助组织成员管理扩大权限。SQL 以项目 owner 执行，不能创建超级用户或连接其他项目数据库。

应用用户依赖独立签名密钥和 PostgREST 的 RLS。默认建表模板只允许 `auth.uid() = user_id`；SQL 工作台创建的其他表需开发者自行授权、开启 RLS。service_role 可绕过 RLS，禁止放入前端。

## 网关与函数

`/api/*` 是管理接口，`/p/{id}/auth/v1/*`、`rest/v1/*`、`functions/v1/*` 是应用入口。网关仅路由 running 项目，转发限定请求头和查询参数。管理写请求检查 Origin；应用接口支持不携带 Cookie 的跨来源 Bearer 请求。

每项目 Auth / REST 各一个容器，每函数一个 Edge Runtime 容器。容器设置内存、CPU、进程限制，移除 Linux capabilities，并禁止提权。函数部署权限意味着执行可信代码的权限；它不是经独立审计的不可信代码沙箱。有效 anon JWT 也能通过函数网关，因此用户授权需在函数业务逻辑内实现。

本机模式通过动态回环端口访问服务；管理容器通过 Docker DNS 访问。固定网络名称为 harborbase，数据库不直接暴露到公网。管理端使用 Docker socket，拥有主机级容器管理权。

## 备份与恢复状态机

```mermaid
stateDiagram-v2
  running --> restoring: 确认项目并生成恢复前快照
  restoring --> running: 重建数据库、事务恢复、服务健康
  restoring --> error: 任一步骤失败
  error --> restoring: 选择有效快照重试恢复
```

快照为 pg_dump 自定义格式，经 Fernet 加密并记录密文校验和。恢复验证权限、项目确认与校验和，先备份当前状态，再停 Auth / REST、重建目标数据库，以 pg_restore 单事务恢复并重新启动服务。重建使快照之后的对象也被移除。

SQLite 状态和 PostgreSQL / Docker 操作不是跨系统原子事务。中断后可能需要人工恢复。进程内 RLock 只适用于单进程；不可直接启动多个 Uvicorn worker。恢复只覆盖数据库，不能撤销已签发 JWT，也不回滚函数、OAuth 或平台配置。

## 持久化与秘密

PostgreSQL 使用 Docker volume；SQLite、加密配置、快照和函数源码放在 HB_DATA_DIR。管理员令牌与加密密钥位于安装数据目录，文件权限 0600。更换主机时需要完整迁移数据卷、控制元数据、密钥和环境配置；仅拷贝数据库 dump 不足以恢复整个平台。

Fernet 为对称加密，密钥丢失后无法解密；SHA-256 用于快照完整性比较，不代替安装密钥保护。宿主机管理员和 Docker 权限持有者属于可信边界。

## 容量与演进

共享 PostgreSQL 能降低重复进程开销，但数据库连接、CPU、内存和磁盘仍共享。每项目常驻服务及函数会增加开销；当前无项目级数据库配额、休眠、调度或故障自动切换。不能由空载内存采样推断 100 项目容量。

下一阶段按顺序考虑：可恢复异步任务与幂等编排 → 状态巡检、限额和容量压测 → 定时异机备份与恢复演练 → 人类成员登录及 MCP → 连接池、休眠与调度 → PITR / 高可用。高风险能力需先建立隔离与失败场景测试。
