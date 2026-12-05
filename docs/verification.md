# 本地验证记录

日期：2026-12-05（Asia/Shanghai）

## 运行环境

- macOS ARM64，Docker Engine 29.1.3。
- 本次虚拟环境实际使用 Python 3.14.7；Node.js v25.6.0。
- PostgreSQL：postgres:16-alpine。
- Auth：public.ecr.aws/supabase/gotrue:v2.199.0。
- REST：public.ecr.aws/supabase/postgrest:v14.18。
- 函数：public.ecr.aws/supabase/edge-runtime:v1.80.0。
- 管理端：http://localhost:5680，Python 本机运行；数据服务和函数运行在 Docker。

## 自动化集成测试

命令：`.venv/bin/pytest tests/test_integration.py -x -v`

结果：**6 passed in 6.97s**。

| 测试 | 结果与覆盖范围 |
| --- | --- |
| 平台和项目权限 | 两个组织、两个项目；项目级 viewer 仅可列出自己的项目；拒绝跨项目访问、密钥读取、SQL、跨组织成员列表；撤销令牌立即失效；拒绝跨来源管理写请求 |
| 认证、自动 API 与 RLS | 两个邮箱用户注册及密码登录；写入和读取私有行；其他用户看不到该行；禁止将行所有权转给其他用户；另一个项目拒绝此项目签发的 JWT；管理员能列出真实用户 |
| PostgreSQL 角色隔离 | 一个项目的数据库所有者不能连接另一项目数据库；SQL 工作台不能创建超级用户 |
| 备份恢复 | 创建加密快照；恢复前新增数据表；拒绝错误项目确认；恢复后保留原表和用户、移除快照之后的表；存在恢复前快照；备份文件不是明文 pg_dump |
| 函数 | 部署真实 TypeScript 函数；拒绝无令牌和伪造令牌；使用有效项目用户 JWT 调用并返回指定 JSON |
| CLI | 真实读取项目，输出可解析 JSON；无效令牌返回退出码 3 和结构化错误 |

其他检查：`npm run check`、`pip check`、`docker compose config --quiet` 通过。

## 浏览器实际入口

使用 ego-browser 在本机真实浏览器中完成：

1. 管理员令牌登录，进入组织和项目总览。
2. 进入 Fieldnotes 项目，创建 browser_notes 数据表，列表显示 RLS 开启。
3. 执行 SQL 并显示查询结果。
4. 点击创建备份，收到“加密备份已创建”。
5. 查看真实用户和 Google / GitHub / Apple 等登录配置入口。
6. 创建限定到一个项目的只读智能体令牌，确认凭据仅显示一次。
7. 检查总览，无页面横向溢出；保存并目视检查截图。

另行验证用户停用 / 重新启用接口成功。执行 `scripts.py down` 再执行 `scripts.py up` 后，两个项目、两个用户以及原有数据表仍存在，Dashboard 可重新读取数据。

截图：`docs/dashboard.png`。测试数据使用 example.com 邮箱，没有连接真实第三方账号。

## 容器部署检查

Compose 配置校验通过。管理端 Docker 镜像构建在拉取 python:3.13-slim 时失败：本机 Docker 配置的代理 127.0.0.1:7890 无法连接。因此，**尚未完成整个管理端容器的构建和启动验证**，没有将其标记为通过。

未修改全局 Docker 代理。现有数据服务使用本机已缓存镜像，不受此次基础镜像拉取失败影响。

## 资源观察

一次空闲采样：数据库约 80 MiB；Fieldnotes Auth 约 10 MiB；REST 约 15 MiB；hello 函数约 21 MiB。仅为两个项目环境下的瞬时观察，不代表并发容量、100 项目资源需求或生产 SLA。

## 尚未验证与未实现

- Google、GitHub、Apple 等真实第三方登录：需要用户自己的 OAuth 凭据与回调测试。
- SMTP 发信、邮箱验证邮件、密码找回邮件的实际投递。
- 100 个项目容量、持续负载、高可用、故障自动切换。
- 完整 Supabase SDK 兼容性。
- 非本机 VPS 上的 HTTPS 部署，以及管理端容器启动。
- 异机备份、自动备份调度、PITR。
- 用户停用后旧访问令牌即时失效：当前不保证，既有 JWT 可能继续有效到过期。
- 不可信租户运行代码的安全隔离：当前仅面向可信管理员与开发者。

源码已经附 MIT 许可证和上游组件 NOTICE；尚未发布到外部仓库。
