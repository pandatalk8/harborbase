"""HarborBase control plane. Supabase Auth + PostgREST data plane."""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
import psycopg
from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from websockets.asyncio.client import connect as websocket_connect
from websockets.exceptions import ConnectionClosed, WebSocketException

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.getenv('HB_DATA_DIR', ROOT / '.data')).resolve()
DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
(DATA / 'backups').mkdir(exist_ok=True)
(DATA / 'functions').mkdir(exist_ok=True)
MASTER = (DATA / 'admin-token').read_text().strip()
CIPHER = Fernet((DATA / 'encryption-key').read_bytes().strip())
PUBLIC_URL = os.getenv('HB_PUBLIC_URL', 'http://localhost:5680').rstrip('/')
DB_PASSWORD = os.environ['HB_DATABASE_PASSWORD']
CONTAINER = os.getenv('HB_CONTAINER') == '1'
DB_HOST = 'harborbase-db' if CONTAINER else '127.0.0.1'
DB_PORT = 5432 if CONTAINER else 56832
IMAGES = {'auth': 'public.ecr.aws/supabase/gotrue:v2.199.0', 'rest': 'public.ecr.aws/supabase/postgrest:v14.18', 'edge': 'public.ecr.aws/supabase/edge-runtime:v1.80.0'}
IMAGES['storage'] = 'public.ecr.aws/supabase/storage-api:v1.103.0'
IMAGES['realtime'] = 'public.ecr.aws/supabase/realtime:v2.181.0'
STORAGE_LIMIT = 50 * 1024 * 1024
LOCK = threading.RLock()
app = FastAPI(title='HarborBase Management API', version='0.1.0')

@contextmanager
def store():
    with sqlite3.connect(DATA / 'control.db', timeout=30) as c:
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        yield c

with store() as c:
    c.executescript('''
    CREATE TABLE IF NOT EXISTS orgs(id TEXT PRIMARY KEY,name TEXT NOT NULL,created REAL);
    CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,org_id TEXT REFERENCES orgs(id),name TEXT NOT NULL,status TEXT,secret TEXT,created REAL);
    CREATE TABLE IF NOT EXISTS members(id TEXT PRIMARY KEY,org_id TEXT REFERENCES orgs(id),project_id TEXT REFERENCES projects(id),name TEXT,role TEXT,digest TEXT UNIQUE,created REAL,expires REAL);
    CREATE TABLE IF NOT EXISTS backups(id TEXT PRIMARY KEY,project_id TEXT REFERENCES projects(id),name TEXT,size INTEGER,sha256 TEXT,created REAL);
    CREATE TABLE IF NOT EXISTS functions(id TEXT PRIMARY KEY,project_id TEXT REFERENCES projects(id),name TEXT,port INTEGER,created REAL,UNIQUE(project_id,name));
    CREATE TABLE IF NOT EXISTS audit(id TEXT PRIMARY KEY,actor TEXT,org_id TEXT,project_id TEXT,action TEXT,created REAL);
    ''')
    function_columns = {row['name'] for row in c.execute('PRAGMA table_info(functions)')}
    if 'verify_jwt' not in function_columns:
        c.execute('ALTER TABLE functions ADD COLUMN verify_jwt INTEGER NOT NULL DEFAULT 1')
    if 'privileged' not in function_columns:
        c.execute('ALTER TABLE functions ADD COLUMN privileged INTEGER NOT NULL DEFAULT 0')
(DATA / 'control.db').chmod(0o600)

def one(query, args=()):
    with store() as c:
        row = c.execute(query, args).fetchone()
    return dict(row) if row else None

def many(query, args=()):
    with store() as c:
        return [dict(r) for r in c.execute(query, args).fetchall()]

def write(query, args=()):
    with store() as c:
        c.execute(query, args)

def seal(obj):
    return CIPHER.encrypt(json.dumps(obj).encode()).decode()

def config(project):
    return json.loads(CIPHER.decrypt(project['secret'].encode()))

def audit(actor, action, org=None, project=None):
    write('INSERT INTO audit VALUES(?,?,?,?,?,?)', (uuid.uuid4().hex, actor['id'], org, project, action, time.time()))

def actor(request):
    auth = request.headers.get('authorization', '')
    token = auth[7:] if auth.startswith('Bearer ') else ''
    if not token:
        session = request.cookies.get('hb_session')
        try:
            claims = jwt.decode(session, MASTER, algorithms=['HS256'], audience='harborbase-dashboard')
            if claims.get('sub') == 'root':
                return {'id': 'root', 'role': 'owner', 'org_id': None, 'project_id': None}
        except jwt.PyJWTError:
            pass
    elif hmac.compare_digest(token, MASTER):
        return {'id': 'root', 'role': 'owner', 'org_id': None, 'project_id': None}
    if token:
        member = one('SELECT * FROM members WHERE digest=?', (hashlib.sha256(token.encode()).hexdigest(),))
        if member and member['expires'] > time.time():
            return member
    raise HTTPException(401, 'Administrator session or scoped bearer token required')

def access(a, org_id, project_id=None, minimum='viewer'):
    if a['id'] == 'root':
        return
    rank = {'viewer': 0, 'developer': 1, 'admin': 2}
    if a['org_id'] != org_id or (a['project_id'] and a['project_id'] != project_id) or rank[a['role']] < rank[minimum]:
        raise HTTPException(403, 'Credential scope or role does not permit this action')

def project_for(request, pid, minimum='viewer'):
    a = actor(request)
    p = one('SELECT * FROM projects WHERE id=?', (pid,))
    if not p:
        raise HTTPException(404, 'Project not found')
    access(a, p['org_id'], pid, minimum)
    return a, p

def docker(*args, input=None, timeout=180, binary=False, env=None):
    r = subprocess.run(['docker', *args], input=input, capture_output=True, timeout=timeout, env=env)
    if r.returncode:
        # Never return raw docker output: it may contain service credentials.
        raise RuntimeError('Container operation failed; inspect project health and local Docker logs')
    return r.stdout if binary else r.stdout.decode().strip()

