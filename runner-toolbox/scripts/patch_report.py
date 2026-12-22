#!/usr/bin/env python3
"""
patch_report.py - Read-only patch-drift report for the whole fleet.

Probes every guest declared under config/ (plus the PVE host) over SSH,
compares running container images with their registries and pinned
components with their upstream releases, and prints a Markdown report on
stdout. Nothing on any host is changed.

Usage:
    patch_report.py [--repo DIR] [--pve ADDR] [--run-url URL] [--notify]
                    [--counts-only] [--only NAME ...] [--ssh-option OPT ...]

--notify posts a compact digest to ntfy; it needs NTFY_HOST and NTFY_CREDS
in the environment. --counts-only prints totals instead of the full report:
the GitHub repository is public, and so are its job summaries and logs, so
the scheduled run must never print which host is missing which fix.
Progress and errors go to stderr.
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
  # List files carry the mirror's Last-Modified, so prefer the stamp APT
  # writes after a successful update where the periodic timers run.
  newest=$(stat -c %Y /var/lib/apt/periodic/update-success-stamp /var/lib/apt/lists/*Release 2>/dev/null | sort -n | tail -1)
  [ -n "$newest" ] && echo "lists_age=$(( $(date +%s) - newest ))"
  LC_ALL=C apt list --upgradable 2>/dev/null | grep / | sed 's/^/pkg=/'
fi
[ -f /var/run/reboot-required ] && echo "reboot=1"
echo "kernel_running=$(uname -r)"
ls /boot/vmlinuz-* 2>/dev/null | sed 's|^/boot/vmlinuz-||' | sort -V | tail -1 | sed 's/^/kernel_newest=/'
# On PVE /proc also holds every LXC's processes; only count this host's own.
own_ns=$(readlink /proc/1/ns/pid)
for p in /proc/[0-9]*; do
  [ "$(readlink "$p/ns/pid" 2>/dev/null)" = "$own_ns" ] || continue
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

# Apply runners are reshaped only through the bootstrap, and the fleet key is
# not authorised on them.
NOT_PROBED = '600-699'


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
            if kind == 'lxc' and re.fullmatch(r'6\d\d', vmid):
                continue
            config = yaml.safe_load(path.read_text())['terraform']
            if not config.get('start_on_boot', False):
                continue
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
    """Split an image reference into (registry host, repository, tag, digest).

    digest is the pinned digest of a tag@digest reference, else None. Returns
    None for a bare repo@digest reference, which has no tag to compare with.
    """
    ref, _, digest = ref.partition('@')
    last = ref.rsplit('/', 1)[-1]
    if digest and ':' not in last:
        return None
    name, tag = ref, 'latest'
    if ':' in last:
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
    return registry, repository, tag, digest or None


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
        if parsed is None:
            return ref, ('pinned', None)
        registry, repository, tag, pinned = parsed
        # A bare x.y.z tag is treated as fixed; its version is compared with
        # upstream through the pins manifest. A tag@digest pin is checked
        # here too, because upstream rebuilds a tag in place for base-image
        # security fixes and the pin would never see them.
        if not pinned and re.search(r'\d+\.\d+\.\d+', tag):
            return ref, ('pinned', None)
        try:
            current = registry_digest(registry, repository, tag)
        except Exception as error:  # pylint: disable=broad-except
            return ref, ('error', str(error))
        if pinned:
            return ref, ('rebuilt' if current != pinned else 'pinned', None)
        return ref, ('ok', current)

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for ref, outcome in pool.map(lookup, sorted(refs)):
            remote[ref] = outcome

    rows = []
    for result in results:
        for container in result.get('containers', []):
            state, value = remote[container['ref']]
            if state == 'pinned':
                continue
            if state == 'rebuilt':
                status = 'tag rebuilt upstream since the pinned digest'
            elif state == 'error':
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
        # Unauthenticated calls share a 60-an-hour budget per public IP.
        if os.environ.get('GITHUB_TOKEN'):
            headers['Authorization'] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    elif pin['source'] == 'forgejo':
        url = f"{pin['host']}/api/v1/repos/{pin['repo']}/releases/latest"
    elif pin['source'] == 'dockerhub':
        return latest_dockerhub_tag(pin, headers)
    else:
        raise ValueError(f"unknown source {pin['source']!r}")
    with http_get(url, headers) as response:
        tag = json.load(response)['tag_name']
    match = re.search(pin.get('tag', r'^v?(.+)$'), tag)
    if not match:
        raise ValueError(f'tag {tag!r} does not match the tag pattern')
    return match.group(1)


def latest_dockerhub_tag(pin, headers):
    """Newest tag matching the pin's tag pattern, for images with no releases.

    The pattern must match a whole tag, so a line such as 16.x is followed
    without jumping to the next major or to a variant like 16.16-alpine.
    """
    query = urllib.parse.urlencode({'page_size': 100, 'name': pin.get('name_filter', '')})
    url = f"https://hub.docker.com/v2/repositories/{pin['repo']}/tags?{query}"
    with http_get(url, headers) as response:
        names = [result['name'] for result in json.load(response)['results']]
    if 'tag' not in pin:
        raise ValueError('a dockerhub pin needs a tag pattern')
    versions = [m.group(1) for m in (re.fullmatch(pin['tag'], n) for n in names) if m]
    if not versions:
        raise ValueError('no tag matches the tag pattern')
    return max(versions, key=version_key)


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
        'images': sum(1 for row in image_rows if row[3].startswith(('newer image', 'tag rebuilt'))),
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
                f"by {', '.join(processes[:6])}{', ...' if len(processes) > 6 else ''}"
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

    lines += [f'Not probed: apply runners ({NOT_PROBED}), which the fleet key cannot reach, and guests with `start_on_boot: false`.', '']

    return '\n'.join(lines), summary, digest(drift, image_rows, behind, unreachable)


def short(name):
    return name.split(' ', 1)[0]


def digest(drift, image_rows, behind, unreachable):
    """Compact Markdown for ntfy, which caps a message at 4 KiB."""
    parts = []
    security = [f"{short(h)} ({len(f['security'])})" for h, f in drift.items() if 'security' in f]
    if security:
        parts.append('**Security pending:** ' + ', '.join(security))
    kernel = [short(h) for h, f in drift.items() if 'kernel' in f]
    if kernel:
        parts.append('**Kernel reboot:** ' + ', '.join(kernel))
    restart = [short(h) for h, f in drift.items() if 'stale' in f or 'reboot' in f]
    if restart:
        parts.append(f'**Restart debt ({len(restart)}):** ' + ', '.join(restart))
    lists = [f"{short(h)} ({f['lists']})" for h, f in drift.items() if 'lists' in f]
    if lists:
        parts.append('**Stale apt lists:** ' + ', '.join(lists))
    by_host = {}
    for host, container, _, status in image_rows:
        mark = {'newer image on the registry': '', 'tag rebuilt upstream since the pinned digest': ' (rebuilt)'}.get(status, ' (lookup failed)')
        by_host.setdefault(short(host), []).append(container + mark)
    if by_host:
        parts.append('**Images behind:** ' + '; '.join(f"{h}: {', '.join(c)}" for h, c in by_host.items()))
    if behind:
        parts.append('**Pins behind:** ' + ', '.join(f'{n} {c} → {l}' for n, c, l, _ in behind))
    if unreachable:
        parts.append('**Unreachable:** ' + ', '.join(short(r['name']) for r in unreachable))
    text = '\n\n'.join(parts) or 'Nothing behind.'
    encoded = text.encode()
    if len(encoded) > 3900:
        text = encoded[:3900].decode(errors='ignore') + '\n\n… truncated; run ./run/patch-report for the rest.'
    return text


def counts(summary, now):
    return '\n'.join([
        f'# Patch drift, {now:%Y-%m-%d %H:%M} UTC',
        '',
        f"- {summary['security']} host(s) with pending security updates",
        f"- {summary['restart']} host(s) needing a service restart or reboot",
        f"- {summary['images']} container(s) behind their registry tag",
        f"- {summary['pins']} pinned component(s) behind upstream",
        f"- {summary['unreachable']} host(s) unreachable",
        '',
        'The detail went to ntfy. This repository is public, so the full report',
        'is only printed locally: run `./run/patch-report` from a workstation.',
    ])


def notify(summary, body, run_url):
    host, creds = os.environ.get('NTFY_HOST'), os.environ.get('NTFY_CREDS')
    if not host or not creds:
        raise RuntimeError('NTFY_HOST or NTFY_CREDS unset; cannot notify')
    # An unreachable host is a failed probe, not a clean one.
    drifted = summary['security'] or summary['images'] or summary['pins'] or summary['unreachable']
    headers = {
        'Title': 'Patch drift report',
        'Tags': 'warning' if drifted else 'white_check_mark',
        'Markdown': 'yes',
        'Authorization': 'Basic ' + base64.b64encode(creds.encode()).decode(),
    }
    if run_url:
        headers['Actions'] = f'view, Open run, {run_url}, clear=true'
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
    parser.add_argument('--counts-only', action='store_true')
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

    now = datetime.datetime.now(datetime.UTC)
    report, summary, compact = render(results, image_rows, pin_rows, now)
    print(counts(summary, now) if args.counts_only else report)
    if args.notify:
        notify(summary, compact, args.run_url)


if __name__ == '__main__':
    main()
