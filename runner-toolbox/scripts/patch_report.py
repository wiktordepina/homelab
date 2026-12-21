#!/usr/bin/env python3
"""
patch_report.py - Read-only patch-drift report for the whole fleet.

Probes every guest declared under config/ (plus the PVE host) over SSH,
compares running container images with their registries and pinned
components with their upstream releases, and prints a Markdown report on
stdout. Nothing on any host is changed.

Usage:
    patch_report.py [--repo DIR] [--pve ADDR] [--run-url URL] [--notify]
                    [--only NAME ...] [--ssh-option OPT ...]

--notify posts a one-screen summary to ntfy; it needs NTFY_HOST and
NTFY_CREDS in the environment. Progress and errors go to stderr.
"""

import argparse
import base64
import concurrent.futures
import datetime
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

# Runs on the target with bash. Every line is key=value so the parser does not
# care which sections a host lacks (no apt, no docker, no /boot).
PROBE = r"""
set +e
. /etc/os-release 2>/dev/null
echo "os=${VERSION_CODENAME:-${ID:-unknown}}"
echo "virt=$(systemd-detect-virt 2>/dev/null || echo none)"
if command -v apt-get >/dev/null 2>&1; then
  newest=$(stat -c %Y /var/lib/apt/lists/*Release 2>/dev/null | sort -n | tail -1)
  echo "lists_age=$(( $(date +%s) - ${newest:-0} ))"
  LC_ALL=C apt list --upgradable 2>/dev/null | grep / | sed 's/^/pkg=/'
fi
[ -f /var/run/reboot-required ] && echo "reboot=1"
echo "kernel_running=$(uname -r)"
ls /boot/vmlinuz-* 2>/dev/null | sed 's|^/boot/vmlinuz-||' | sort -V | tail -1 | sed 's/^/kernel_newest=/'
for p in /proc/[0-9]*; do
  libs=$(grep -oE '[^/ ]+\.so[^ /]* \(deleted\)$' "$p/maps" 2>/dev/null | sed 's/ (deleted)$//' | sort -u)
  [ -n "$libs" ] && { echo "stale=$(cat "$p/comm" 2>/dev/null)"; echo "$libs" | sed 's/^/stalelib=/'; }
done | sort -u
if command -v docker >/dev/null 2>&1; then
  for c in $(docker ps -q 2>/dev/null); do
    docker inspect --format '{{.Name}}|{{.Config.Image}}|{{.Image}}' "$c" | while IFS='|' read -r n ref id; do
      echo "ctr=${n#/}|${ref}|$(docker image inspect --format '{{join .RepoDigests ","}}' "$id")"
    done
  done
fi
"""

MANIFEST_ACCEPT = ', '.join([
    'application/vnd.oci.image.index.v1+json',
    'application/vnd.docker.distribution.manifest.list.v2+json',
    'application/vnd.oci.image.manifest.v1+json',
    'application/vnd.docker.distribution.manifest.v2+json',
])

LISTS_STALE_SECONDS = 2 * 86400


def log(message):
    print(message, file=sys.stderr, flush=True)


def http_get(url, headers=None, method='GET', timeout=20):
    request = urllib.request.Request(url, headers=headers or {}, method=method)
    return urllib.request.urlopen(request, timeout=timeout)


# ─── inventory ─────────────────────────────────────────────────────


def inventory(repo, pve_address):
    hosts = []
    for kind in ('lxc', 'vm'):
        for path in sorted((repo / 'config' / kind).glob('*.yaml')):
            vmid = path.stem
            # Apply runners are reshaped only through the bootstrap and are
            # not reachable with the fleet key.
            if kind == 'lxc' and re.fullmatch(r'6\d\d', vmid):
                continue
            config = yaml.safe_load(path.read_text())['terraform']
            hosts.append({
                'name': f"{vmid} {config['hostname']}",
                'address': config['ip_address'].split('/')[0],
                'user': 'root',
            })
    hosts.append({'name': 'pve', 'address': pve_address, 'user': 'root'})
    for path in sorted((repo / 'config' / 'external-hosts').glob('*.yml')):
        identity = yaml.safe_load(path.read_text())['identity']
        hosts.append({
            'name': path.stem,
            'address': identity['ip'],
            'user': identity.get('ssh_user', 'root'),
        })
    return hosts


