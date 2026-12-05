# 快速开始

目标：安装平台，打开 Dashboard，创建组织、项目和一张启用 RLS 的表。

## 1. 准备环境

需要 Docker Engine / Docker Desktop、Compose v2、Python 3.13 或 3.14、Node.js 22+、Git。先确认 `docker info` 能连接运行中的 Docker。Linux 用户需拥有 Docker 操作权限。

端口 5680 为管理端，56832 为 PostgreSQL，均默认只绑定本机。项目服务另外分配随机本机端口。当前全局资源名称固定，一台 Docker 主机只支持一套 HarborBase 安装。

```bash
git clone https://github.com/pandatalk8/harborbase.git
cd harborbase
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock
python3 scripts.py up
python3 scripts.py dev
```

首次创建项目时需要下载 Auth 和 REST 镜像；首次部署函数时需要 Edge Runtime 镜像。Docker 和 pip 都需能访问对应镜像源。当前已验证 macOS ARM64 的本机管理端模式；其他部署组合见[部署指南](deployment.md)。

## 2. 登录

打开 [http://localhost:5680](http://localhost:5680)。在本机读取 `.data/admin-token`，输入登录框。不要将令牌发到 Issue 或提交版本库。浏览器使用 8 小时有效的 HttpOnly 会话 Cookie。

`scripts.py up` 会在第一次运行时生成 `.env` 和 `.data`；以后保留原有配置与数据，不会重置密码。不要复制其他安装的 `.env` 覆盖已经初始化的数据卷。

## 3. 创建组织与项目

1. 点击「创建组织」，例如 `My Workspace`。
2. 点击「创建项目」，填写名称 `Notes` 和前端地址 `http://localhost:3000`。
3. 等待状态变为 `running`。每项目会创建一个数据库及 Auth / REST 服务。
4. 点击项目卡片进入「数据库」，创建表 `notes`。

表默认包含 `id`、`user_id`、`data`（JSON）、`created_at`。RLS 默认开启，普通应用用户只能操作自己的行。SQL 工作台直接执行的任意建表语句不会自动添加 RLS，必须自行设置权限。

## 4. 连接应用

在「连接信息」获取项目 URL 和 anon key。前端注册登录后，用返回的用户 access token 访问 `/rest/v1/notes`。不要将 service_role key 放入前端。

接着按[基础教程](tutorial.md)完成注册、登录、读写数据和函数调用。

## 5. 停止与重新启动

管理端所在终端按 Ctrl+C。另一个终端执行：

```bash
python3 scripts.py down
# 重新运行
python3 scripts.py up
python3 scripts.py dev
```

`down` 仅停止 HarborBase 数据库及带管理标签的项目服务；数据卷和快照保留。容器管理端需额外以 `docker compose stop dashboard` 停止。

## 常见问题

- Docker 连接失败：先启动 Docker，并检查 `docker info`。
- 端口被占用：用 `lsof -i :5680` / `lsof -i :56832` 检查；不要直接停止其他项目。
- pip / 镜像拉取失败：检查代理和镜像源；Docker 守护进程与终端可能使用不同代理。
- 项目 `error`：检查容器日志，解决配置问题后重启项目；创建过程尚无自动资源回收。
- 邮箱注册无法投递：默认不自动确认；本地教程可临时启用自动确认，正式应用需配置 SMTP。

不要执行 `docker compose down -v` 来排查普通问题，它会删除本平台数据库卷。
