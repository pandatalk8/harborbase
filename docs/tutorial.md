# 基础教程：私有笔记与 TypeScript 函数

先完成[快速开始](quickstart.md)，创建 `notes` 表。下面使用原生 HTTP，避免依赖尚未全面验证的 SDK 兼容性。

## 1. 设置本地认证

Dashboard → 用户与认证 → 邮箱与回调设置。前端地址与允许的回调地址填 `http://localhost:3000`。仅在本地测试时开启「注册后直接确认邮箱」。正式应用关闭此选项并通过 CLI 配置 SMTP。

## 2. 注册和登录

从「数据库 → 连接信息」复制项目 URL 和 anon key。在浏览器开发者工具或前端模块运行以下代码，替换占位值。这里只使用测试邮箱和测试密码。

```javascript
const projectUrl = 'http://localhost:5680/p/YOUR_PROJECT_ID';
const anonKey = 'YOUR_ANON_KEY';
async function request(path, { method = 'GET', body, token = anonKey } = {}) {
  const response = await fetch(`${projectUrl}${path}`, {
    method,
    headers: {
      'Content-Type': 'application/json',
      apikey: anonKey,
      Authorization: `Bearer ${token}`,
      Prefer: 'return=representation',
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  const data = text ? JSON.parse(text) : null;
  if (!response.ok) throw new Error(JSON.stringify(data));
  return data;
}
await request('/auth/v1/signup', {
  method: 'POST',
  body: { email: 'demo@example.com', password: 'Local-demo-only-2026!' },
});
const session = await request('/auth/v1/token?grant_type=password', {
  method: 'POST',
  body: { email: 'demo@example.com', password: 'Local-demo-only-2026!' },
});
const accessToken = session.access_token;
```

真实应用还需处理 refresh token、过期会话和退出登录；本教程只展示最小数据流程，不将用户密码或访问令牌写入日志。

## 3. 写入与读取笔记

```javascript
const inserted = await request('/rest/v1/notes', {
  method: 'POST', token: accessToken,
  body: { data: { title: '第一条笔记', done: false } },
});
const notes = await request('/rest/v1/notes?order=created_at.desc', {
  token: accessToken,
});
console.log(notes);
await request(`/rest/v1/notes?id=eq.${inserted[0].id}`, {
  method: 'PATCH', token: accessToken,
  body: { data: { title: '第一条笔记', done: true } },
});
```

`user_id` 从 JWT 的用户 ID 自动填充。用另一个测试用户登录再读取，应该看不到第一个用户的笔记。不能通过修改 `user_id` 将笔记转给其他用户；策略同时包含 `USING` 和 `WITH CHECK`。

## 4. 配置 Google / GitHub / Apple

1. 在提供商后台创建自己的 OAuth 应用。
2. 在 HarborBase 的项目认证页复制完整 Callback URL。
3. 将该 URL 登记为提供商的回调地址。
4. 在项目内填写 Client ID、Secret 并启用。
5. 通过实际登录验证回调和用户创建结果。

```javascript
// 在前端发起跳转，而非 fetch 后手动处理提供商登录页面。
location.href = `${projectUrl}/auth/v1/authorize?provider=github&redirect_to=${encodeURIComponent('http://localhost:3000')}`;
```

回调接收与会话处理仍由前端实现；生产应用应使用适当的安全授权流程并限制回调地址。Apple 需要有效的客户端 JWT 作为 Secret，到期需更新。项目已有配置入口，不代表这些真实第三方登录都已完成验证。

## 5. 部署函数

在「边缘函数」部署 `hello`，或将以下内容保存为 `hello.ts` 后用 CLI 部署：

```typescript
Deno.serve((request) => {
  const name = new URL(request.url).searchParams.get('name') ?? 'world';
  return Response.json({ message: `Hello, ${name}!` });
});
```

```bash
node bin/hb.mjs functions deploy --project PROJECT_ID --name hello --file hello.ts
```

```javascript
const result = await request('/functions/v1/hello?name=HarborBase', {
  token: accessToken,
});
console.log(result);
```

函数在你的服务器运行，首次启动可能需要等待镜像下载。网关验证项目 JWT；这也允许有效 anon JWT，并不自动要求已登录用户。敏感函数还需自行检查用户身份和权限。

## 6. 创建并恢复快照

先在 Dashboard 创建备份，之后新增一张测试表；恢复旧快照时输入项目 ID。恢复完成后，新增表应消失，原先笔记和用户保留。仅对可以丢弃改动的测试项目练习。

系统先保留 `before-restore` 快照，但不会同时回滚函数源码、OAuth 配置或平台成员。详细操作见[运维手册](operations.md)。