def pg(query, *, db='postgres', user='postgres', password=None, params=None):
    with psycopg.connect(host=DB_HOST, port=DB_PORT, user=user, password=password or DB_PASSWORD, dbname=db, connect_timeout=10, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout='15s'")
            cur.execute(query, params, prepare=False)
            if cur.description:
                return {'columns': [col.name for col in cur.description], 'rows': [[str(v) if v is not None else None for v in row] for row in cur.fetchmany(500)], 'count': cur.rowcount}
            return {'columns': [], 'rows': [], 'count': cur.rowcount}

def dbname(pid):
    return 'hb_' + pid

def container_name(pid, kind):
    return f'harborbase-{pid}-{kind}'

def run_service(name, image, env, port, command=(), mount=None, volume=None):
    existing = subprocess.run(['docker', 'inspect', name], capture_output=True)
    if existing.returncode == 0:
        docker('rm', '-f', name)
    args = ['run', '-d', '--name', name, '--label', 'harborbase.managed=true', '--network', 'harborbase', '--restart', 'unless-stopped', '--memory', '256m', '--cpus', '1', '--pids-limit', '128', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '-p', f'127.0.0.1::{port}']
    for key in env:
        args.extend(['-e', key])
    if mount:
        args.extend(['-v', f'{mount}:/function:ro'])
    if volume:
        args.extend(['-v', volume])
    docker(*args, image, *command, env=os.environ | env)

def endpoint(name, port):
    if CONTAINER:
        return f'http://{name}:{port}'
    info = json.loads(docker('inspect', name))[0]
    mapped = info['NetworkSettings']['Ports'].get(f'{port}/tcp')
    if not mapped:
        raise RuntimeError('Service port unavailable')
    return 'http://127.0.0.1:' + mapped[0]['HostPort']

def start_rest(pid, cfg):
    db = dbname(pid)
    run_service(container_name(pid, 'rest'), IMAGES['rest'], {
        'PGRST_DB_URI': f"postgres://{db}_api:{cfg['api_password']}@harborbase-db:5432/{db}",
        'PGRST_DB_SCHEMAS': ','.join(cfg.get('rest_schemas', ['public'])),
        'PGRST_DB_ANON_ROLE': 'anon',
        'PGRST_JWT_SECRET': cfg['jwt_secret'],
        'PGRST_DB_POOL': '3',
        'PGRST_DB_MAX_ROWS': '1000',
    }, 3000)

def start_auth(pid, cfg):
    db = dbname(pid)
    env = {'GOTRUE_API_HOST': '0.0.0.0', 'GOTRUE_API_PORT': '9999', 'API_EXTERNAL_URL': f'{PUBLIC_URL}/p/{pid}/auth/v1', 'GOTRUE_DB_DRIVER': 'postgres', 'GOTRUE_DB_DATABASE_URL': f"postgres://{db}_auth:{cfg['auth_password']}@harborbase-db:5432/{db}", 'GOTRUE_SITE_URL': cfg['site_url'], 'GOTRUE_URI_ALLOW_LIST': cfg['redirect_urls'], 'GOTRUE_JWT_SECRET': cfg['jwt_secret'], 'GOTRUE_JWT_AUD': 'authenticated', 'GOTRUE_JWT_DEFAULT_GROUP_NAME': 'authenticated', 'GOTRUE_JWT_ADMIN_ROLES': 'service_role', 'GOTRUE_JWT_EXP': '3600', 'GOTRUE_DB_MAX_POOL_SIZE': '3', 'GOTRUE_DB_MAX_IDLE_POOL_SIZE': '1', 'GOTRUE_EXTERNAL_EMAIL_ENABLED': 'true', 'GOTRUE_MAILER_AUTOCONFIRM': str(cfg['email_autoconfirm']).lower(), 'GOTRUE_LOG_LEVEL': 'warn'}
    for provider, settings in cfg.get('providers', {}).items():
        prefix = 'GOTRUE_EXTERNAL_' + provider.upper() + '_'
        env[prefix + 'ENABLED'] = str(settings.get('enabled', False)).lower()
        env[prefix + 'CLIENT_ID'] = settings.get('client_id', '')
        env[prefix + 'SECRET'] = settings.get('secret', '')
        env[prefix + 'REDIRECT_URI'] = f'{PUBLIC_URL}/p/{pid}/auth/v1/callback'
    if cfg.get('smtp'):
        for k, v in cfg['smtp'].items():
            env['GOTRUE_SMTP_' + k.upper()] = str(v)
    auth_url = f'{PUBLIC_URL}/p/{pid}/auth/v1'
    env['GOTRUE_JWT_ISSUER'] = auth_url
    for operation in ('INVITE', 'CONFIRMATION', 'RECOVERY', 'EMAIL_CHANGE'):
        env['GOTRUE_MAILER_URLPATHS_' + operation] = auth_url + '/verify'
    run_service(container_name(pid, 'auth'), IMAGES['auth'], env, 9999)

def wait_http(service, port, path):
    for _ in range(40):
        try:
            with httpx.Client(timeout=2, trust_env=False) as client:
                if client.get(endpoint(service, port) + path).status_code == 200:
                    return
        except (httpx.HTTPError, RuntimeError):
            pass
        time.sleep(.5)
    raise RuntimeError(f'{service} did not become healthy')

def start_project(p):
    cfg, pid = config(p), p['id']
    start_auth(pid, cfg)
    start_rest(pid, cfg)
    wait_http(container_name(pid, 'auth'), 9999, '/health')
    wait_http(container_name(pid, 'rest'), 3000, '/')
    if cfg.get('storage'):
        start_storage(pid, cfg)
    if cfg.get('realtime'):
        start_realtime(pid, cfg)
    write('UPDATE projects SET status=? WHERE id=?', ('running', pid))

def start_storage(pid, cfg):
    db = dbname(pid)
    role = db + '_storage'
    settings = cfg['storage']
    password = settings['password']
    if not pg('SELECT 1 FROM pg_roles WHERE rolname=%s', params=(role,))['rows']:
        pg(f"CREATE ROLE {role} LOGIN NOINHERIT PASSWORD '{password}'")
        pg(f'GRANT anon, authenticated, service_role TO {role}')
        pg(f'GRANT {db}_owner TO {role} WITH INHERIT TRUE, SET FALSE')
    pg(f'GRANT CONNECT ON DATABASE {db} TO {role}')
    pg(f'CREATE SCHEMA IF NOT EXISTS storage AUTHORIZATION {role}', db=db)
    pg(f'GRANT USAGE, CREATE ON SCHEMA storage TO {db}_owner', db=db)
    env = {
        'DATABASE_URL': f'postgres://{role}:{password}@harborbase-db:5432/{db}',
        'DB_INSTALL_ROLES': 'false',
        'AUTH_JWT_SECRET': cfg['jwt_secret'],
        'ANON_KEY': project_jwt(cfg, 'anon'),
        'SERVICE_KEY': project_jwt(cfg, 'service_role'),
        'STORAGE_PUBLIC_URL': f'{PUBLIC_URL}/p/{pid}',
        'REQUEST_ALLOW_X_FORWARDED_PATH': 'true',
        'TENANT_ID': pid,
        'FILE_SIZE_LIMIT': str(STORAGE_LIMIT),
        'UPLOAD_FILE_SIZE_LIMIT': str(STORAGE_LIMIT),
        'UPLOAD_FILE_SIZE_LIMIT_STANDARD': str(STORAGE_LIMIT),
        'STORAGE_FILE_BACKEND_PATH': '/var/lib/storage',
        'STORAGE_BACKEND': 'file',
        'STORAGE_S3_BUCKET': 'objects',
        'STORAGE_S3_REGION': 'local',
    }
    if settings['backend'] == 'r2':
        env.update({
            'STORAGE_BACKEND': 's3',
            'STORAGE_S3_BUCKET': settings['bucket'],
            'STORAGE_S3_REGION': 'auto',
            'STORAGE_S3_ENDPOINT': f"https://{settings['account_id']}.r2.cloudflarestorage.com",
            'STORAGE_S3_FORCE_PATH_STYLE': 'true',
            'STORAGE_S3_REQUEST_CHECKSUM_CALCULATION': 'WHEN_REQUIRED',
            'STORAGE_S3_RESPONSE_CHECKSUM_VALIDATION': 'WHEN_REQUIRED',
            'TUS_ALLOW_S3_TAGS': 'false',
            'AWS_ACCESS_KEY_ID': settings['access_key_id'],
            'AWS_SECRET_ACCESS_KEY': settings['secret_access_key'],
        })
    name = container_name(pid, 'storage')
    run_service(name, IMAGES['storage'], env, 5000, volume=f'{name}:/var/lib/storage')
    wait_http(name, 5000, '/status')
    pg(f'''
        GRANT USAGE ON SCHEMA storage TO anon, authenticated, service_role;
        ALTER TABLE storage.objects OWNER TO {db}_owner;
        ALTER TABLE storage.buckets OWNER TO {db}_owner;
        GRANT ALL ON storage.objects, storage.buckets TO service_role;
        GRANT SELECT, INSERT, UPDATE, DELETE ON storage.objects, storage.buckets TO anon, authenticated;
        ALTER TABLE storage.objects ENABLE ROW LEVEL SECURITY;
        ALTER TABLE storage.buckets ENABLE ROW LEVEL SECURITY;
    ''', db=db)

def start_realtime(pid, cfg):
    if pg('SHOW wal_level')['rows'] != [['logical']]:
        raise RuntimeError('Realtime needs a PostgreSQL server configured with wal_level=logical')
    # Check the output plugin without allocating a replication slot.
    try:
        docker('exec', 'harborbase-db', 'sh', '-c', 'test -f "$(pg_config --pkglibdir)/wal2json.so"')
    except RuntimeError as exc:
        raise RuntimeError('Realtime requires wal2json in the HarborBase PostgreSQL image') from exc
    db = dbname(pid)
    role = db + '_realtime'
    settings = cfg['realtime']
    for upstream_role in ('supabase_realtime_admin', 'supabase_admin', 'dashboard_user'):
        if not pg('SELECT 1 FROM pg_roles WHERE rolname=%s', params=(upstream_role,))['rows']:
            pg(f'CREATE ROLE {upstream_role} NOLOGIN NOINHERIT')
    if not pg('SELECT 1 FROM pg_roles WHERE rolname=%s', params=(role,))['rows']:
        pg(f"CREATE ROLE {role} LOGIN REPLICATION NOINHERIT PASSWORD '{settings['password']}'")
        pg(f'GRANT anon, authenticated, service_role TO {role}')
        pg(f'GRANT {db}_owner TO {role} WITH INHERIT TRUE, SET FALSE')
    pg(f'GRANT CONNECT, CREATE ON DATABASE {db} TO {role}')
    pg(f'GRANT SET ON PARAMETER log_min_messages TO {role}')
    pg(f'GRANT supabase_admin TO {role} WITH INHERIT TRUE, SET FALSE')
    pg(f'GRANT supabase_realtime_admin TO {role} WITH INHERIT TRUE, SET TRUE')
    pg(f'CREATE SCHEMA IF NOT EXISTS _realtime AUTHORIZATION {role}; '
       f'CREATE SCHEMA IF NOT EXISTS realtime AUTHORIZATION {role}', db=db)
    if not pg("SELECT 1 FROM pg_publication WHERE pubname='supabase_realtime'", db=db)['rows']:
        pg(f'CREATE PUBLICATION supabase_realtime; ALTER PUBLICATION supabase_realtime OWNER TO {db}_owner', db=db)
    # This extension is shipped with PostgreSQL. Realtime uses it in its tenant migrations.
    pg('CREATE EXTENSION IF NOT EXISTS pgcrypto', db=db)
    management_secret = hmac.digest(settings['secret_key_base'].encode(), b'harborbase-realtime-management', 'sha256').hex()
    env = {
        'PORT': '4000', 'DB_HOST': 'harborbase-db', 'DB_PORT': '5432', 'DB_NAME': db,
        'DB_USER': role, 'DB_PASSWORD': settings['password'],
        'DB_AFTER_CONNECT_QUERY': 'SET search_path TO _realtime',
        'DB_ENC_KEY': settings['db_enc_key'], 'SECRET_KEY_BASE': settings['secret_key_base'],
        'API_JWT_SECRET': management_secret, 'METRICS_JWT_SECRET': management_secret,
        'SEED_SELF_HOST': 'false', 'RUN_JANITOR': 'true', 'APP_NAME': 'realtime',
        'SLOT_NAME_SUFFIX': pid,
        'CLUSTER_STRATEGIES': '', 'GEN_RPC_SOCKET_IP': '127.0.0.1',
        'ERL_AFLAGS': '-proto_dist inet_tcp +S 2:2 +SDio 2',
        'RELEASE_COOKIE': settings['cookie'],
        'DB_POOL_SIZE': '3', 'NUM_ACCEPTORS': '10',
    }
    name = container_name(pid, 'realtime')
    run_service(name, IMAGES['realtime'], env, 4000)
    wait_http(name, 4000, '/healthcheck')
    # The upstream admin endpoints validate their signing key without enforcing an app role.
    # Register the tenant separately so project JWTs cannot authenticate to those endpoints.
    credential = jwt.encode({'role': 'admin', 'exp': int(time.time()) + 60}, management_secret, algorithm='HS256')
    # A pinned upstream migration grants the NOLOGIN owner role to postgres.
    # Remove the dependent bootstrap grant and the delegation right afterwards.
    pg(f'GRANT supabase_realtime_admin TO {role} WITH ADMIN TRUE')
    try:
        with httpx.Client(timeout=30, trust_env=False) as client:
            response = client.put(endpoint(name, 4000) + '/api/tenants/realtime-dev',
                                  headers={'Authorization': 'Bearer ' + credential}, json={'tenant': {
                'jwt_secret': cfg['jwt_secret'],
                'extensions': [{'type': 'postgres_cdc_rls', 'settings': {
                    'db_name': db, 'db_host': 'harborbase-db', 'db_port': '5432', 'db_user': role,
                    'db_password': settings['password'], 'region': 'us-east-1', 'poll_interval_ms': 100,
                    'poll_max_record_bytes': 1048576, 'ssl_enforced': False,
                }}],
            }})
    except httpx.HTTPError as exc:
        raise RuntimeError('Realtime tenant configuration request failed') from exc
    finally:
        pg(f'REVOKE ADMIN OPTION FOR supabase_realtime_admin FROM {role} CASCADE')
    if response.status_code not in {200, 201}:
        raise RuntimeError(f'Realtime tenant configuration failed (HTTP {response.status_code})')
    # The self-host seed normally prepares this window before clients connect.
    # With separate management credentials, initialize it after tenant migrations.
    pg("""
        SET TIME ZONE 'UTC';
        DO $$
        DECLARE
            partition_day date;
            partition_name text;
        BEGIN
            FOR day_offset IN -1..3 LOOP
                partition_day := CURRENT_DATE + day_offset;
                partition_name := 'messages_' || to_char(partition_day, 'YYYY_MM_DD');
                IF to_regclass(format('realtime.%I', partition_name)) IS NULL THEN
                    EXECUTE format(
                        'CREATE TABLE IF NOT EXISTS realtime.%I PARTITION OF realtime.messages '
                        'FOR VALUES FROM (%L) TO (%L)',
                        partition_name, partition_day, partition_day + 1
                    );
                    EXECUTE format('ALTER TABLE realtime.%I OWNER TO supabase_realtime_admin', partition_name);
                END IF;
            END LOOP;
        END
        $$;
    """, db=db)

def provision(p):
    cfg, db = config(p), dbname(p['id'])
    for role, suffix in [('anon', 'NOLOGIN'), ('authenticated', 'NOLOGIN'), ('service_role', 'NOLOGIN BYPASSRLS')]:
        if not pg('SELECT 1 FROM pg_roles WHERE rolname=%s', params=(role,))['rows']:
            pg(f'CREATE ROLE {role} {suffix}')
    for kind, password in [('owner', cfg['owner_password']), ('auth', cfg['auth_password']), ('api', cfg['api_password'])]:
        pg(f"CREATE ROLE {db}_{kind} LOGIN PASSWORD '{password}'")
    pg(f'ALTER ROLE {db}_auth SET search_path TO auth, public')
    pg(f'GRANT anon, authenticated, service_role TO {db}_api')
    pg(f'CREATE DATABASE {db} OWNER {db}_owner')
    pg(f'REVOKE CONNECT ON DATABASE {db} FROM PUBLIC')
    pg(f'GRANT CONNECT ON DATABASE {db} TO {db}_owner, {db}_auth, {db}_api')
    pg(f'''
    REVOKE CREATE ON SCHEMA public FROM PUBLIC;
    ALTER SCHEMA public OWNER TO {db}_owner;
    CREATE SCHEMA auth AUTHORIZATION {db}_auth;
    GRANT USAGE ON SCHEMA public TO anon, authenticated, service_role, {db}_auth;
    CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS $$
      SELECT nullif(current_setting('request.jwt.claims',true)::json->>'sub','')::uuid
    $$;
    ALTER FUNCTION auth.uid() OWNER TO {db}_auth;
    GRANT USAGE ON SCHEMA auth TO anon, authenticated, service_role, {db}_owner;
    GRANT EXECUTE ON FUNCTION auth.uid() TO anon, authenticated, service_role, {db}_owner;
    ''', db=db)
    start_project(p)

def view_project(p):
    return {k: v for k, v in p.items() if k != 'secret'} | {'url': f"{PUBLIC_URL}/p/{p['id']}"}

@app.middleware('http')
async def guard(request, call_next):
    if request.url.path.startswith('/api/') and request.method not in ['GET', 'HEAD', 'OPTIONS']:
        origin = request.headers.get('origin')
        if origin and origin != PUBLIC_URL and origin != str(request.base_url).rstrip('/'):
            return JSONResponse({'detail': 'Cross-origin management request denied'}, 403)
    path = request.url.path
    limit = STORAGE_LIMIT + 1024 * 1024 if re.match(r'^/p/[^/]+/storage/v1/', path) else 2_000_000
    if int(request.headers.get('content-length', '0')) > limit:
        return JSONResponse({'detail': 'Request too large'}, 413)
    response = await call_next(request)
    if request.url.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['X-Frame-Options'] = 'DENY'
    return response

@app.exception_handler(RuntimeError)
async def runtime_error(request, exc):
    return JSONResponse({'detail': str(exc)}, 503)

@app.exception_handler(psycopg.Error)
async def sql_error(request, exc):
    return JSONResponse({'detail': exc.diag.message_primary or 'Database operation failed'}, 400)

class Login(BaseModel):
    token: str

@app.post('/api/session')
def login(body: Login):
    if not hmac.compare_digest(body.token, MASTER):
        raise HTTPException(401, 'Invalid administrator credential')
    response = JSONResponse({'ok': True})
    session = jwt.encode({'sub': 'root', 'aud': 'harborbase-dashboard', 'exp': int(time.time()) + 28800}, MASTER, algorithm='HS256')
    response.set_cookie('hb_session', session, httponly=True, secure=PUBLIC_URL.startswith('https:'), samesite='strict', max_age=28800)
    return response

@app.delete('/api/session')
def logout():
    r = JSONResponse({'ok': True})
    r.delete_cookie('hb_session')
    return r

@app.get('/api/me')
def me(request: Request):
    a = actor(request)
    return {k: a.get(k) for k in ['id', 'name', 'role', 'org_id', 'project_id']}

@app.get('/api/health')
def health(request: Request):
    actor(request)
    return {'database': bool(pg('SELECT 1')['rows']), 'docker': docker('version', '--format', '{{.Server.Version}}'), 'version': '0.1.0', 'mode': 'local-preview'}

class Named(BaseModel):
    name: str = Field(min_length=1, max_length=80)

@app.get('/api/orgs')
def orgs(request: Request):
    a = actor(request)
    return many('SELECT * FROM orgs ORDER BY created') if a['id'] == 'root' else many('SELECT * FROM orgs WHERE id=?', (a['org_id'],))

@app.post('/api/orgs', status_code=201)
def create_org(request: Request, body: Named):
    a = actor(request)
    if a['id'] != 'root':
        raise HTTPException(403, 'Only platform owner can create organizations')
    oid = uuid.uuid4().hex[:12]
    write('INSERT INTO orgs VALUES(?,?,?)', (oid, body.name, time.time()))
    audit(a, 'organization.create', oid)
    return one('SELECT * FROM orgs WHERE id=?', (oid,))

@app.get('/api/projects')
def projects(request: Request):
    a = actor(request)
    rows = many('SELECT * FROM projects ORDER BY created DESC')
    return [view_project(p) for p in rows if a['id'] == 'root' or (a['org_id'] == p['org_id'] and (not a['project_id'] or a['project_id'] == p['id']))]

class NewProject(Named):
    org_id: str
    site_url: str = 'http://localhost:3000'

@app.post('/api/projects', status_code=201)
def create_project(request: Request, body: NewProject):
    a = actor(request)
    access(a, body.org_id, minimum='admin')
    if not one('SELECT id FROM orgs WHERE id=?', (body.org_id,)):
        raise HTTPException(404, 'Organization not found')
    pid = uuid.uuid4().hex[:12]
    cfg = {k: secrets.token_hex(24) for k in ['jwt_secret', 'owner_password', 'auth_password', 'api_password']}
    cfg.update(site_url=body.site_url, redirect_urls=body.site_url, email_autoconfirm=False, providers={}, smtp={})
    p = dict(id=pid, org_id=body.org_id, name=body.name, status='provisioning', secret=seal(cfg), created=time.time())
    with LOCK:
        write('INSERT INTO projects VALUES(:id,:org_id,:name,:status,:secret,:created)', p)
        try:
            provision(p)
        except Exception:
            write('UPDATE projects SET status=? WHERE id=?', ('error', pid))
            raise
    audit(a, 'project.create', p['org_id'], pid)
    return view_project(one('SELECT * FROM projects WHERE id=?', (pid,)))

@app.get('/api/projects/{pid}')
def get_project(request: Request, pid: str):
    _, p = project_for(request, pid)
    return view_project(p)

@app.post('/api/projects/{pid}/restart')
def restart(request: Request, pid: str):
    a, p = project_for(request, pid, 'admin')
    with LOCK:
        start_project(p)
    audit(a, 'project.restart', p['org_id'], pid)
    return {'ok': True}

@app.get('/api/projects/{pid}/keys')
def keys(request: Request, pid: str):
    a, p = project_for(request, pid, 'admin')
    cfg = config(p)
    audit(a, 'project.keys.read', p['org_id'], pid)
    return {
        'url': f'{PUBLIC_URL}/p/{pid}',
        'anon_key': project_jwt(cfg, 'anon'), 'service_role_key': project_jwt(cfg, 'service_role'),
        'publishable_key': project_api_key(pid, cfg, 'publishable'),
        'secret_key': project_api_key(pid, cfg, 'secret'),
        'warning': 'Secret and service_role keys bypass RLS; server use only',
    }

def project_jwt(cfg, role, lifetime=31536000):
    now = int(time.time())
    return jwt.encode({'role': role, 'iss': 'harborbase', 'iat': now, 'exp': now + lifetime}, cfg['jwt_secret'], algorithm='HS256')

def project_api_key(pid, cfg, kind):
    generation = cfg.get(f'{kind}_key_generation', '')
    digest = hmac.digest(MASTER.encode(), f'harborbase:project-api:{pid}:{kind}:{generation}'.encode(), 'sha256')
    return f'sb_{kind}_{base64.urlsafe_b64encode(digest).decode().rstrip("=")}'

@app.post('/api/projects/{pid}/keys/rotate/{kind}')
def rotate_api_key(request: Request, pid: str, kind: str):
    a, p = project_for(request, pid, 'admin')
    if kind not in {'publishable', 'secret'}:
        raise HTTPException(404, 'Unknown API key type')
    with LOCK:
        cfg = config(one('SELECT * FROM projects WHERE id=?', (pid,)))
        cfg[f'{kind}_key_generation'] = secrets.token_urlsafe(32)
        write('UPDATE projects SET secret=? WHERE id=?', (seal(cfg), pid))
    audit(a, f'project.keys.rotate.{kind}', p['org_id'], pid)
    return {f'{kind}_key': project_api_key(pid, cfg, kind)}

class RestSettings(BaseModel):
    schemas: list[str] = Field(min_length=1, max_length=32)

@app.get('/api/projects/{pid}/rest')
def rest_settings(request: Request, pid: str):
    _, p = project_for(request, pid)
    return {'schemas': config(p).get('rest_schemas', ['public'])}

@app.put('/api/projects/{pid}/rest')
def update_rest_settings(request: Request, pid: str, body: RestSettings):
    a, p = project_for(request, pid, 'admin')
    if len(set(body.schemas)) != len(body.schemas) or any(
        not re.fullmatch('[a-z_][a-z0-9_]{0,62}', schema) for schema in body.schemas
    ):
        raise HTTPException(422, 'Use unique lowercase schema identifiers')
    db = dbname(pid)
    with LOCK:
        cfg = config(one('SELECT * FROM projects WHERE id=?', (pid,)))
        owned = pg('SELECT nspname FROM pg_namespace WHERE nspowner = (SELECT oid FROM pg_roles WHERE rolname = %s)',
                   db=db, params=(db + '_owner',))
        reserved = {'auth', 'storage', 'realtime', '_realtime', 'information_schema'}
        if set(body.schemas) & reserved or not set(body.schemas).issubset({row[0] for row in owned['rows']}):
            raise HTTPException(422, 'Only schemas owned by this project can be exposed')
        updated = cfg | {'rest_schemas': body.schemas}
        try:
            start_rest(pid, updated)
            wait_http(container_name(pid, 'rest'), 3000, '/')
        except RuntimeError:
            start_rest(pid, cfg)
            raise
        write('UPDATE projects SET secret=? WHERE id=?', (seal(updated), pid))
    audit(a, 'rest.configure', p['org_id'], pid)
    return {'schemas': body.schemas}

class StorageSettings(BaseModel):
    backend: str = Field(pattern='^(file|r2)$')
    account_id: str | None = Field(default=None, pattern='^[a-f0-9]{32}$')
    bucket: str | None = Field(default=None, pattern='^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$')
    access_key_id: str | None = Field(default=None, min_length=1, max_length=256)
    secret_access_key: str | None = Field(default=None, min_length=1, max_length=256)

@app.get('/api/projects/{pid}/storage')
def storage_settings(request: Request, pid: str):
    _, p = project_for(request, pid, 'admin')
    storage = config(p).get('storage', {})
    return {'backend': storage.get('backend'), 'bucket': storage.get('bucket'), 'url': f'{PUBLIC_URL}/p/{pid}/storage/v1'}

@app.put('/api/projects/{pid}/storage')
def update_storage_settings(request: Request, pid: str, body: StorageSettings):
    a, p = project_for(request, pid, 'admin')
    with LOCK:
        cfg = config(one('SELECT * FROM projects WHERE id=?', (pid,)))
        previous = cfg.get('storage')
        settings = body.model_dump(exclude_none=True)
        if body.backend == 'r2' and not all(settings.get(k) for k in ('account_id', 'bucket', 'access_key_id', 'secret_access_key')):
            raise HTTPException(422, 'R2 needs an account ID, bucket and bucket-scoped S3 credentials')
        if previous and any(previous.get(key) != settings.get(key) for key in ('backend', 'account_id', 'bucket')):
            if pg('SELECT 1 FROM storage.objects LIMIT 1', db=dbname(pid))['rows']:
                raise HTTPException(409, 'Move existing file data before changing the storage destination')
        settings['password'] = previous['password'] if previous else secrets.token_hex(24)
        updated = cfg | {'storage': settings}
        # Reuse database-role credentials if an earlier first attempt left the role in place.
        if not previous:
            role = dbname(pid) + '_storage'
            if pg('SELECT 1 FROM pg_roles WHERE rolname=%s', params=(role,))['rows']:
                pg(f"ALTER ROLE {role} PASSWORD '{settings['password']}'")
        try:
            start_storage(pid, updated)
        except (RuntimeError, psycopg.Error):
            if previous:
                start_storage(pid, cfg)
            raise
        write('UPDATE projects SET secret=? WHERE id=?', (seal(updated), pid))
    audit(a, 'storage.configure', p['org_id'], pid)
    return storage_settings(request, pid)

@app.get('/api/projects/{pid}/realtime')
def realtime_settings(request: Request, pid: str):
    _, p = project_for(request, pid)
    return {'enabled': bool(config(p).get('realtime')), 'url': f'{PUBLIC_URL}/p/{pid}/realtime/v1'}

@app.put('/api/projects/{pid}/realtime')
def enable_realtime(request: Request, pid: str):
    a, p = project_for(request, pid, 'admin')
    with LOCK:
        cfg = config(one('SELECT * FROM projects WHERE id=?', (pid,)))
        if not cfg.get('realtime'):
            settings = {'password': secrets.token_hex(24), 'db_enc_key': secrets.token_hex(8),
                        'secret_key_base': secrets.token_hex(48), 'cookie': secrets.token_hex(28)}
            role = dbname(pid) + '_realtime'
            if pg('SELECT 1 FROM pg_roles WHERE rolname=%s', params=(role,))['rows']:
                # Keep the pending keys for any migrations that succeeded before a failed startup.
                if not cfg.get('realtime_pending'):
                    raise RuntimeError('Realtime database role exists without recoverable configuration')
                settings = cfg['realtime_pending']
            cfg['realtime_pending'] = settings
            write('UPDATE projects SET secret=? WHERE id=?', (seal(cfg), pid))
            start_realtime(pid, cfg | {'realtime': settings})
            cfg['realtime'] = cfg.pop('realtime_pending')
            write('UPDATE projects SET secret=? WHERE id=?', (seal(cfg), pid))
    audit(a, 'realtime.enable', p['org_id'], pid)
    return realtime_settings(request, pid)

class Query(BaseModel):
    sql: str = Field(min_length=1, max_length=50000)

@app.post('/api/projects/{pid}/sql')
def query(request: Request, pid: str, body: Query):
    a, p = project_for(request, pid, 'developer')
    cfg, db = config(p), dbname(pid)
    # Dedicated project owner is never a superuser and cannot access other databases.
    result = pg(body.sql, db=db, user=db + '_owner', password=cfg['owner_password'])
    pg("NOTIFY pgrst, 'reload schema'", db=db)
    audit(a, 'database.sql', p['org_id'], pid)
    return result

@app.get('/api/projects/{pid}/tables')
def tables(request: Request, pid: str):
    _, p = project_for(request, pid)
    cfg, db = config(p), dbname(pid)
    return pg("SELECT c.relname AS name, c.relrowsecurity AS rls, pg_size_pretty(pg_total_relation_size(c.oid)) AS size FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind='r' ORDER BY c.relname", db=db, user=db + '_owner', password=cfg['owner_password'])

class Table(Named):
    pass

@app.post('/api/projects/{pid}/tables', status_code=201)
def create_table(request: Request, pid: str, body: Table):
    if not re.fullmatch('[a-z][a-z0-9_]{0,47}', body.name):
        raise HTTPException(422, 'Use a lowercase SQL identifier')
    sql = f'''CREATE TABLE public.{body.name}(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL DEFAULT auth.uid(), data jsonb NOT NULL DEFAULT '{{}}', created_at timestamptz NOT NULL DEFAULT now());
    ALTER TABLE public.{body.name} ENABLE ROW LEVEL SECURITY;
    CREATE POLICY own_rows ON public.{body.name} TO authenticated USING (auth.uid() = user_id) WITH CHECK (auth.uid() = user_id);
    GRANT SELECT, INSERT, UPDATE, DELETE ON public.{body.name} TO authenticated;
    GRANT ALL ON public.{body.name} TO service_role;'''
    return query(request, pid, Query(sql=sql))

@app.get('/api/projects/{pid}/auth')
def auth_config(request: Request, pid: str):
    _, p = project_for(request, pid, 'admin')
    cfg = config(p)
    providers = {name: {'enabled': settings.get('enabled', False), 'client_id': settings.get('client_id', ''), 'secret_configured': bool(settings.get('secret'))} for name, settings in cfg['providers'].items()}
    return {'site_url': cfg['site_url'], 'redirect_urls': cfg['redirect_urls'], 'email_autoconfirm': cfg['email_autoconfirm'], 'providers': providers, 'smtp_configured': bool(cfg.get('smtp')), 'callback_url': f'{PUBLIC_URL}/p/{pid}/auth/v1/callback'}

class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: bool | None = None
    client_id: str | None = Field(default=None, max_length=4096)
    secret: str | None = Field(default=None, max_length=8192)

class AuthConfig(BaseModel):
    site_url: str
    redirect_urls: str
    email_autoconfirm: bool = False
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    smtp: dict | None = None

@app.put('/api/projects/{pid}/auth')
def update_auth(request: Request, pid: str, body: AuthConfig):
    a, p = project_for(request, pid, 'admin')
    with LOCK:
        p = one('SELECT * FROM projects WHERE id=?', (pid,))
        previous = config(p)
        cfg = config(p)
        for name, settings in body.providers.items():
            if name not in {'google', 'github', 'apple', 'azure', 'discord'}:
                raise HTTPException(422, 'Unsupported provider')
            current = cfg['providers'].get(name, {}) | settings.model_dump(exclude_none=True)
            if current.get('enabled') and not (current.get('client_id') and current.get('secret')):
                raise HTTPException(422, 'An enabled provider requires its client ID and secret')
            cfg['providers'][name] = current
        cfg.update(site_url=body.site_url, redirect_urls=body.redirect_urls, email_autoconfirm=body.email_autoconfirm)
        if body.smtp is not None:
            if set(body.smtp) - {'host', 'port', 'user', 'pass', 'admin_email', 'sender_name', 'max_frequency'}:
                raise HTTPException(422, 'Unsupported SMTP field')
            cfg['smtp'] = body.smtp
        try:
            start_auth(pid, cfg)
            wait_http(container_name(pid, 'auth'), 9999, '/health')
        except RuntimeError:
            start_auth(pid, previous)
            raise
        write('UPDATE projects SET secret=? WHERE id=?', (seal(cfg), pid))
    audit(a, 'auth.configure', p['org_id'], pid)
    return auth_config(request, pid)

@app.get('/api/projects/{pid}/users')
def users(request: Request, pid: str):
    _, p = project_for(request, pid, 'admin')
    key = jwt.encode({'role': 'service_role', 'exp': int(time.time()) + 60}, config(p)['jwt_secret'], algorithm='HS256')
    r = httpx.get(endpoint(container_name(pid, 'auth'), 9999) + '/admin/users', headers={'Authorization': 'Bearer ' + key}, timeout=10, trust_env=False)
    if r.status_code != 200:
        raise HTTPException(502, 'Auth user listing failed')
    return r.json()

class UserAction(BaseModel):
    ban_duration: str = '876000h'

@app.put('/api/projects/{pid}/users/{uid}')
def update_user(request: Request, pid: str, uid: uuid.UUID, body: UserAction):
    a, p = project_for(request, pid, 'admin')
    if body.ban_duration not in ['none', '876000h']:
        raise HTTPException(422, 'Use none or 876000h')
    key = jwt.encode({'role': 'service_role', 'exp': int(time.time()) + 60}, config(p)['jwt_secret'], algorithm='HS256')
    r = httpx.put(endpoint(container_name(pid, 'auth'), 9999) + '/admin/users/' + str(uid), headers={'Authorization': 'Bearer ' + key}, json=body.model_dump(), timeout=10, trust_env=False)
    r.raise_for_status()
    audit(a, 'user.ban' if body.ban_duration != 'none' else 'user.unban', p['org_id'], pid)
    return {'ok': True}

@app.get('/api/orgs/{oid}/members')
def members(request: Request, oid: str):
    access(actor(request), oid, minimum='admin')
    return many('SELECT id,org_id,project_id,name,role,created,expires FROM members WHERE org_id=?', (oid,))

class Member(Named):
    role: str = 'viewer'
    project_id: str | None = None
    expires_days: int = Field(default=30, ge=1, le=365)

@app.post('/api/orgs/{oid}/members', status_code=201)
def create_member(request: Request, oid: str, body: Member):
    a = actor(request)
    access(a, oid, minimum='admin')
    if body.role not in ['viewer', 'developer', 'admin']:
        raise HTTPException(422, 'Unknown role')
    if body.project_id:
        p = one('SELECT org_id FROM projects WHERE id=?', (body.project_id,))
        if not p or p['org_id'] != oid:
            raise HTTPException(422, 'Project must belong to this organization')
    token, mid = 'hb_' + secrets.token_urlsafe(32), uuid.uuid4().hex[:12]
    write('INSERT INTO members VALUES(?,?,?,?,?,?,?,?)', (mid, oid, body.project_id, body.name, body.role, hashlib.sha256(token.encode()).hexdigest(), time.time(), time.time() + body.expires_days * 86400))
    audit(a, 'member.create', oid, body.project_id)
    return {'id': mid, 'token': token, 'role': body.role, 'note': 'Shown once. Store in HB_TOKEN; never commit.'}

@app.delete('/api/orgs/{oid}/members/{mid}')
def revoke_member(request: Request, oid: str, mid: str):
    a = actor(request)
    access(a, oid, minimum='admin')
    write('DELETE FROM members WHERE id=? AND org_id=?', (mid, oid))
    audit(a, 'member.revoke', oid)
    return {'ok': True}

def make_backup(p, label='manual'):
    bid = uuid.uuid4().hex[:16]
    blob = docker('exec', 'harborbase-db', 'pg_dump', '-U', 'postgres', '-d', dbname(p['id']), '-Fc', binary=True)
    # Encrypt database contents at rest with the installation encryption key.
    blob = CIPHER.encrypt(blob)
    path = DATA / 'backups' / (bid + '.dump.enc')
    path.write_bytes(blob)
    path.chmod(0o600)
    write('INSERT INTO backups VALUES(?,?,?,?,?,?)', (bid, p['id'], label, len(blob), hashlib.sha256(blob).hexdigest(), time.time()))
    return one('SELECT * FROM backups WHERE id=?', (bid,))

@app.get('/api/projects/{pid}/backups')
def backups(request: Request, pid: str):
    project_for(request, pid)
    return many('SELECT * FROM backups WHERE project_id=? ORDER BY created DESC', (pid,))

@app.post('/api/projects/{pid}/backups', status_code=201)
def backup(request: Request, pid: str):
    a, p = project_for(request, pid, 'developer')
    with LOCK:
        result = make_backup(p)
    audit(a, 'backup.create', p['org_id'], pid)
    return result

class Restore(BaseModel):
    confirm_project_id: str

@app.post('/api/projects/{pid}/backups/{bid}/restore')
def restore(request: Request, pid: str, bid: str, body: Restore):
    a, p = project_for(request, pid, 'admin')
    if body.confirm_project_id != pid:
        raise HTTPException(409, 'Project ID confirmation required')
    b = one('SELECT * FROM backups WHERE id=? AND project_id=?', (bid, pid))
    if not b:
        raise HTTPException(404, 'Backup not found')
    blob = (DATA / 'backups' / (b['id'] + '.dump.enc')).read_bytes()
    if not hmac.compare_digest(hashlib.sha256(blob).hexdigest(), b['sha256']):
        raise HTTPException(409, 'Backup checksum mismatch')
    dump = CIPHER.decrypt(blob)
    with LOCK:
        before = make_backup(p, 'before-restore')
        cfg = config(p)
        for kind in ['auth', 'rest'] + [kind for kind in ('storage', 'realtime') if cfg.get(kind)]:
            docker('stop', container_name(pid, kind))
        write('UPDATE projects SET status=? WHERE id=?', ('restoring', pid))
        try:
            # --clean cannot remove tables created after the snapshot. Recreate the
            # entire database so restore really returns to the snapshot contents.
            pg(f'DROP DATABASE {dbname(pid)} WITH (FORCE)')
            pg(f'CREATE DATABASE {dbname(pid)} OWNER {dbname(pid)}_owner')
            pg(f'REVOKE CONNECT ON DATABASE {dbname(pid)} FROM PUBLIC')
            pg(f'GRANT CONNECT ON DATABASE {dbname(pid)} TO {dbname(pid)}_owner, {dbname(pid)}_auth, {dbname(pid)}_api')
            docker('exec', '-i', 'harborbase-db', 'pg_restore', '-U', 'postgres', '-d', dbname(pid), '--exit-on-error', '--single-transaction', input=dump)
            start_project(p)
        except Exception:
            write('UPDATE projects SET status=? WHERE id=?', ('error', pid))
            raise
    audit(a, 'backup.restore', p['org_id'], pid)
    return {'ok': True, 'restored': bid, 'recovery_backup': before['id'], 'scope': 'database only; function code and provider configuration unchanged'}

@app.get('/api/projects/{pid}/functions')
def functions(request: Request, pid: str):
    project_for(request, pid)
    return many('SELECT id,name,created,verify_jwt,privileged FROM functions WHERE project_id=? ORDER BY created', (pid,))

class Function(BaseModel):
    name: str = Field(pattern='^[a-z][a-z0-9-]{0,39}$')
    code: str = Field(min_length=1, max_length=100000)
    verify_jwt: bool = True
    privileged: bool = False

@app.post('/api/projects/{pid}/functions', status_code=201)
def deploy_function(request: Request, pid: str, body: Function):
    a, p = project_for(request, pid, 'developer')
    fid = pid + '-' + body.name
    folder = DATA / 'functions' / fid
    with LOCK:
        existing = one('SELECT verify_jwt,privileged FROM functions WHERE id=?', (fid,))
        if body.privileged or not body.verify_jwt or (existing and (existing['privileged'] or not existing['verify_jwt'])):
            access(a, p['org_id'], pid, 'admin')
        folder.mkdir(exist_ok=True)
        (folder / 'index.ts').write_text(body.code)
        name = 'harborbase-fn-' + fid
        cfg = config(one('SELECT * FROM projects WHERE id=?', (pid,)))
        default_internal_url = 'http://dashboard:5680' if CONTAINER else 'http://host.docker.internal:5680'
        internal_url = os.getenv('HB_FUNCTION_API_URL', default_internal_url).rstrip('/')
        env = {
            'PORT': '9000',
            'SUPABASE_URL': f'{internal_url}/p/{pid}',
            'SUPABASE_PUBLIC_URL': f'{PUBLIC_URL}/p/{pid}',
            'SUPABASE_ANON_KEY': project_jwt(cfg, 'anon'),
            'SUPABASE_PUBLISHABLE_KEY': project_api_key(pid, cfg, 'publishable'),
            'DENO_DEPLOYMENT_ID': fid,
            'DENO_REGION': 'local',
        }
        if body.privileged:
            db = dbname(pid)
            env.update(SUPABASE_SERVICE_ROLE_KEY=project_jwt(cfg, 'service_role'),
                       SUPABASE_SECRET_KEY=project_api_key(pid, cfg, 'secret'),
                       SUPABASE_DB_URL=f"postgres://{db}_owner:{cfg['owner_password']}@harborbase-db:5432/{db}")
        run_service(name, IMAGES['edge'], env, 9000, command=['start', '--main-service', '/function'], mount=folder)
        write('''INSERT INTO functions(id,project_id,name,port,created,verify_jwt,privileged) VALUES(?,?,?,?,?,?,?)
                 ON CONFLICT(project_id,name) DO UPDATE SET created=excluded.created,
                    verify_jwt=excluded.verify_jwt, privileged=excluded.privileged''',
              (fid, pid, body.name, 9000, time.time(), body.verify_jwt, body.privileged))
    audit(a, 'function.deploy', p['org_id'], pid)
    return {'name': body.name, 'url': f'{PUBLIC_URL}/p/{pid}/functions/v1/{body.name}',
            'verify_jwt': body.verify_jwt, 'authentication': 'valid project JWT required' if body.verify_jwt else 'function-managed'}

@app.get('/api/audit')
def audit_log(request: Request):
    a = actor(request)
    if a['id'] == 'root':
        return many('SELECT * FROM audit ORDER BY created DESC LIMIT 100')
    if a['project_id']:
        return many('SELECT * FROM audit WHERE org_id=? AND project_id=? ORDER BY created DESC LIMIT 100', (a['org_id'], a['project_id']))
    return many('SELECT * FROM audit WHERE org_id=? ORDER BY created DESC LIMIT 100', (a['org_id'],))

METHODS = ['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS']
API_HEADERS = {
    'authorization', 'apikey', 'content-type', 'prefer', 'range', 'range-unit', 'accept',
    'accept-profile', 'content-profile', 'x-client-info', 'x-supabase-api-version',
}
STORAGE_HEADERS = {'x-upsert', 'cache-control', 'if-match', 'if-none-match', 'if-modified-since',
                   'upload-length', 'upload-offset', 'upload-metadata', 'tus-resumable'}
HOP_HEADERS = {'connection', 'keep-alive', 'transfer-encoding', 'upgrade', 'trailer', 'te',
               'proxy-authorization', 'proxy-authenticate'}
PRIVATE_REQUEST_HEADERS = HOP_HEADERS | {'host', 'cookie', 'content-length', 'forwarded', 'cf-access-jwt-assertion', 'cf-access-client-id', 'cf-access-client-secret'}
PRIVATE_RESPONSE_HEADERS = HOP_HEADERS | {
    'content-encoding', 'content-length', 'set-cookie', 'set-cookie2', 'clear-site-data',
    'service-worker-allowed', 'content-security-policy', 'content-security-policy-report-only',
}

def cors_headers(request, kind):
    headers = set(API_HEADERS)
    if kind == 'storage':
        headers.update(STORAGE_HEADERS)
    if kind == 'functions':
        headers.update(header for value in request.headers.get('access-control-request-headers', '').split(',')
                       if re.fullmatch(r'[a-z0-9!#$%&\'*+.^_`|~-]+', header := value.strip().lower())
                       and header not in PRIVATE_REQUEST_HEADERS and not header.startswith('x-forwarded-'))
    return {
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Allow-Headers': ', '.join(sorted(headers)),
        'Access-Control-Allow-Methods': ', '.join(METHODS),
        'Access-Control-Expose-Headers': 'content-range, location, range-unit, preference-applied, x-sb-error-code',
    }

OPAQUE_KEY_PREFIXES = ('sb_publishable_', 'sb_secret_')

def project_authorization(pid, cfg, headers, browser=False, lifetime=60):
    api_key = headers.get('apikey', '')
    bearer = headers.get('authorization', '').removeprefix('Bearer ')
    if bearer.startswith(OPAQUE_KEY_PREFIXES) and bearer != api_key:
        raise HTTPException(401, 'An opaque project key must be supplied in the apikey header')
    if not api_key.startswith(OPAQUE_KEY_PREFIXES):
        return bearer
    kind = 'secret' if api_key.startswith('sb_secret_') else 'publishable'
    expected = project_api_key(pid, cfg, kind)
    if not hmac.compare_digest(api_key.encode(), expected.encode()) or (kind == 'secret' and browser):
        raise HTTPException(401, 'Invalid API key')
    # An explicitly supplied user JWT keeps its original identity and RLS permissions.
    if bearer and bearer != api_key:
        return bearer
    role = 'service_role' if kind == 'secret' else 'anon'
    return project_jwt(cfg, role, lifetime=lifetime)

@app.api_route('/p/{pid}/{kind}/v1/{path:path}', methods=METHODS)
async def gateway(request: Request, pid: str, kind: str, path: str):
    p = one('SELECT * FROM projects WHERE id=?', (pid,))
    if not p or p['status'] != 'running':
        raise HTTPException(404, 'Running project not found')
    cors = cors_headers(request, kind)
    if request.method == 'OPTIONS':
        return Response(status_code=204, headers=cors)
    cfg = config(p)
    try:
        authorization = project_authorization(pid, cfg, request.headers, browser=(
            'mozilla/' in request.headers.get('user-agent', '').lower()
        ))
    except HTTPException as exc:
        return JSONResponse({'message': exc.detail}, exc.status_code, headers=cors)
    if kind in ['auth', 'rest']:
        upstream = endpoint(container_name(pid, kind), 9999 if kind == 'auth' else 3000)
    elif kind == 'storage' and cfg.get('storage'):
        upstream = endpoint(container_name(pid, 'storage'), 5000)
    elif kind == 'realtime' and cfg.get('realtime') and request.method == 'POST' and (
        path == 'api/broadcast' or re.fullmatch(r'api/broadcast/[^/]+/events/[^/]+', path)
    ):
        upstream = endpoint(container_name(pid, 'realtime'), 4000)
    elif kind == 'functions':
        fname = path.split('/')[0]
        fn = one('SELECT * FROM functions WHERE project_id=? AND name=?', (pid, fname))
        if not fn:
            raise HTTPException(404, 'Function not found')
        if fn['verify_jwt']:
            try:
                jwt.decode(authorization, cfg['jwt_secret'], algorithms=['HS256'], options={'verify_aud': False, 'require': ['exp']})
            except jwt.PyJWTError:
                return JSONResponse({'message': 'Valid project JWT required'}, 401, headers=cors)
        upstream = endpoint('harborbase-fn-' + fn['id'], 9000)
    else:
        raise HTTPException(404, 'Unknown service')
    if kind == 'functions':
        connection_headers = {value.strip().lower() for value in request.headers.get('connection', '').split(',')}
        headers = {k: v for k, v in request.headers.items()
                   if k not in PRIVATE_REQUEST_HEADERS | connection_headers and not k.startswith('x-forwarded-')}
    else:
        permitted = API_HEADERS | STORAGE_HEADERS if kind == 'storage' else API_HEADERS
        headers = {k: v for k, v in request.headers.items() if k in permitted}
        if authorization and request.headers.get('apikey', '').startswith(OPAQUE_KEY_PREFIXES):
            headers['authorization'] = 'Bearer ' + authorization
    if kind == 'storage':
        headers['x-forwarded-prefix'] = '/storage/v1'
        return await storage_proxy(request, upstream, path, headers, cors)
    if kind == 'realtime':
        headers['host'] = 'realtime-dev.local'
    body = await request.body()
    if len(body) > 2_000_000:
        raise HTTPException(413, 'Request too large')
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=False, trust_env=False) as client:
            url = httpx.URL(upstream).copy_with(path='/' + path, query=request.scope['query_string'])
            r = await client.request(request.method, url, content=body, headers=headers)
    except httpx.HTTPError:
        raise HTTPException(502, 'Project service unavailable')
    if kind == 'functions':
        connection_headers = {value.strip().lower() for value in r.headers.get('connection', '').split(',')}
        out = {k: v for k, v in r.headers.items()
               if k not in PRIVATE_RESPONSE_HEADERS | connection_headers and not k.startswith('access-control-')}
        out['content-security-policy'] = 'sandbox'
        cors['Access-Control-Expose-Headers'] = ', '.join(sorted(out))
    else:
        out = {k: v for k, v in r.headers.items() if k in {
            'content-type', 'content-range', 'location', 'www-authenticate', 'range-unit',
            'preference-applied', 'x-sb-error-code', 'retry-after',
        }}
    if request.method == 'HEAD' and 'content-length' in r.headers:
        out['content-length'] = r.headers['content-length']
    return Response(r.content, r.status_code, headers=out | cors)

