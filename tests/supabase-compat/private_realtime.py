"""Run the same private Realtime channel checks against disposable local project pairs."""
import argparse
import json
import re
import time
from urllib.parse import urlsplit

import httpx

from compare import HERE, ROOT, local_url, reference, run


def harborbase_pair(base, fixture):
    token = (ROOT / '.data/admin-token').read_text().strip()
    with httpx.Client(base_url=local_url(base), headers={'Authorization': 'Bearer ' + token}, timeout=180, trust_env=False) as client:
        def call(method, path, payload=None):
            response = client.request(method, '/api' + path, json=payload)
            if response.is_error:
                raise RuntimeError(f'{method} {path}: {response.status_code} {response.text}')
            return response.json()

        projects = []
        for label in ('Primary', 'Peer'):
            organization = call('POST', '/orgs', {'name': f'Private channel lab — {label}'})
            project = call('POST', '/projects', {'org_id': organization['id'], 'name': f'Private channel {label}'})
            project_id = project['id']
            if not re.fullmatch(r'[a-f0-9]{12}', project_id):
                raise ValueError('Unexpected test project ID')
            path = '/projects/' + project_id
            call('PUT', path + '/realtime')
            run(['docker', 'exec', '-i', 'harborbase-db', 'psql', '-U', 'postgres',
                 '-d', 'hb_' + project_id, '-v', 'ON_ERROR_STOP=1'], stdin=fixture)
            keys = call('GET', path + '/keys')
            projects.append({
                'url': local_url(keys['url']), 'anon': keys['anon_key'],
                'service': keys['service_role_key'], 'publishable': keys['publishable_key'],
            })
    return projects


def reference_pair(cli, primary, peer, fixture):
    projects = []
    for directory, label in ((primary, 'ref'), (peer, 'peer')):
        project = reference(cli, directory, '', skip_fixture=True, email_flows=False)
        # CLI URLs must match the fixed, isolated containers receiving the SQL.
        expected_docker_ports = run(['docker', 'port', f'supabase_kong_harborbase-parity-{label}', '8000/tcp'])
        port = urlsplit(project['url']).port
        if not any(line.endswith(f':{port}') for line in expected_docker_ports.splitlines()):
            raise ValueError(f'Reference URL does not match the disposable {label} gateway')
        run(['docker', 'exec', '-i', f'supabase_db_harborbase-parity-{label}', 'psql', '-U', 'postgres',
             '-v', 'ON_ERROR_STOP=1'], stdin=fixture)
        projects.append(project)
    if projects[0]['anon'] == projects[1]['anon']:
        raise ValueError('The disposable Supabase projects must use distinct JWT secrets')
    return projects


def wait_for_fixture(project):
    with httpx.Client(timeout=3, trust_env=False) as client:
        for _ in range(30):
            try:
                r = client.get(project['url'] + '/rest/v1/parity_private_members?limit=0', headers={
                    'apikey': project['service'], 'Authorization': 'Bearer ' + project['service'],
                })
                if r.status_code == 200:
                    return
            except httpx.TransportError:
                pass
            time.sleep(.5)
    raise RuntimeError('The private-membership API did not become ready')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference-dir', required=True)
    parser.add_argument('--peer-dir', required=True)
    parser.add_argument('--supabase-cli', default='supabase')
    parser.add_argument('--harborbase-url', default='http://localhost:5680')
    args = parser.parse_args()
    fixture = (HERE / 'private-realtime.sql').read_text()
    targets = {
        'supabase': (reference_pair, (args.supabase_cli, args.reference_dir, args.peer_dir, fixture)),
        'harborbase': (harborbase_pair, (args.harborbase_url, fixture)),
    }
    pass_all = True
    for name, (prepare, params) in targets.items():
        projects = prepare(*params)
        for project in projects:
            wait_for_fixture(project)
        results = json.loads(run(['node', str(HERE / 'private-realtime.mjs')], stdin=json.dumps(projects), timeout=420))
        print(json.dumps({'target': name, 'results': results}, ensure_ascii=False), flush=True)
        pass_all &= len(results) == 11 and all(item['result'] == 'pass' for item in results)
    return 0 if pass_all else 1


if __name__ == '__main__':
    raise SystemExit(main())
