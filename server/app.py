"""HarborBase control plane. Supabase Auth + PostgREST data plane."""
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

import httpx
import jwt
import psycopg
from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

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

def docker(*args, input=None, timeout=180, binary=False):
    r = subprocess.run(['docker', *args], input=input, capture_output=True, timeout=timeout)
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

def run_service(name, image, env, port, command=(), mount=None):
    existing = subprocess.run(['docker', 'inspect', name], capture_output=True)
    if existing.returncode == 0:
        docker('rm', '-f', name)
    args = ['run', '-d', '--name', name, '--label', 'harborbase.managed=true', '--network', 'harborbase', '--restart', 'unless-stopped', '--memory', '256m', '--cpus', '1', '--pids-limit', '128', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '-p', f'127.0.0.1::{port}']
    for k, v in env.items():
        args.extend(['-e', f'{k}={v}'])
    if mount:
        args.extend(['-v', f'{mount}:/function:ro'])
    docker(*args, image, *command)

def endpoint(name, port):
    if CONTAINER:
        return f'http://{name}:{port}'
    info = json.loads(docker('inspect', name))[0]
    mapped = info['NetworkSettings']['Ports'].get(f'{port}/tcp')
    if not mapped:
        raise RuntimeError('Service port unavailable')
    return 'http://127.0.0.1:' + mapped[0]['HostPort']

def start_project(p):
    cfg = config(p)
    pid, db = p['id'], dbname(p['id'])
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
    run_service(container_name(pid, 'auth'), IMAGES['auth'], env, 9999)
    run_service(container_name(pid, 'rest'), IMAGES['rest'], {'PGRST_DB_URI': f"postgres://{db}_api:{cfg['api_password']}@harborbase-db:5432/{db}", 'PGRST_DB_SCHEMAS': 'public', 'PGRST_DB_ANON_ROLE': 'anon', 'PGRST_JWT_SECRET': cfg['jwt_secret'], 'PGRST_DB_POOL': '3', 'PGRST_DB_MAX_ROWS': '1000'}, 3000)
    for _ in range(40):
        try:
            with httpx.Client(timeout=2, trust_env=False) as client:
                auth = client.get(endpoint(container_name(pid, 'auth'), 9999) + '/health')
                rest = client.get(endpoint(container_name(pid, 'rest'), 3000) + '/')
                if auth.status_code == 200 and rest.status_code == 200:
                    write('UPDATE projects SET status=? WHERE id=?', ('running', pid))
                    return
        except (httpx.HTTPError, RuntimeError):
            pass
        time.sleep(.5)
    raise RuntimeError('Project services did not become healthy; configuration is saved and can be retried')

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
    if int(request.headers.get('content-length', '0')) > 2_000_000:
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
    def token(role):
        return jwt.encode({'role': role, 'iss': 'harborbase', 'iat': int(time.time()), 'exp': int(time.time()) + 31536000}, cfg['jwt_secret'], algorithm='HS256')
    audit(a, 'project.keys.read', p['org_id'], pid)
    return {'url': f'{PUBLIC_URL}/p/{pid}', 'anon_key': token('anon'), 'service_role_key': token('service_role'), 'warning': 'service_role bypasses RLS; server use only'}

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

class AuthConfig(BaseModel):
    site_url: str
    redirect_urls: str
    email_autoconfirm: bool = False
    providers: dict = Field(default_factory=dict)
    smtp: dict | None = None

@app.put('/api/projects/{pid}/auth')
def update_auth(request: Request, pid: str, body: AuthConfig):
    a, p = project_for(request, pid, 'admin')
    cfg = config(p)
    for name, settings in body.providers.items():
        if name not in ['google', 'github', 'apple', 'azure', 'discord'] or set(settings) - {'enabled', 'client_id', 'secret'}:
            raise HTTPException(422, 'Unsupported provider or setting')
        old = cfg['providers'].get(name, {})
        cfg['providers'][name] = old | settings
    cfg.update(site_url=body.site_url, redirect_urls=body.redirect_urls, email_autoconfirm=body.email_autoconfirm)
    if body.smtp is not None:
        if set(body.smtp) - {'host', 'port', 'user', 'pass', 'admin_email', 'sender_name'}:
            raise HTTPException(422, 'Unsupported SMTP field')
        cfg['smtp'] = body.smtp
    with LOCK:
        p['secret'] = seal(cfg)
        write('UPDATE projects SET secret=? WHERE id=?', (p['secret'], pid))
        start_project(p)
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
        for kind in ['auth', 'rest']:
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
    return many('SELECT id,name,created FROM functions WHERE project_id=? ORDER BY created', (pid,))