# ─── host probe ────────────────────────────────────────────────────


def probe(host, ssh_options):
    command = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10']
    for option in ssh_options:
        command += ['-o', option]
    command += [f"{host['user']}@{host['address']}", 'bash -s']
    try:
        result = subprocess.run(
            command, input=PROBE, capture_output=True, text=True, timeout=120,
        )
    except subprocess.TimeoutExpired:
        return {**host, 'error': 'probe timed out'}
    if result.returncode == 255:
        detail = result.stderr.strip().splitlines()
        return {**host, 'error': detail[-1] if detail else 'ssh failed'}

    facts = {'pkgs': [], 'stale': [], 'stalelib': [], 'containers': []}
    for line in result.stdout.splitlines():
        key, _, value = line.partition('=')
        if key == 'pkg':
            facts['pkgs'].append(parse_pkg(value))
        elif key in ('stale', 'stalelib'):
            facts[key].append(value)
        elif key == 'ctr':
            name, ref, digests = (value.split('|') + ['', ''])[:3]
            facts['containers'].append({
                'name': name,
                'ref': ref,
                'digests': {d.split('@', 1)[1] for d in digests.split(',') if '@' in d},
            })
        elif key:
            facts[key] = value
    return {**host, **facts}


def parse_pkg(line):
    # libzstd1/bookworm-security,bookworm-updates 1.5.4+dfsg2-5+deb12u1 amd64 [upgradable from: ...]
    name, _, rest = line.partition('/')
    suites = rest.split(' ', 1)[0]
    return {'name': name, 'security': '-security' in suites}


# ─── registries ────────────────────────────────────────────────────


def parse_image_ref(ref):
    """Split an image reference into (registry host, repository, tag).

    Returns None for digest-pinned references, which cannot drift.
    """
    if '@' in ref:
        return None
    name, tag = ref, 'latest'
    if ':' in ref.rsplit('/', 1)[-1]:
        name, tag = ref.rsplit(':', 1)
    first = name.split('/', 1)[0]
    if '/' in name and ('.' in first or ':' in first or first == 'localhost'):
        registry, repository = name.split('/', 1)
    else:
        registry, repository = 'docker.io', name
    if registry == 'docker.io':
        registry = 'registry-1.docker.io'
        if '/' not in repository:
            repository = f'library/{repository}'
    return registry, repository, tag


def bearer_token(challenge):
    params = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
    realm = params.pop('realm')
    query = urllib.parse.urlencode({k: v for k, v in params.items() if k in ('service', 'scope')})
    with http_get(f'{realm}?{query}') as response:
        body = json.load(response)
    return body.get('token') or body.get('access_token')


def registry_digest(registry, repository, tag):
    url = f'https://{registry}/v2/{repository}/manifests/{tag}'
    headers = {'Accept': MANIFEST_ACCEPT}
    try:
        response = http_get(url, headers, method='HEAD')
    except urllib.error.HTTPError as error:
        challenge = error.headers.get('WWW-Authenticate', '')
        if error.code != 401 or not challenge.lower().startswith('bearer'):
            raise
        headers['Authorization'] = f'Bearer {bearer_token(challenge)}'
        response = http_get(url, headers, method='HEAD')
    with response:
        digest = response.headers.get('Docker-Content-Digest')
    if not digest:
        raise RuntimeError('registry returned no digest')
    return digest


def check_images(results):
    refs = {c['ref'] for r in results for c in r.get('containers', [])}
    remote = {}

    def lookup(ref):
        parsed = parse_image_ref(ref)
        # A full x.y.z tag does not move, so its digest cannot drift; such
        # pins are compared with upstream through the pins manifest instead.
        if parsed is None or re.search(r'\d+\.\d+\.\d+', parsed[2]):
            return ref, ('pinned', None)
        try:
            return ref, ('ok', registry_digest(*parsed))
        except Exception as error:  # pylint: disable=broad-except
            return ref, ('error', str(error))

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for ref, outcome in pool.map(lookup, sorted(refs)):
            remote[ref] = outcome

    rows = []
    for result in results:
        for container in result.get('containers', []):
            state, value = remote[container['ref']]
            if state == 'pinned':
                continue
            if state == 'error':
                status = f'registry lookup failed: {value}'
            elif not container['digests']:
                status = 'no registry digest locally (built on the host?)'
            elif value in container['digests']:
                continue
            else:
                status = 'newer image on the registry'
            rows.append((result['name'], container['name'], container['ref'], status))
    return rows


