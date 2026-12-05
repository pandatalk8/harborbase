# CLI 与智能体协作

需要 Node.js 22+，不需要 npm install。所有命令从仓库根目录运行：

```bash
node bin/hb.mjs --help
node bin/hb.mjs schema
```

## 授权模型

在 Dashboard 的「成员与智能体」创建具名令牌，优先限制到单个项目并设置短有效期。令牌只展示一次；撤销后下次请求立即失效。viewer 适合只读检查，developer 可执行 SQL、部署函数和创建备份；admin 可查看密钥、管理用户、修改认证和恢复数据。组织级 admin 可管理成员，项目级 admin 不能扩大授权范围。

通过终端或智能体运行环境安全注入：

```bash
export HB_URL=http://localhost:5680
export HB_TOKEN=YOUR_SCOPED_TOKEN
node bin/hb.mjs projects list --json
```

不要把真实令牌写进仓库、共享提示词或操作日志。下面的 PROJECT_ID、ORG_ID 和 BACKUP_ID 均须替换为实际 ID。

## 常用命令

```bash
node bin/hb.mjs doctor
node bin/hb.mjs orgs list
node bin/hb.mjs orgs create --name Workspace
node bin/hb.mjs projects create --org ORG_ID --name Notes
node bin/hb.mjs projects keys --project PROJECT_ID
node bin/hb.mjs projects restart --project PROJECT_ID
node bin/hb.mjs db tables --project PROJECT_ID
node bin/hb.mjs db create-table --project PROJECT_ID --name notes
node bin/hb.mjs db query --project PROJECT_ID --file query.sql
node bin/hb.mjs auth get --project PROJECT_ID
node bin/hb.mjs auth configure --project PROJECT_ID --file auth.json
node bin/hb.mjs users list --project PROJECT_ID
node bin/hb.mjs users ban --project PROJECT_ID --user USER_ID
node bin/hb.mjs users unban --project PROJECT_ID --user USER_ID
node bin/hb.mjs members list --org ORG_ID
node bin/hb.mjs members create --org ORG_ID --name Codex --role developer --project PROJECT_ID --days 7
node bin/hb.mjs members revoke --org ORG_ID --id MEMBER_ID
node bin/hb.mjs functions list --project PROJECT_ID
node bin/hb.mjs functions deploy --project PROJECT_ID --name hello --file hello.ts
node bin/hb.mjs backups list --project PROJECT_ID
node bin/hb.mjs backups create --project PROJECT_ID
node bin/hb.mjs backups restore --project PROJECT_ID --id BACKUP_ID --confirm PROJECT_ID
node bin/hb.mjs audit
```

`orgs create` 仅平台 owner 可用。`doctor` 检查的是平台数据库与 Docker 状态；当前受限令牌也可调用，输出不限定单个项目健康。

## 输出约定

成功写 stdout：`{"ok":true,"data":...}`；错误写 stderr：`{"ok":false,"error":{"code":...,"message":...}}`。无论是否带 `--json`，输出均为 JSON。`schema` / `--help` 直接输出命令 schema，无 ok 包装。

| 退出码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 1 | 服务或其他错误 |
| 2 | 参数错误 |
| 3 | 未认证或令牌失效 |
| 4 | 权限不足 |
| 5 | 网络错误 |

SQL 和 TypeScript 通过文件传入，避免多行命令转义。恢复必须显式传入匹配的 `--confirm`；此参数是目标防误操作校验，并非自动取得用户批准。

## 智能体操作建议

先读取 schema、列出项目并确认目标 ID，再执行任务。写操作结束后查询状态或数据验证。创建项目和部署尚未提供幂等键；请求超时后先检查是否已经成功，避免盲目重试创建。恢复、SQL 删除和权限变更应遵守使用者的授权范围。

Codex 等能执行命令的智能体可直接使用 CLI，其他框架也可调用 `/api/*` HTTP 管理接口。当前没有专用 MCP server、设备授权或自动审批服务。
