# HarborBase contributor guide

Read README.md for architecture and local preview limitations. Use existing
Supabase Auth and PostgREST rather than writing password or OAuth protocols.
Keep control-plane members separate from application users. Never print
credentials or commit .env / .data. Scope credentials to projects where possible.

Run npm run check and real integration tests for changes to authorization,
provisioning, gateway or recovery. Integration tests create isolated resources
and retain them. Never stop or reset other workspace Docker projects.

Database restores must verify scope and checksum and preserve a before-restore
snapshot. SQL executes as a project owner, never the PostgreSQL superuser.
Document verification accurately; configured OAuth providers are not verified
until a real provider callback has been tested with supplied credentials.