# ─── pins ──────────────────────────────────────────────────────────


def version_key(version):
    return [int(part) for part in re.findall(r'\d+', version)]


def latest_release(pin):
    headers = {'Accept': 'application/json', 'User-Agent': 'homelab-patch-report'}
    if pin['source'] == 'github':
        url = f"https://api.github.com/repos/{pin['repo']}/releases/latest"
        if os.environ.get('GITHUB_TOKEN'):
            headers['Authorization'] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    elif pin['source'] == 'forgejo':
        url = f"{pin['host']}/api/v1/repos/{pin['repo']}/releases/latest"
    else:
        raise ValueError(f"unknown source {pin['source']!r}")
    with http_get(url, headers) as response:
        tag = json.load(response)['tag_name']
    match = re.search(pin.get('tag', r'^v?(.+)$'), tag)
    if not match:
        raise ValueError(f'tag {tag!r} does not match the tag pattern')
    return match.group(1)


def check_pins(repo):
    manifest = yaml.safe_load((repo / 'config' / 'patching' / 'upstreams.yaml').read_text())

    def evaluate(pin):
        try:
            match = re.search(pin['pattern'], (repo / pin['file']).read_text())
            if not match:
                return pin['name'], None, None, f"pattern not found in {pin['file']}"
            current = match.group(1)
            return pin['name'], current, latest_release(pin), None
        except Exception as error:  # pylint: disable=broad-except
            return pin['name'], None, None, str(error)

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        return list(pool.map(evaluate, manifest['pins']))


# ─── report ────────────────────────────────────────────────────────


def host_findings(result):
    findings = {}
    security = sorted(p['name'] for p in result['pkgs'] if p['security'])
    other = [p for p in result['pkgs'] if not p['security']]
    if security:
        findings['security'] = security
    if other:
        findings['other'] = len(other)
    age = int(result.get('lists_age', 0) or 0)
    if 'lists_age' in result and age > LISTS_STALE_SECONDS:
        findings['lists'] = f'{age // 86400}d old'
    newest, running = result.get('kernel_newest'), result.get('kernel_running')
    if result.get('virt') != 'lxc' and newest and running and newest != running:
        findings['kernel'] = f'{running} running, {newest} installed'
    if result.get('reboot'):
        findings['reboot'] = True
    if result['stale']:
        findings['stale'] = (result['stalelib'], result['stale'])
    return findings


