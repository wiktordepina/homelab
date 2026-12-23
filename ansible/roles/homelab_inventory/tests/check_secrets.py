"""Search a snapshot, given on stdin, for secrets known to this machine.

    check_secrets.py store [DIR]    values in the secrets store (run on PVE)
    check_secrets.py containers     container environments (run on a Docker host)

Reports the names of matching variables or files, never their values, and exits
1 on a match. The README has the commands that run it in place.
"""

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

# Shorter values match by chance inside versions and digests.
MINIMUM_LENGTH = 8

# Settings that sit beside credentials but are not secret, unless the name also
# says otherwise (USER_PASSWORD) or the value is a URL holding a login.
NOT_SECRET = re.compile(
    r'(^|_)(USER|USERNAME|HOST|HOSTNAME|URL|PORT|ENDPOINT|IP|ADDRESS(ES)?|PUBLIC_?KEY|REGION|EMAIL|TOPIC)(_|$)', re.I)
SECRET = re.compile(r'PASS|PWD|SECRET|TOKEN|CRED|PRIVATE', re.I)

CREDENTIAL = re.compile(r'PASS|PWD|SECRET|TOKEN|KEY|CRED|AUTH|SALT|PRIVATE|URL|DSN', re.I)


def is_setting(name, value):
    return bool(NOT_SECRET.search(name)) and not SECRET.search(name) and not re.search(r'://[^/]*@', value)


def store_values(folder):
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix == '.pub':
            continue
        text = path.read_text(errors='replace')
        if 'PRIVATE KEY' in text:
            for number, line in enumerate(text.splitlines(), 1):
                if '-----' not in line:
                    yield f'{path.name} line {number}', line.strip()
            continue
        for number, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            match = re.fullmatch(r'(?:export\s+)?([\w.-]+)\s*[=:]\s*(.*)', line)
            if not match:
                yield f'{path.name} line {number}', line
                continue
            name, raw = match.groups()
            try:
                value = ''.join(shlex.split(raw, comments=True))
            except ValueError:
                value = raw.strip('\'" ')
            if is_setting(name, value):
                yield f'{path.name} {name}', None
                continue
            yield f'{path.name} {name}', value
            # A user:password pair is also a leak of the password alone.
            if ':' in value:
                yield f'{path.name} {name} (after the colon)', value.split(':', 1)[1]


def container_values():
    ids = subprocess.run(['docker', 'ps', '-q'], capture_output=True, text=True, check=True).stdout.split()
    for container in ids:
        output = subprocess.run(
            ['docker', 'inspect', '--format', '{{json .Name}} {{json .Config.Env}}', container],
            capture_output=True, text=True, check=True).stdout
        name, environment = output.split(' ', 1)
        for entry in json.loads(environment) or []:
            variable, _, value = entry.partition('=')
            if CREDENTIAL.search(variable):
                yield f'{json.loads(name)} {variable}', None if is_setting(variable, value) else value


def main():
    snapshot = sys.stdin.read()
    if len(json.loads(snapshot)['guests']) < 2:
        sys.exit('the snapshot has no guests to search')
    if sys.argv[1] == 'store':
        values = store_values(Path(sys.argv[2] if len(sys.argv) > 2 else '/zpool/secrets'))
    else:
        values = container_values()
    checked, settings, short, found = 0, [], [], []
    for name, value in values:
        if value is None:
            settings.append(name)
            continue
        if len(value) < MINIMUM_LENGTH:
            short.append(name)
            continue
        checked += 1
        # The snapshot is JSON, so look for the escaped form too.
        if value in snapshot or json.dumps(value)[1:-1] in snapshot:
            found.append(name)
    print(f'{checked} values checked, {len(found)} found')
    if settings:
        print('not secret, skipped: ' + ', '.join(settings))
    if short:
        print('too short to check: ' + ', '.join(short))
    for name in found:
        print(f'FOUND {name}')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
