# 本地与 VPS 部署

## 已验证范围

macOS ARM64：本机 Python 管理端 + Docker 数据服务已验证。Compose 配置已校验；整套管理端 Docker 镜像构建曾被开发机 Docker 代理阻断，尚未完成容器管理端和真实 VPS 的端到端验证。以下步骤是当前实现提供的部署路径，不代表经过全部环境认证。

## 本机模式

按[快速开始](quickstart.md)安装。`scripts.py up` 生成配置并启动共享数据库；`dev` 启动单进程管理端。不要同时运行多个管理端进程或增加 Uvicorn workers：编排锁是进程内锁。

## Docker 管理端模式

先确保没有本机 `dev` 进程占用 5680：

```bash
python3 scripts.py init
docker compose --profile container up -d --build
docker compose --profile container ps
docker compose logs --tail 100 dashboard
```

Docker 主机必须能够拉取基础镜像和组件镜像。首次安装还需 Python 执行初始化。不要复用其他安装的 Docker 网络、容器名和端口。

| 配置 | 用途 |
| --- | --- |
| HB_DATABASE_PASSWORD | 首次数据库初始化及管理服务连接 |
| HB_DATA_DIR | Docker 主机上的绝对数据目录，必须与挂载路径一致 |
| HB_PUBLIC_URL | 浏览器与 OAuth 回调使用的外部根 URL，不带末尾斜线 |
| HB_CONTAINER | 由 Compose 为管理容器设为 1，切换内部服务地址 |
| HB_URL / HB_TOKEN | CLI 使用的管理端地址和令牌 |

`.env` 修改后按需重建管理容器，并重启项目服务；已有 PostgreSQL 数据卷不会因为修改环境变量自动更新数据库密码。

## VPS 入口

建议先用 SSH 转发进行私人试用，不直接开放管理端口：

```bash
ssh -L 5680:127.0.0.1:5680 YOUR_VPS
```

正式使用域名时，将 HB_PUBLIC_URL 设为 `https://backend.example.com`，用 HTTPS 反向代理转发到回环 5680。以下为 Caddy 示例，需自行安装 Caddy、配置 DNS 并开放 80 / 443：

```caddyfile
backend.example.com {
    reverse_proxy 127.0.0.1:5680
}
```

此示例假设 Caddy 运行在宿主机；如果它本身在容器中，127.0.0.1 不会指向宿主机，应改用同网络服务地址。启用 HTTPS 后管理端登录 Cookie 会带 Secure。

公网应用需要访问 `/p/*`；管理 Dashboard 和 `/api/*` 可在外围代理增加 IP 或私网访问控制。注意 `/api/session` 是管理端登录入口，应与管理 API 使用一致的入口策略。

## 持久化和权限

需要备份 PostgreSQL 数据卷、整个 HB_DATA_DIR 及 `.env`。管理容器挂载 Docker socket，拥有主机级容器控制权；只给可信管理员使用。函数代码容器不挂载 Docker socket。

不要将 56832、各项目随机端口或 Docker API 开放公网。当前共享网络与数据库资源隔离不等于不可信租户硬隔离，暂不用于公共后端托管服务。

## 升级与回退

升级前保留源码版本、数据卷、控制数据库和密钥的可恢复备份。在隔离环境验证新版本，再更新管理端与相关镜像。数据库或 Auth 迁移后，不能仅切换旧镜像就假定回退成功；需要验证对应数据恢复方案。

当前没有版本间自动迁移工具、集群滚动升级和零停机保证。