def render(results, image_rows, pin_rows, now):
    reachable = [r for r in results if 'error' not in r]
    unreachable = [r for r in results if 'error' in r]
    drift = {r['name']: host_findings(r) for r in reachable}
    behind = [p for p in pin_rows if p[3] is None and version_key(p[2]) > version_key(p[1])]
    pin_errors = [p for p in pin_rows if p[3] is not None]

    summary = {
        'security': sum(1 for f in drift.values() if 'security' in f),
        'restart': sum(1 for f in drift.values() if 'stale' in f or 'reboot' in f or 'kernel' in f),
        'images': sum(1 for row in image_rows if row[3] == 'newer image on the registry'),
        'pins': len(behind),
        'unreachable': len(unreachable),
    }

    lines = [f'# Patch drift, {now:%Y-%m-%d %H:%M} UTC', '']
    lines += [
        f"- **{summary['security']}** host(s) with pending security updates",
        f"- **{summary['restart']}** host(s) needing a service restart or reboot",
        f"- **{summary['images']}** container(s) behind their registry tag",
        f"- **{summary['pins']}** pinned component(s) behind upstream",
        f"- **{summary['unreachable']}** host(s) unreachable",
        '',
    ]

    lines += ['## Hosts', '', '| Host | OS | Security | Other | Restart / reboot | Notes |', '|---|---|---|---|---|---|']
    clean = []
    for result in reachable:
        findings = drift[result['name']]
        if not findings:
            clean.append(result['name'])
            continue
        restart = []
        if 'kernel' in findings:
            restart.append(f"kernel: {findings['kernel']}")
        if 'reboot' in findings:
            restart.append('reboot-required')
        if 'stale' in findings:
            libs, processes = findings['stale']
            restart.append(
                f"replaced libs still loaded ({', '.join(libs[:5])}{', ...' if len(libs) > 5 else ''}) "
                f"by {len(processes)} process(es): {', '.join(processes[:6])}"
            )
        security = findings.get('security', [])
        security_cell = f"{len(security)}: {', '.join(security[:6])}" if security else ''
        notes = f"apt lists {findings['lists']}" if 'lists' in findings else ''
        lines.append(
            f"| {result['name']} | {result.get('os', '')} | {security_cell} | "
            f"{findings.get('other', '')} | {'<br>'.join(restart)} | {notes} |"
        )
    if clean:
        lines += ['', f"Clean: {', '.join(clean)}"]
    lines.append('')

    lines += ['## Container images', '']
    if image_rows:
        lines += ['| Host | Container | Image | Status |', '|---|---|---|---|']
        lines += [f'| {h} | {c} | `{ref}` | {s} |' for h, c, ref, s in image_rows]
    else:
        lines.append('Every running container matches its registry tag.')
    lines.append('')

    lines += ['## Pinned components', '']
    if behind:
        lines += ['| Component | Pinned | Upstream |', '|---|---|---|']
        lines += [f'| {name} | {current} | {latest} |' for name, current, latest, _ in behind]
    else:
        lines.append('Every pin matches its latest upstream release.')
    if pin_errors:
        lines += ['', 'Could not check: ' + '; '.join(f'{name} ({error})' for name, _, _, error in pin_errors)]
    lines.append('')

    if unreachable:
        lines += ['## Unreachable', '']
        lines += [f"- {r['name']} ({r['address']}): {r['error']}" for r in unreachable]
        lines.append('')

    return '\n'.join(lines), summary


def notify(summary, run_url):
    host, creds = os.environ.get('NTFY_HOST'), os.environ.get('NTFY_CREDS')
    if not host or not creds:
        log('NTFY_HOST or NTFY_CREDS unset; not notifying')
        return
    body = '\n'.join([
        f"{summary['security']} host(s) with pending security updates",
        f"{summary['restart']} need a restart or reboot",
        f"{summary['images']} container(s) behind their tag",
        f"{summary['pins']} pin(s) behind upstream",
        f"{summary['unreachable']} unreachable",
    ])
    drifted = summary['security'] or summary['images'] or summary['pins']
    headers = {
        'Title': 'Patch drift report',
        'Tags': 'warning' if drifted else 'white_check_mark',
        'Authorization': 'Basic ' + base64.b64encode(creds.encode()).decode(),
    }
    if run_url:
        headers['Actions'] = f'view, Open report, {run_url}, clear=true'
    request = urllib.request.Request(
        f'{host}/gh-worker', data=body.encode(), headers=headers, method='POST',
    )
    with urllib.request.urlopen(request, timeout=20):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--repo', type=Path, default=Path('/build'))
    parser.add_argument('--pve', default='192.168.200.100')
    parser.add_argument('--run-url', default='')
    parser.add_argument('--notify', action='store_true')
    parser.add_argument('--only', nargs='*', help='probe only hosts whose name starts with one of these')
    parser.add_argument('--ssh-option', action='append', default=[])
    args = parser.parse_args()

    hosts = inventory(args.repo, args.pve)
    if args.only:
        hosts = [h for h in hosts if any(h['name'].startswith(o) for o in args.only)]

    log(f'probing {len(hosts)} host(s)')
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda h: probe(h, args.ssh_option), hosts))

    log('checking container images')
    image_rows = check_images(results)
    log('checking pinned components')
    pin_rows = check_pins(args.repo)

    report, summary = render(results, image_rows, pin_rows, datetime.datetime.now(datetime.UTC))
    print(report)
    if args.notify:
        notify(summary, args.run_url)


if __name__ == '__main__':
    main()
