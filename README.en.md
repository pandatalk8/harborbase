# HarborBase

[中文](README.md) · [Documentation](docs/README.md) · [Architecture](docs/architecture.md)

An open-source, self-hosted backend management plane for independent developers and AI coding agents. Manage organizations, projects, PostgreSQL databases, authentication, automatic REST APIs, TypeScript functions and encrypted database snapshots from one dashboard.

**Version 0.1.0: local preview.** HarborBase composes Supabase Auth, PostgREST and Supabase Edge Runtime. It is an independent project, not a fork of Supabase Studio or a fully compatible Supabase replacement.

![Dashboard](docs/dashboard.png)

## Quick start

Requires Docker with Compose v2, Python 3.13 or 3.14, Node.js 22+ and Git.

```bash
git clone https://github.com/pandatalk8/harborbase.git
cd harborbase
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock
python3 scripts.py up
python3 scripts.py dev
```

Open [localhost:5680](http://localhost:5680). Read the administrator credential from `.data/admin-token` locally and enter it in the dashboard. Keep `.env`, `.data` and access tokens private.

Create an organization, create a project, then create a table. The default table template enables RLS and restricts rows to the authenticated owner. Arbitrary SQL does not automatically enable RLS.

## Agent CLI

Create a scoped token in the dashboard and inject it into the agent's environment:

```bash
export HB_URL=http://localhost:5680
export HB_TOKEN=YOUR_SCOPED_TOKEN
node bin/hb.mjs schema
node bin/hb.mjs projects list --json
node bin/hb.mjs db tables --project PROJECT_ID
```

Commands return JSON and stable exit codes. Tokens have organization/project scopes, roles and expiration; they can be revoked. There is no MCP server in this version. API documentation is served at `/docs` and `/openapi.json`.

## Features and boundaries

- Shared PostgreSQL cluster with a database, login roles and JWT key per project.
- Project-level Supabase Auth, OAuth provider configuration and application-user management.
- PostgREST APIs and TypeScript functions in separate containers.
- Optional Supabase Storage and Realtime per project, with an optional Cloudflare R2 storage backend.
- Encrypted database snapshots and restore with an automatic pre-restore backup.
- Organization/project permissions, named agent tokens and an audit log.

Intended for trusted administrators and developers. The management service controls the Docker socket. Container resource limits are not an audited hostile-code sandbox. Function endpoints accept valid project JWTs, including anon tokens; sensitive functions must enforce user authorization.

OAuth logins require your provider credentials and callback verification. Apple client secrets require renewal. Capacity for 100 projects, production HA, full SDK compatibility, PITR and off-host scheduled backups are not verified or implemented. Database restore does not roll back provider settings or function code, or immediately revoke old JWTs.

The local Python management service and Docker data plane passed six real integration tests plus browser checks. The full management-container build was blocked by the development machine's Docker proxy; VPS deployment remains to be validated. See [verification](docs/verification.md).

For the latest 28-case SDK comparison and its tested boundaries, see the [compatibility report](docs/supabase-compatibility.md). To configure modern API keys, schemas, R2 or Realtime, see the [service guide](docs/supabase-services.md).

## Documentation

The detailed guides are currently in Chinese: [quick start](docs/quickstart.md), [application tutorial](docs/tutorial.md), [architecture](docs/architecture.md), [CLI](docs/cli.md), [deployment](docs/deployment.md), [operations](docs/operations.md). Contributions and translations are welcome.

Read [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) and [CHANGELOG.md](CHANGELOG.md) before contributing. Original code is MIT licensed; upstream services retain their own licenses, listed in [NOTICE](NOTICE).
