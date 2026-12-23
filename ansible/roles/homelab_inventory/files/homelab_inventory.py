#!/usr/bin/env python3
"""Write a dated, read-only inventory of PVE, every guest and OPNsense.

Guests are probed with the fixed script in probe.py, through `pct exec` for
containers and the guest agent for VMs. OPNsense is one fixed API request.

A failure is recorded in the snapshot and the rest still complete. The snapshot
is written either way, and the exit status is 1 if anything failed.
"""

import argparse
import base64
import concurrent.futures
import datetime
import http.client
import json
import os
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

SCHEMA = 1
PROBE_PATH = Path('/usr/local/lib/homelab-inventory/probe.py')
PVE_CONFIG = Path('/etc/pve')

PROBE_TIMEOUT = 180
# Longer than the probe's own limit, so that limit is the one that normally
# fires and nothing is left running inside the guest.
TRANSPORT_TIMEOUT = PROBE_TIMEOUT + 30
OUTPUT_LIMIT = 8 * 1024 * 1024
WORKERS = 4
READY_UPTIME = 600

ENVIRONMENT = {
    'PATH': '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
    'LC_ALL': 'C.UTF-8',
}

GUEST_COMMAND = ['timeout', '-k', '5', str(PROBE_TIMEOUT), 'python3', '-I', '-B', '-']

STATUSES = ('ok', 'error', 'not_installed')

# What a probe may return. Anything else in its output is dropped.
SECTIONS = {
    'os': {'id': str, 'version': str, 'codename': str},
    'kernel': {'running': str, 'newest': str, 'reboot_required': bool},
    'packages': [{'name': str, 'architecture': str, 'version': str,
                  'source': str, 'source_version': str}],
    'stale_libraries': [{'process': str, 'libraries': [str]}],
    'containers': [{'name': str, 'image': str, 'image_id': str, 'version': str,
                    'digests': [str]}],
    'apps': [{'name': str, 'status': str, 'version': str, 'error': str}],
    'unpackaged': [str],
    'listening': [{'proto': str, 'address': str, 'port': int, 'process': str,
                   'other_namespace': bool}],
    'nginx': {'http2': bool, 'http3': bool},
    'sshd': {'password_authentication': bool, 'root_password_login': bool},
}

STRING_LIMIT = 500
LIST_LIMIT = 20000


class CollectError(Exception):
    pass


def describe(error):
    """An unforeseen error is named by type only: its message could quote data."""
    return str(error) if isinstance(error, CollectError) else type(error).__name__


# running commands


