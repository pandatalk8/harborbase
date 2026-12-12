"""Real Docker integration tests. Use a dedicated HarborBase installation.

Creates two test projects and retains them for dashboard inspection. Does not
touch existing projects, even on subsequent runs.
"""
import json
import os
import subprocess
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
URL = os.getenv('HB_URL', 'http://localhost:5680')

@pytest.fixture(scope='module')
def lab():
    token = (ROOT / '.data/admin-token').read_text().strip()
    c = httpx.Client(base_url=URL, headers={'Authorization': 'Bearer ' + token}, timeout=240, trust_env=False)
    def create(path, body):
        r = c.post('/api' + path, json=body)
        assert r.status_code == 201, r.text
        return r.json()
    org = create('/orgs', {'name': 'Harbor Lab'})
    other = create('/orgs', {'name': 'Isolation Lab'})
    p = create('/projects', {'org_id': org['id'], 'name': 'Fieldnotes'})
    q = create('/projects', {'org_id': other['id'], 'name': 'Launchpad'})
    yield {'c': c, 'token': token, 'org': org, 'other': other, 'p': p, 'q': q, 'create': create}
    c.close()

def test_platform_and_project_scope(lab):
    c, p, q = lab['c'], lab['p'], lab['q']
    assert c.get('/api/health').json()['database']
    member = lab['create']('/orgs/' + lab['org']['id'] + '/members', {'name': 'Codex viewer', 'role': 'viewer', 'project_id': p['id']})
    h = {'Authorization': 'Bearer ' + member['token']}
    assert [x['id'] for x in c.get('/api/projects', headers=h).json()] == [p['id']]
    assert c.get('/api/projects/' + q['id'], headers=h).status_code == 403
    assert c.get('/api/projects/' + p['id'] + '/keys', headers=h).status_code == 403
    assert c.post('/api/projects/' + p['id'] + '/sql', headers=h, json={'sql': 'SELECT 1'}).status_code == 403
    assert c.get('/api/orgs/' + lab['other']['id'] + '/members', headers=h).status_code == 403
    mid = member['id']
    assert c.delete('/api/orgs/' + lab['org']['id'] + '/members/' + mid).status_code == 200
    assert c.get('/api/projects', headers=h).status_code == 401
    # Cookie management is protected against cross-origin writes.
    assert c.post('/api/orgs', headers={'Origin': 'https://attacker.invalid'}, json={'name': 'bad'}).status_code == 403

def test_auth_auto_api_and_rls(lab):
    c, p = lab['c'], lab['p']
    base = '/api/projects/' + p['id']
    cfg = c.get(base + '/auth').json()
    cfg.update(providers={}, email_autoconfirm=True)
    assert c.put(base + '/auth', json=cfg).status_code == 200
    assert c.post(base + '/tables', json={'name': 'notes'}).status_code == 201
    users = []
    with httpx.Client(base_url=URL, timeout=30, trust_env=False) as client:
        for n in [1, 2]:
            email = f'user{n}-{p["id"]}@example.com'
            password = 'Test-harborbase-2026!'
            r = client.post(p['url'] + '/auth/v1/signup', json={'email': email, 'password': password})
            assert r.status_code == 200, r.text
            r = client.post(p['url'] + '/auth/v1/token?grant_type=password', json={'email': email, 'password': password})
            assert r.status_code == 200, r.text
            users.append(r.json())
        auth1 = {'Authorization': 'Bearer ' + users[0]['access_token'], 'Prefer': 'return=representation'}
        auth2 = {'Authorization': 'Bearer ' + users[1]['access_token']}
        for _ in range(20):
            r = client.post(p['url'] + '/rest/v1/notes', headers=auth1, json={'data': {'text': 'private note'}})
            if r.status_code != 404:
                break
            time.sleep(.5)
        assert r.status_code == 201, r.text
        assert len(client.get(p['url'] + '/rest/v1/notes', headers=auth1).json()) == 1
        assert client.get(p['url'] + '/rest/v1/notes', headers=auth2).json() == []
        # WITH CHECK prevents a user from reassigning another user's data.
        assert client.patch(p['url'] + '/rest/v1/notes', headers=auth1, params={'id': 'eq.' + r.json()[0]['id']}, json={'user_id': users[1]['user']['id']}).status_code == 403
        # Signed JWTs from a different project cannot authenticate here.
        assert client.get(lab['q']['url'] + '/rest/v1/', headers=auth1).status_code == 401
    listing = c.get(base + '/users')
    assert listing.status_code == 200 and len(listing.json()['users']) == 2
    lab['access_token'] = users[0]['access_token']

def test_database_role_isolation(lab):
    import psycopg
    from cryptography.fernet import Fernet
    import sqlite3
    p, q = lab['p'], lab['q']
    db = sqlite3.connect(ROOT / '.data/control.db')
    secret = db.execute('SELECT secret FROM projects WHERE id=?', (p['id'],)).fetchone()[0]
    cfg = json.loads(Fernet((ROOT / '.data/encryption-key').read_bytes()).decrypt(secret.encode()))
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(host='127.0.0.1', port=56832, user='hb_' + p['id'] + '_owner', password=cfg['owner_password'], dbname='hb_' + q['id'], connect_timeout=3)
    # SQL editor has no superuser / database-creation privilege.
    r = lab['c'].post('/api/projects/' + p['id'] + '/sql', json={'sql': 'CREATE ROLE forbidden SUPERUSER'})
    assert r.status_code == 400

