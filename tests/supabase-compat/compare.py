"""Run the same SDK checks against two disposable local projects."""
import argparse
import json
from pathlib import Path
import subprocess
import time
from urllib.parse import urlsplit

import httpx

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def run(args, *, stdin=None, timeout=120):
    return subprocess.run(args, input=stdin, text=True, check=True, capture_output=True, timeout=timeout).stdout


def local_url(value):
    if urlsplit(value).hostname not in {'localhost', '127.0.0.1', '::1'}:
        raise ValueError('Fixtures can only run against a local disposable environment')
    return value


def harborbase(base, sql, function, mailpit, smtp_host, enable_storage, enable_realtime):
    local_url(base)
    token = (ROOT / '.data/admin-token').read_text().strip()
    with httpx.Client(base_url=base, headers={'Authorization': 'Bearer ' + token}, timeout=180, trust_env=False) as client:
        def call(method, path, body=None):
            response = client.request(method, '/api' + path, json=body)
            response.raise_for_status()
            return response.json()

        organization = call('POST', '/orgs', {'name': 'Supabase compatibility lab'})
        project = call('POST', '/projects', {'org_id': organization['id'], 'name': 'SDK contract fixture'})
        prefix = '/projects/' + project['id']
        auth = call('GET', prefix + '/auth')
        auth.update(email_autoconfirm=not bool(mailpit), providers={})
        if mailpit:
            auth['smtp'] = {'host': smtp_host, 'port': 1025, 'admin_email': 'parity@example.com'}
        call('PUT', prefix + '/auth', auth)
        if enable_storage:
            call('PUT', prefix + '/storage', {'backend': 'file'})
        if enable_realtime:
            call('PUT', prefix + '/realtime')
        call('POST', prefix + '/sql', {'sql': sql})
        call('PUT', prefix + '/rest', {'schemas': ['public', 'parity_extra']})
        call('POST', prefix + '/functions', {'name': 'parity-echo', 'code': function})
        keys = call('GET', prefix + '/keys')
    local_url(keys['url'])
    return {
        'url': keys['url'], 'anon': keys['anon_key'], 'service': keys['service_role_key'],
        'publishable': keys.get('publishable_key'), 'secret': keys.get('secret_key'),
        'mailpit': mailpit,
    }


def reference(cli, directory, sql, skip_fixture, email_flows):
    status = run([cli, '--workdir', directory, 'status', '-o', 'json'])
    settings = json.loads(status)
    url = local_url(settings['API_URL'])
    if not skip_fixture:
        # Fixed container name prevents accidentally writing into an unrelated project.
        run(['docker', 'exec', '-i', 'supabase_db_harborbase-parity-ref', 'psql', '-U', 'postgres', '-v', 'ON_ERROR_STOP=1'], stdin=sql)
    return {
        'url': url,
        'anon': settings['ANON_KEY'],
        'service': settings['SERVICE_ROLE_KEY'],
        'publishable': settings.get('PUBLISHABLE_KEY'),
        'secret': settings.get('SECRET_KEY'),
        'mailpit': local_url(settings['MAILPIT_URL']) if email_flows else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference-dir', required=True)
    parser.add_argument('--supabase-cli', default='supabase')
    parser.add_argument('--harborbase-url', default='http://localhost:5680')
    parser.add_argument('--target', choices=['both', 'harborbase', 'supabase'], default='both')
    parser.add_argument('--skip-reference-fixture', action='store_true', help='Use prepared SQL fixture')
    parser.add_argument('--mailpit-url', help='Enable email-flow tests with the isolated local Mailpit HTTP endpoint')
    parser.add_argument('--smtp-host', default='supabase_inbucket_harborbase-parity-ref')
    parser.add_argument('--enable-storage', action='store_true')
    parser.add_argument('--enable-realtime', action='store_true')
    parser.add_argument('--require-parity', action='store_true', help='Exit nonzero unless both targets pass every check')
    args = parser.parse_args()
    if args.require_parity and args.target != 'both':
        parser.error('--require-parity requires both targets')
    sql = (HERE / 'fixture.sql').read_text()
    function = (HERE / 'function.ts').read_text()
    targets = {}
    if args.mailpit_url:
        local_url(args.mailpit_url)
    if args.target in ('both', 'supabase'):
        targets['supabase'] = reference(args.supabase_cli, args.reference_dir, sql, args.skip_reference_fixture, bool(args.mailpit_url))
    if args.target in ('both', 'harborbase'):
        targets['harborbase'] = harborbase(args.harborbase_url, sql, function, args.mailpit_url, args.smtp_host,
                                         args.enable_storage, args.enable_realtime)
    all_passed = True
    for name, target in targets.items():
        with httpx.Client(timeout=3, trust_env=False) as client:
            for _ in range(30):
                try:
                    # Inspect the test table itself so an empty, stale schema cache does not pass.
                    response = client.get(target['url'] + '/rest/v1/parity_notes?limit=0', headers={
                        'apikey': target['service'], 'Authorization': 'Bearer ' + target['service'],
                    })
                    if response.status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(.5)
            else:
                raise RuntimeError(f'{name} REST fixture did not become ready')
        result = json.loads(run(['node', str(HERE / 'run.mjs')], stdin=json.dumps(target)))
        all_passed = all_passed and bool(result) and all(item['result'] == 'pass' for item in result)
        print(json.dumps({'target': name, 'results': result}, ensure_ascii=False), flush=True)
    return 1 if args.require_parity and not all_passed else 0


if __name__ == '__main__':
    raise SystemExit(main())
