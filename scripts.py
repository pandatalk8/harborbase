"""Local lifecycle. Secrets are written to mode-0600 files, never stdout."""
import os
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
DATA = ROOT / '.data'

def init():
    DATA.mkdir(mode=0o700, exist_ok=True)
    (DATA / 'backups').mkdir(exist_ok=True)
    for name in ['admin-token', 'encryption-key']:
        path = DATA / name
        if not path.exists():
            value = secrets.token_urlsafe(48) if name == 'admin-token' else __import__('base64').urlsafe_b64encode(secrets.token_bytes(32)).decode()
            path.write_text(value)
        path.chmod(0o600)
    env = ROOT / '.env'
    if not env.exists():
        env.write_text(f'HB_DATABASE_PASSWORD={secrets.token_urlsafe(32)}\nHB_DATA_DIR={DATA}\nHB_PUBLIC_URL=http://localhost:5680\n')
    env.chmod(0o600)
    print('Initialized. Administrator credential: .data/admin-token (keep private).')

def main():
    action = sys.argv[1] if len(sys.argv) > 1 else 'help'
    if action == 'init':
        init()
    elif action in ['up', 'down', 'status']:
        init()
        cmd = {'up': ['up', '-d', '--wait', 'db'], 'down': ['stop', 'db'], 'status': ['ps']}[action]
        containers = subprocess.run(['docker', 'ps', '-aq', '--filter', 'label=harborbase.managed=true'], check=True, capture_output=True, text=True).stdout.split()
        if action == 'down' and containers:
            subprocess.run(['docker', 'stop', *containers], check=True)
        subprocess.run(['docker', 'compose', *cmd], check=True)
        if action == 'up' and containers:
            subprocess.run(['docker', 'start', *containers], check=True)
    elif action == 'dev':
        for line in (ROOT / '.env').read_text().splitlines():
            if '=' in line:
                k, v = line.split('=', 1)
                os.environ.setdefault(k, v)
        os.execv(str(ROOT / '.venv/bin/uvicorn'), ['uvicorn', 'server.app:app', '--host', '127.0.0.1', '--port', '5680', '--no-access-log'])
    else:
        print('python3 scripts.py init|up|dev|status|down')

if __name__ == '__main__':
    main()