def test_backup_restore_exact_contents(lab):
    c, p = lab['c'], lab['p']
    base = '/api/projects/' + p['id']
    snapshot = lab['create']('/projects/' + p['id'] + '/backups', {})
    assert c.post(base + '/sql', json={'sql': "INSERT INTO public.notes(data,user_id) SELECT '{\"later\":true}', id FROM auth.users LIMIT 1"}).status_code == 400  # project owner cannot read auth.users
    assert c.post(base + '/tables', json={'name': 'after_snapshot'}).status_code == 201
    target = base + '/backups/' + snapshot['id'] + '/restore'
    assert c.post(target, json={'confirm_project_id': 'wrong'}).status_code == 409
    r = c.post(target, json={'confirm_project_id': p['id']})
    assert r.status_code == 200, r.text
    assert r.json()['recovery_backup'] != snapshot['id']
    names = [row[0] for row in c.get(base + '/tables').json()['rows']]
    assert 'notes' in names and 'after_snapshot' not in names
    assert len(c.get(base + '/users').json()['users']) == 2
    backups = c.get(base + '/backups').json()
    assert any(b['name'] == 'before-restore' for b in backups)
    data = (ROOT / '.data/backups' / (snapshot['id'] + '.dump.enc')).read_bytes()
    assert not data.startswith(b'PGDMP')

def test_edge_function_auth_and_execution(lab):
    c, p = lab['c'], lab['p']
    r = c.post('/api/projects/' + p['id'] + '/functions', json={'name': 'hello', 'code': 'Deno.serve((req) => Response.json({message:"Hello from HarborBase", name:new URL(req.url).searchParams.get("name")}));'})
    assert r.status_code == 201, r.text
    url = r.json()['url']
    with httpx.Client(timeout=10, trust_env=False) as client:
        assert client.get(url).status_code == 401
        assert client.get(url, headers={'Authorization': 'Bearer forged'}).status_code == 401
        for _ in range(30):
            r = client.get(url + '?name=Codex', headers={'Authorization': 'Bearer ' + lab['access_token']})
            if r.status_code == 200:
                break
            time.sleep(.5)
        assert r.status_code == 200, r.text
        assert r.json() == {'message': 'Hello from HarborBase', 'name': 'Codex'}

def test_cli_json_and_permission_exit_codes(lab):
    env = os.environ | {'HB_URL': URL, 'HB_TOKEN': lab['token']}
    r = subprocess.run(['node', 'bin/hb.mjs', 'projects', 'list', '--json'], cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode == 0
    assert json.loads(r.stdout)['ok']
    env['HB_TOKEN'] = 'invalid'
    r = subprocess.run(['node', 'bin/hb.mjs', 'projects', 'list'], cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode == 3 and not json.loads(r.stderr)['ok']

def test_opaque_key_scope_and_rotation(lab):
    c, p, q = lab['c'], lab['p'], lab['q']
    base = '/api/projects/' + p['id']
    keys = c.get(base + '/keys').json()
    auth = {'apikey': keys['secret_key'], 'Authorization': 'Bearer ' + keys['secret_key']}
    with httpx.Client(timeout=15, trust_env=False) as app:
        assert app.get(p['url'] + '/rest/v1/notes', headers=auth).status_code == 200
        assert app.get(q['url'] + '/rest/v1/', headers=auth).status_code == 401
        assert app.get(p['url'] + '/rest/v1/notes', headers={'Authorization': auth['Authorization']}).status_code == 401
        assert app.get(p['url'] + '/rest/v1/notes', headers=auth | {'User-Agent': 'Mozilla/5.0'}).status_code == 401
        rotated = c.post(base + '/keys/rotate/secret')
        assert rotated.status_code == 200
        assert app.get(p['url'] + '/rest/v1/notes', headers=auth).status_code == 401
        new_key = rotated.json()['secret_key']
        assert app.get(p['url'] + '/rest/v1/notes', headers={'apikey': new_key}).status_code == 200


def test_oauth_authorize_uses_project_callback(lab):
    from urllib.parse import parse_qs, urlsplit

    c, p = lab['c'], lab['p']
    base = '/api/projects/' + p['id']
    settings = c.get(base + '/auth').json()
    hosts = {'github': 'github.com', 'google': 'accounts.google.com', 'apple': 'appleid.apple.com'}
    settings['providers'] = {provider: {'enabled': True, 'client_id': 'local-test-id', 'secret': 'placeholder'} for provider in hosts}
    assert c.put(base + '/auth', json=settings).status_code == 200
    with httpx.Client(timeout=15, follow_redirects=False, trust_env=False) as app:
        for provider, host in hosts.items():
            result = app.get(p['url'] + '/auth/v1/authorize', params={'provider': provider})
            assert result.status_code in (302, 303)
            redirect = urlsplit(result.headers['location'])
            assert redirect.hostname == host
            assert parse_qs(redirect.query)['redirect_uri'] == [p['url'] + '/auth/v1/callback']