async def storage_proxy(request, upstream, path, headers, cors):
    async def bounded_upload():
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > STORAGE_LIMIT + 1024 * 1024:
                raise HTTPException(413, 'Request too large')
            yield chunk

    if 'content-length' in request.headers:
        headers['content-length'] = request.headers['content-length']
    body = bounded_upload() if request.method in {'POST', 'PUT', 'PATCH', 'DELETE'} else None
    client = httpx.AsyncClient(timeout=60, trust_env=False)
    try:
        url = httpx.URL(upstream).copy_with(path='/' + path, query=request.scope['query_string'])
        response = await client.send(client.build_request(request.method, url, headers=headers, content=body), stream=True)
    except httpx.HTTPError:
        await client.aclose()
        return JSONResponse({'message': 'Storage service unavailable'}, 502, headers=cors)
    except BaseException:
        await client.aclose()
        raise

    async def download():
        try:
            async for chunk in response.aiter_raw():
                yield chunk
        finally:
            await response.aclose()
            await client.aclose()

    included = {'content-type', 'content-length', 'content-encoding', 'content-range', 'content-disposition',
                'last-modified', 'location', 'etag', 'cache-control', 'accept-ranges', 'upload-offset', 'tus-resumable'}
    output = {key: value for key, value in response.headers.items() if key in included}
    output['content-security-policy'] = 'sandbox'
    cors['Access-Control-Expose-Headers'] += ', etag, content-disposition, accept-ranges, last-modified, upload-offset, tus-resumable'
    return StreamingResponse(download(), response.status_code, headers=output | cors)

