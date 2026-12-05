# 运维手册

## 日常检查

```bash
python3 scripts.py status
node bin/hb.mjs doctor
node bin/hb.mjs projects list
node bin/hb.mjs audit
docker ps --filter label=harborbase.managed=true
```

`status` 主要显示 Compose 服务；项目服务由管理平台动态创建，使用 Docker 标签查询。项目 running 状态存于控制数据库，不是持续健康探测结果；需结合请求和日志判断。

## 启停

本机管理端以 `python3 scripts.py dev` 启动，Ctrl+C 停止。`scripts.py down` 停止受管项目服务及数据库，`up` 启动数据库、等待健康并启动已有受管容器。

容器管理端使用 `docker compose stop dashboard` 停止，使用 `docker compose --profile container up -d dashboard` 启动。先停管理端再做整机维护，避免停止数据库期间仍有写操作。

## 快照与恢复

```bash
node bin/hb.mjs backups create --project PROJECT_ID
node bin/hb.mjs backups list --project PROJECT_ID
node bin/hb.mjs backups restore --project PROJECT_ID --id BACKUP_ID --confirm PROJECT_ID
```

恢复需要 admin，创建快照需要 developer 或更高权限。恢复会短暂停止目标项目 API，并删除快照之后创建的数据库对象。系统先创建 before-restore 快照；恢复失败时在列表中找到该快照重试。若连当前数据库都无法备份，自动恢复过程不会继续，此时需人工排查。

快照只包含业务数据库和认证数据库对象。函数源码、提供商配置、组织、成员与审计不随快照回滚。旧 JWT 可能在过期前继续有效。备份文件在 `.data/backups` 中加密保存，依赖安装 encryption-key 解密。

## 整机迁移与灾难恢复

1. 停止写流量和管理操作，停止管理端。
2. 保存项目清单、镜像版本、源码版本及环境配置。
3. 在一致状态下备份 PostgreSQL 数据卷、HB_DATA_DIR、`.env`。SQLite 可在管理端停止后复制。
4. 将备份安全复制到另一主机，保留独立于原主机的副本与密钥保护策略。
5. 在隔离环境按相同名称恢复数据卷、数据目录和配置，检查绝对路径。
6. 重新创建各项目服务，验证登录、REST、函数和备份恢复，再切换 DNS / 入口。

完整主机迁移尚无自动工具。恢复数据卷并不会自动恢复 Docker 容器元数据；函数需要重新部署，项目服务可由平台重启接口重新创建。复制函数目录但不重新部署不足以启动函数。以上流程需根据自己的部署完成演练。

## 故障排查

| 现象 | 排查方向 |
| --- | --- |
| 管理 API 401 | 会话过期、令牌已撤销或过期；重新登录或创建新令牌 |
| 403 | 组织 / 项目范围与角色不足，不要通过增加超级权限绕过 |
| REST 表不可见 | 表是否在 public、是否授权、PostgREST schema cache 是否刷新 |
| 能登录但读不到行 | RLS 与 user_id 是否匹配；检查 JWT 是否属于当前项目 |
| 新项目 error | 查看 Auth / REST 日志、数据库角色与端口；创建失败可能保留部分资源 |
| 函数 401 / 502 | 项目 JWT 是否有效、容器是否启动、代码是否成功加载 |
| 镜像下载失败 | Docker 守护进程的代理、网络与 registry 访问 |
| OAuth 回调失败 | 精确回调地址、外部根 URL、提供商凭据与允许跳转地址 |

容器名格式：`harborbase-PROJECT_ID-auth`、`harborbase-PROJECT_ID-rest`、`harborbase-fn-PROJECT_ID-NAME`。

```bash
docker logs --tail 100 harborbase-PROJECT_ID-auth
docker logs --tail 100 harborbase-PROJECT_ID-rest
docker logs --tail 100 harborbase-fn-PROJECT_ID-hello
```

日志和 docker inspect 可能包含敏感信息，分享前脱敏。不要把整份 `.env`、令牌、镜像环境变量或数据库内容贴到公开 Issue。

## 当前没有自动完成的工作

定时和异机备份、保留策略、WAL / PITR、项目删除、残留资源回收、自动状态巡检、高可用及故障转移均需后续建设。不要使用 `docker compose down -v` 代替日常停机。