def run_limited(command, stdin=b'', timeout=TRANSPORT_TIMEOUT, limit=OUTPUT_LIMIT):
    """Run command and return its stdout, refusing to wait or read forever."""
    with tempfile.TemporaryFile() as source:
        source.write(stdin)
        source.seek(0)
        try:
            process = subprocess.Popen(  # pylint: disable=consider-using-with
                command, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=ENVIRONMENT, start_new_session=True,
            )
        except OSError as error:
            raise CollectError(f'{command[0]}: {error.strerror}') from None
    deadline = time.monotonic() + timeout
    output = bytearray()
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                if not selector.select(max(0, deadline - time.monotonic())):
                    raise CollectError('timed out')
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                output += chunk
                if len(output) > limit:
                    raise CollectError(f'output over {limit} bytes')
        try:
            code = process.wait(max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise CollectError('timed out') from None
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        process.stdout.close()
    if code != 0:
        raise CollectError(exit_message(code))
    return bytes(output)


def exit_message(code):
    # 124 and 137 are timeout(1) giving up, politely and by force.
    return 'timed out' if code in (124, 137) else f'exited {code}'


# guests


def list_guests(kind):
    command = {'lxc': 'pct', 'vm': 'qm'}[kind]
    folder = {'lxc': 'lxc', 'vm': 'qemu-server'}[kind]
    guests = []
    for line in run_limited([command, 'list'], timeout=60).decode('utf-8', 'replace').splitlines():
        fields = line.split()
        if len(fields) < 3 or not fields[0].isdigit():
            continue
        # pct prints an optional lock column before the name; qm prints the
        # name second and its status third.
        name, status = (fields[-1], fields[1]) if kind == 'lxc' else (fields[1], fields[2])
        if not is_template(PVE_CONFIG / folder / f'{fields[0]}.conf'):
            guests.append({'id': fields[0], 'kind': kind, 'name': name, 'status': status})
    return guests


def is_template(path):
    try:
        text = path.read_text()
    except OSError:
        # Better to list a guest that turns out to be a template, or to have
        # just been destroyed, than to lose every other guest of its kind.
        return False
    # Sections after the first are snapshots of older configurations.
    current = re.split(r'(?m)^\[', text, maxsplit=1)[0]
    return re.search(r'(?m)^template:\s*1\s*$', current) is not None


def probe_output(guest, script):
    if guest['kind'] == 'host':
        return run_limited(GUEST_COMMAND, script)
    if guest['kind'] == 'lxc':
        return run_limited(['pct', 'exec', guest['id'], '--', *GUEST_COMMAND], script)
    reply = parse_json(run_limited(
        ['qm', 'guest', 'exec', guest['id'], '--pass-stdin', '1',
         '--timeout', str(PROBE_TIMEOUT + 10), '--', *GUEST_COMMAND], script))
    if not isinstance(reply, dict):
        raise CollectError('unexpected guest agent reply')
    # Past its timeout qm succeeds but returns only the PID.
    if not reply.get('exited'):
        raise CollectError('timed out')
    if reply.get('out-truncated'):
        raise CollectError('output cut off by the guest agent')
    if reply.get('exitcode') != 0:
        raise CollectError(exit_message(reply.get('exitcode')))
    return str(reply.get('out-data', '')).encode()


def parse_json(data):
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        raise CollectError('output is not valid JSON') from None


def clean(value, spec):
    """Rebuild untrusted probe output, keeping only what spec describes."""
    if value is None:
        return None
    if isinstance(spec, dict):
        if not isinstance(value, dict):
            raise CollectError('unexpected output')
        return {key: clean(value.get(key), inner) for key, inner in spec.items()}
    if isinstance(spec, list):
        if not isinstance(value, list) or len(value) > LIST_LIMIT:
            raise CollectError('unexpected output')
        return [clean(item, spec[0]) for item in value]
    if type(value) is not spec:  # bool is an int, so isinstance is too loose
        raise CollectError('unexpected output')
    if spec is str:
        return ''.join(c if c.isprintable() else '?' for c in value[:STRING_LIMIT])
    return value


def read_probe(output):
    """Turn probe output into guest fields and a list of error messages."""
    data = parse_json(output)
    if not isinstance(data, dict) or not isinstance(data.get('sections'), dict):
        raise CollectError('unexpected output')
    result, errors = {'sections': {}}, []
    for name, spec in SECTIONS.items():
        value = None
        try:
            state = clean(data['sections'].get(name), {'status': str, 'error': str})
            if state is None or state['status'] not in STATUSES:
                raise CollectError('missing from the probe output')
            if state['status'] == 'ok':
                value = clean(data.get(name), spec)
                if value is None:
                    raise CollectError('missing from the probe output')
        except CollectError as error:
            state = {'status': 'error', 'error': str(error)}
        if state['status'] == 'error':
            errors.append(f"{name}: {state['error']}")
        result['sections'][name] = state
        result[name] = value
    for app in result['apps'] or []:
        if app is None or app['status'] not in STATUSES:
            errors.append('apps: unexpected output')
        elif app['status'] == 'error':
            errors.append(f"app {app['name']}: {app['error']}")
    return result, errors


def collect_guest(guest, script):
    if guest['kind'] != 'host' and guest['status'] != 'running':
        return {**guest, 'errors': []}
    try:
        result, errors = read_probe(probe_output(guest, script))
    except Exception as error:  # pylint: disable=broad-except
        return {**guest, 'status': 'error', 'errors': [describe(error)]}
    return {**guest, 'status': 'partial' if errors else 'ok', 'errors': errors, **result}


# OPNsense


class RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect means the login page, and must not carry the key elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_key(path):
    try:
        text = Path(path).read_text()
    except OSError as error:
        raise CollectError(f'key file: {error.strerror}') from None
    fields = dict(re.findall(r'(?m)^(key|secret)=(\S+)\s*$', text))
    if set(fields) != {'key', 'secret'}:
        raise CollectError('key file needs one key= and one secret= line')
    return fields['key'], fields['secret']


def fetch_firmware(url, key_file):
    credentials = ':'.join(read_key(key_file)).encode()
    request = urllib.request.Request(f'{url}/api/core/firmware/info', headers={
        'Authorization': 'Basic ' + base64.b64encode(credentials).decode(),
    })
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), RefuseRedirect)
    try:
        with opener.open(request, timeout=60) as response:
            body = response.read(OUTPUT_LIMIT + 1)
    except urllib.error.HTTPError as error:
        raise CollectError(f'HTTP {error.code}') from None
    except OSError as error:
        reason = getattr(error, 'reason', error)
        raise CollectError(f'unreachable ({type(reason).__name__})') from None
    except http.client.HTTPException as error:
        raise CollectError(f'broken reply ({type(error).__name__})') from None
    if len(body) > OUTPUT_LIMIT:
        raise CollectError(f'output over {OUTPUT_LIMIT} bytes')
    return parse_json(body)