class Function(BaseModel):
    name: str = Field(pattern='^[a-z][a-z0-9-]{0,39}$')
    code: str = Field(min_length=1, max_length=100000)

@app.post('/api/projects/{pid}/functions', status_code=201)
def deploy_function(request: Request, pid: str, body: Function):
    a, p = project_for(request, pid, 'developer')
    fid = pid + '-' + body.name
    folder = DATA / 'functions' / fid
    with LOCK:
        folder.mkdir(exist_ok=True)
        (folder / 'index.ts').write_text(body.code)
        name = 'harborbase-fn-' + fid
        run_service(name, IMAGES['edge'], {'PORT': '9000'}, 9000, command=['start', '--main-service', '/function'], mount=folder)
        write('INSERT INTO functions VALUES(?,?,?,?,?) ON CONFLICT(project_id,name) DO UPDATE SET created=excluded.created', (fid, pid, body.name, 9000, time.time()))
    audit(a, 'function.deploy', p['org_id'], pid)
    return {'name': body.name, 'url': f'{PUBLIC_URL}/p/{pid}/functions/v1/{body.name}', 'authentication': 'valid project JWT required'}

@app.get('/api/audit')
def audit_log(request: Request):
    a = actor(request)
    if a['id'] == 'root':
        return many('SELECT * FROM audit ORDER BY created DESC LIMIT 100')
    if a['project_id']:
        return many('SELECT * FROM audit WHERE org_id=? AND project_id=? ORDER BY created DESC LIMIT 100', (a['org_id'], a['project_id']))
    return many('SELECT * FROM audit WHERE org_id=? ORDER BY created DESC LIMIT 100', (a['org_id'],))

@app.api_route('/p/{pid}/{kind}/v1/{path:path}', methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'])
async def gateway(request: Request, pid: str, kind: str, path: str):
    p = one('SELECT * FROM projects WHERE id=?', (pid,))
    if not p or p['status'] != 'running':
        raise HTTPException(404, 'Running project not found')
    cors = {'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Headers': 'authorization,apikey,content-type,prefer,x-client-info,range', 'Access-Control-Allow-Methods': 'GET,POST,PUT,PATCH,DELETE,OPTIONS', 'Access-Control-Expose-Headers': 'content-range,location'}
    if request.method == 'OPTIONS':
        return Response(status_code=204, headers=cors)
    if kind in ['auth', 'rest']:
        upstream = endpoint(container_name(pid, kind), 9999 if kind == 'auth' else 3000)
    elif kind == 'functions':
        fname = path.split('/')[0]
        fn = one('SELECT * FROM functions WHERE project_id=? AND name=?', (pid, fname))
        if not fn:
            raise HTTPException(404, 'Function not found')
        token = request.headers.get('authorization', '').removeprefix('Bearer ')
        try:
            jwt.decode(token, config(p)['jwt_secret'], algorithms=['HS256'], options={'verify_aud': False})
        except jwt.PyJWTError:
            raise HTTPException(401, 'Valid project JWT required')
        upstream = endpoint('harborbase-fn-' + fn['id'], 9000)
        path = '/'.join(path.split('/')[1:])
    else:
        raise HTTPException(404, 'Unknown service')
    allowed = ['authorization', 'apikey', 'content-type', 'prefer', 'range', 'accept', 'x-client-info']
    headers = {k: v for k, v in request.headers.items() if k.lower() in allowed}
    body = await request.body()
    if len(body) > 2_000_000:
        raise HTTPException(413, 'Request too large')
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=False, trust_env=False) as client:
            r = await client.request(request.method, upstream + '/' + path, params=request.query_params.multi_items(), content=body, headers=headers)
    except httpx.HTTPError:
        raise HTTPException(502, 'Project service unavailable')
    out = {k: v for k, v in r.headers.items() if k.lower() in ['content-type', 'content-range', 'location', 'www-authenticate']}
    return Response(r.content, r.status_code, headers=out | cors)

@app.get('/')
def index():
    return FileResponse(ROOT / 'web/index.html')

app.mount('/assets', StaticFiles(directory=ROOT / 'web'), name='assets')