def realtime_message(text, original_key, jwt_token):
    if not original_key.startswith(OPAQUE_KEY_PREFIXES):
        return text
    try:
        frame = json.loads(text)
    except ValueError:
        return text
    event = payload = None
    if isinstance(frame, list) and len(frame) == 5:
        event, payload = frame[3:]
    elif isinstance(frame, dict):
        event, payload = frame.get('event'), frame.get('payload')
    if event in ('phx_join', 'access_token') and isinstance(payload, dict) and payload.get('access_token') == original_key:
        payload['access_token'] = jwt_token
        return json.dumps(frame, separators=(',', ':'))
    return text

@app.websocket('/p/{pid}/realtime/v1/websocket')
async def realtime_socket(socket: WebSocket, pid: str):
    p = one('SELECT * FROM projects WHERE id=?', (pid,))
    if not p or p['status'] != 'running' or not (cfg := config(p)).get('realtime'):
        await socket.close(code=1008)
        return
    key = socket.query_params.get('apikey', '')
    try:
        token = project_authorization(pid, cfg, {'apikey': key, 'authorization': 'Bearer ' + key},
                                      browser='mozilla/' in socket.headers.get('user-agent', '').lower(), lifetime=3600)
        jwt.decode(token, cfg['jwt_secret'], algorithms=['HS256'], options={'verify_aud': False, 'require': ['exp']})
    except (HTTPException, jwt.PyJWTError):
        await socket.close(code=1008)
        return
    try:
        dest = urlsplit(await asyncio.to_thread(endpoint, container_name(pid, 'realtime'), 4000))
        params = urlencode([(k, v) for k, v in socket.query_params.multi_items() if k != 'apikey'] + [('apikey', token)])
        uri = f'ws://realtime-dev.local:{dest.port}/socket/websocket?{params}'
        async with websocket_connect(uri, host=dest.hostname, proxy=None, open_timeout=5, max_size=2_000_000) as service:
            await socket.accept()

            async def forward_to_service():
                while True:
                    message = await socket.receive()
                    if message['type'] == 'websocket.disconnect':
                        return
                    if message.get('text') is not None:
                        await service.send(realtime_message(message['text'], key, token))
                    elif message.get('bytes') is not None:
                        await service.send(message['bytes'])

            async def forward_to_client():
                async for frame in service:
                    if isinstance(frame, str):
                        await socket.send_text(frame)
                    else:
                        await socket.send_bytes(frame)

            tasks = [asyncio.create_task(coro()) for coro in (forward_to_service, forward_to_client)]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except (RuntimeError, OSError, TimeoutError, WebSocketException, WebSocketDisconnect, ConnectionClosed):
        pass
    try:
        await socket.close(code=1011)
    except (RuntimeError, WebSocketDisconnect):
        pass

@app.get('/')
def index():
    return FileResponse(ROOT / 'web/index.html')

app.mount('/assets', StaticFiles(directory=ROOT / 'web'), name='assets')