def read_firmware(data):
    if not isinstance(data, dict):
        raise CollectError('unexpected output')
    version = clean(data.get('product_version'), str)
    if not version:
        raise CollectError('no version in the reply')
    result = {'version': version}
    for source, name in (('package', 'packages'), ('plugin', 'plugins')):
        items = clean(data.get(source), [{'name': str, 'version': str, 'installed': str}])
        if items is None:
            raise CollectError(f'no {name} in the reply')
        result[name] = [
            {'name': item['name'], 'version': item['version']}
            for item in items if item and item['installed'] == '1'
        ]
    if not result['packages']:
        raise CollectError('no installed packages in the reply')
    return result


def collect_opnsense(url, key_file):
    entry = {'id': 'opnsense', 'kind': 'firewall', 'name': 'opnsense'}
    try:
        return {**entry, 'status': 'ok', 'errors': [], **read_firmware(fetch_firmware(url, key_file))}
    except Exception as error:  # pylint: disable=broad-except
        return {**entry, 'status': 'error', 'errors': [describe(error)]}


# snapshot


def collect(script, opnsense_url, opnsense_key_file):
    errors = []
    guests = [{'id': 'pve', 'kind': 'host', 'name': os.uname().nodename, 'status': 'running'}]
    for kind in ('lxc', 'vm'):
        try:
            guests += list_guests(kind)
        except CollectError as error:
            errors.append(f'listing {kind} guests: {error}')
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        firewall = pool.submit(collect_opnsense, opnsense_url, opnsense_key_file)
        results = list(pool.map(lambda guest: collect_guest(guest, script), guests))
        results.append(firewall.result())
    return results, errors


def snapshot_name(now):
    return f'inventory-{now:%Y%m%dT%H%M%SZ}.json'


def snapshot_time(path):
    match = re.fullmatch(r'inventory-(\d{8}T\d{6})Z\.json', path.name)
    if not match:
        return None
    try:
        return datetime.datetime.strptime(match.group(1), '%Y%m%dT%H%M%S').replace(tzinfo=datetime.UTC)
    except ValueError:
        return None


def write_snapshot(directory, snapshot, now):
    """Write under a temporary name, so a reader never sees a partial file."""
    for leftover in directory.glob('.inventory-*.tmp'):
        leftover.unlink()
    target = directory / snapshot_name(now)
    descriptor, temporary = tempfile.mkstemp(prefix='.inventory-', suffix='.tmp', dir=directory)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            json.dump(snapshot, handle, separators=(',', ':'))
            handle.flush()
            os.fchmod(handle.fileno(), 0o644)
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return target


def prune(directory, now, keep_days):
    cutoff = now - datetime.timedelta(days=keep_days)
    for path in directory.glob('inventory-*.json'):
        taken = snapshot_time(path)
        if taken and taken < cutoff:
            path.unlink()


def wait_until_ready():
    """After a boot, started guests are not ready ones: agents, Docker and the
    reverse proxy are still coming up."""
    uptime = float(Path('/proc/uptime').read_text().split()[0])
    if uptime < READY_UPTIME:
        time.sleep(READY_UPTIME - uptime)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--keep-days', type=int, default=30)
    parser.add_argument('--opnsense-url', required=True)
    parser.add_argument('--opnsense-key-file', required=True)
    parser.add_argument('--probe', type=Path, default=PROBE_PATH)
    args = parser.parse_args()

    script = args.probe.read_bytes()
    wait_until_ready()
    now = datetime.datetime.now(datetime.UTC)
    guests, errors = collect(script, args.opnsense_url, args.opnsense_key_file)
    target = write_snapshot(args.output_dir, {
        'schema': SCHEMA,
        'collected_at': f'{now:%Y-%m-%dT%H:%M:%SZ}',
        'errors': errors,
        'guests': guests,
    }, now)
    prune(args.output_dir, now, args.keep_days)

    problems = errors + [f"{g['id']} {g['name']}: {e}" for g in guests for e in g['errors']]
    print(f'wrote {target}: {len(guests)} entries, {len(problems)} error(s)')
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
