"""Read-only inventory probe, piped into each guest and run on PVE itself.

Prints one JSON object. Every section carries its own status, so a failed
section is never mistaken for an empty one. Errors name the command and its exit
code but never quote its output, which could contain configuration.

Runs with the guest's own Python (3.11 or newer) and the standard library only.
"""

import glob
import json
import os
import re
import shutil
import subprocess
import sys

COMMAND_TIMEOUT = 30
ENVIRONMENT = {
    'PATH': '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
    'LC_ALL': 'C.UTF-8',
}

VERSION = r'v?([0-9][0-9A-Za-z.+~-]*)'

# Software installed outside Debian packages. `path` decides whether the app is
# installed. The version comes from `args` (run on path), `read` (a file) or
# `link` (the target of a symlink), matched with `pattern`. `tree` is a
# directory whose programs all belong to the app.
APPS = [
    {'name': 'pihole-core', 'path': '/etc/pihole/versions', 'read': True,
     'pattern': r'(?m)^CORE_VERSION=' + VERSION},
    {'name': 'pihole-web', 'path': '/etc/pihole/versions', 'read': True,
     'pattern': r'(?m)^WEB_VERSION=' + VERSION},
    {'name': 'pihole-ftl', 'path': '/usr/bin/pihole-FTL', 'args': ['--version'],
     'pattern': VERSION},
    {'name': 'signum-miner', 'path': '/etc/signum-miner/signum-miner',
     'args': ['--version'], 'pattern': 'signum-miner ' + VERSION},
    {'name': 'prometheus', 'path': '/etc/prometheus/prometheus',
     'args': ['--version'], 'pattern': 'version ' + VERSION},
    {'name': 'grafana', 'path': '/etc/graphana/bin/grafana',
     'args': ['--version'], 'pattern': 'version ' + VERSION},
    {'name': 'graphite_exporter', 'path': '/etc/graphite_exporter/graphite_exporter',
     'args': ['--version'], 'pattern': 'version ' + VERSION},
    {'name': 'node_exporter', 'path': '/etc/node_exporter/node_exporter',
     'args': ['--version'], 'pattern': 'version ' + VERSION},
    {'name': 'telegraf', 'path': '/etc/telegraf/telegraf',
     'args': ['--version'], 'pattern': 'Telegraf ' + VERSION},
    {'name': 'forgejo', 'path': '/usr/local/bin/forgejo',
     'args': ['--version'], 'pattern': 'version ' + VERSION},
    {'name': 'forgejo-runner', 'path': '/usr/local/bin/forgejo-runner',
     'args': ['--version'], 'pattern': 'version ' + VERSION},
    {'name': 'certbot', 'path': '/opt/certbot/bin/certbot',
     'args': ['--version'], 'pattern': 'certbot ' + VERSION},
    # Running the listener would write to its log directory. Its self-updater
    # points bin at a directory named after the version.
    {'name': 'github-actions-runner', 'path': '/home/runner/actions-runner/bin',
     'link': True, 'pattern': r'bin\.' + VERSION + '$',
     'tree': '/home/runner/actions-runner'},
]


class NotInstalled(Exception):
    pass


class ProbeError(Exception):
    pass


def run(command, stderr=subprocess.DEVNULL):
    name = os.path.basename(command[0])
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr,
            env=ENVIRONMENT, timeout=COMMAND_TIMEOUT, check=False,
        )
    except subprocess.TimeoutExpired:
        raise ProbeError(f'{name} timed out') from None
    except OSError as error:
        raise ProbeError(f'{name}: {error.strerror}') from None
    if result.returncode != 0:
        raise ProbeError(f'{name} exited {result.returncode}')
    return result.stdout.decode('utf-8', 'replace')


def require(command):
    if shutil.which(command, path=ENVIRONMENT['PATH']) is None:
        raise NotInstalled


def read(path):
    with open(path, encoding='utf-8', errors='replace') as handle:
        return handle.read()


# processes


def in_namespace(pid, namespace):
    """Whether pid shares PID 1's namespace.

    PVE sees every container's processes in /proc, and a Docker host sees its
    containers'. Those belong to another entry in the inventory.
    """
    try:
        return os.readlink(f'/proc/{pid}/ns/pid') == namespace
    except OSError:
        return False


def own_pids():
    namespace = os.readlink('/proc/1/ns/pid')
    return [p for p in os.listdir('/proc') if p.isdigit() and in_namespace(p, namespace)]


def path_forms(path):
    """The names dpkg may record a file under on a merged-/usr system."""
    forms = {path}
    if re.match(r'/usr/(bin|sbin|lib\w*)/', path):
        forms.add(path[len('/usr'):])
    elif re.match(r'/(bin|sbin|lib\w*)/', path):
        forms.add('/usr' + path)
    return forms


def packaged_paths(paths):
    """The subset of paths owned by a Debian package."""
    wanted = {form: path for path in paths for form in path_forms(path)}
    owned = set()
    lists = glob.glob('/var/lib/dpkg/info/*.list')
    if not lists:
        raise ProbeError('no dpkg file lists')
    for name in lists:
        with open(name, encoding='utf-8', errors='replace') as handle:
            for line in handle:
                path = wanted.get(line.rstrip('\n'))
                if path:
                    owned.add(path)
    return owned


# sections


def section_os():
    fields = dict(re.findall(r'(?m)^(\w+)="?([^"\n]*)"?$', read('/etc/os-release')))
    if 'ID' not in fields:
        raise ProbeError('os-release has no ID')
    return {
        'id': fields['ID'],
        'version': fields.get('VERSION_ID'),
        'codename': fields.get('VERSION_CODENAME'),
    }


def version_key(text):
    return [int(part) for part in re.findall(r'\d+', text)]


def section_kernel():
    installed = [p[len('/boot/vmlinuz-'):] for p in glob.glob('/boot/vmlinuz-*')]
    return {
        'running': os.uname().release,
        'newest': max(installed, key=version_key, default=None),
        'reboot_required': os.path.exists('/run/reboot-required'),
    }


def section_packages():
    fields = ['db:Status-Abbrev', 'Package', 'Architecture', 'Version',
              'source:Package', 'source:Version']
    output = run(['dpkg-query', '-W', '-f', '\\t'.join('${%s}' % f for f in fields) + '\\n'])
    packages = []
    for line in output.splitlines():
        status, name, architecture, version, source, source_version = line.split('\t')
        # The second letter is the current state: "c" is removed with its
        # configuration left behind, "n" is not installed.
        if status[1] in 'cn':
            continue
        packages.append({
            'name': name, 'architecture': architecture, 'version': version,
            'source': source, 'source_version': source_version,
        })
    if not packages:
        raise ProbeError('dpkg-query listed no packages')
    return packages


def section_stale_libraries():
    stale = {}
    for pid in own_pids():
        try:
            maps, name = read(f'/proc/{pid}/maps'), read(f'/proc/{pid}/comm').strip()
        except OSError:
            continue
        libraries = re.findall(r'(?m)([^/\s]+\.so[^/\s]*) \(deleted\)$', maps)
        if libraries:
            stale.setdefault(name, set()).update(libraries)
    return [{'process': name, 'libraries': sorted(stale[name])} for name in sorted(stale)]


CONTAINER_FORMAT = (
    '{"name":{{json .Name}},"image":{{json .Config.Image}},"image_id":{{json .Image}},'
    '"version":{{json (index .Config.Labels "org.opencontainers.image.version")}}}'
)


def section_containers():
    require('docker')
    ids = run(['docker', 'ps', '-q', '--no-trunc']).split()
    containers = []
    for container_id in ids:
        try:
            output = run(['docker', 'inspect', '--format', CONTAINER_FORMAT, container_id])
        except ProbeError:
            # A short-lived CI container can exit between the two commands.
            if container_id not in run(['docker', 'ps', '-q', '--no-trunc']).split():
                continue
            raise
        container = json.loads(output)
        container['name'] = container['name'].lstrip('/')
        digests = json.loads(run([
            'docker', 'image', 'inspect', '--format', '{{json .RepoDigests}}', container['image_id'],
        ]))
        container['digests'] = digests or []
        containers.append(container)
    return containers


def app_version(app):
    if app.get('read'):
        text = read(app['path'])
    elif app.get('link'):
        text = os.readlink(app['path'])
    else:
        text = run([app['path'], *app['args']], stderr=subprocess.STDOUT)
    match = re.search(app['pattern'], text)
    if not match:
        raise ProbeError('no version found')
    return match.group(1)


def section_apps():
    apps = []
    for app in APPS:
        entry = {'name': app['name'], 'status': 'ok', 'version': None, 'error': None}
        if not os.path.lexists(app['path']):
            entry['status'] = 'not_installed'
        else:
            try:
                entry['version'] = app_version(app)
            except (ProbeError, OSError) as error:
                entry.update(status='error', error=describe(error))
        apps.append(entry)
    return apps


def belongs_to_app(path):
    for app in APPS:
        if 'tree' in app and path.startswith(app['tree'] + '/'):
            return True
        if 'args' in app and path == os.path.realpath(app['path']):
            return True
    return False


def section_unpackaged():
    running = set()
    for pid in own_pids():
        try:
            path = os.readlink(f'/proc/{pid}/exe')
        except OSError:
            # Kernel threads have no program, and processes come and go.
            continue
        running.add(path.removesuffix(' (deleted)'))
    unknown = running - packaged_paths(running)
    return sorted(path for path in unknown if not belongs_to_app(path))


def parse_listener(line):
    fields = line.split()
    address, _, port = fields[4].rpartition(':')
    match = re.search(r'\(\("([^"]*)",pid=(\d+)', line)
    return {
        'proto': fields[0], 'address': address.strip('[]'), 'port': int(port),
        'process': match.group(1) if match else None,
    }, match.group(2) if match else None


def section_listening():
    namespace = os.readlink('/proc/1/ns/pid')
    listening = []
    for line in run(['ss', '-Hltnup']).splitlines():
        entry, pid = parse_listener(line)
        # A host-network container's port is reachable on this host, so keep
        # the port but not the name of a process that isn't this host's own.
        entry['other_namespace'] = pid is not None and not in_namespace(pid, namespace)
        if entry['other_namespace']:
            entry['process'] = None
        if entry not in listening:
            listening.append(entry)
    return listening


def nginx_facts(config):
    lines = [line.split('#', 1)[0] for line in config.splitlines()]
    return {
        'nginx.http2': any(
            re.match(r'\s*(http2\s+on\s*;|listen\s[^;]*\shttp2\b)', line) for line in lines),
        'nginx.http3': any(re.match(r'\s*listen\s[^;]*\squic\b', line) for line in lines),
    }


def sshd_facts(config):
    settings = dict(line.split(' ', 1) for line in config.splitlines() if ' ' in line)
    password = settings['passwordauthentication'] == 'yes'
    interactive = settings.get('kbdinteractiveauthentication') == 'yes'
    return {
        'sshd.password_authentication': password,
        'sshd.root_password_login':
            settings['permitrootlogin'] == 'yes' and (password or interactive),
    }


def section_facts():
    facts = dict.fromkeys((
        'nginx.http2', 'nginx.http3', 'sshd.password_authentication', 'sshd.root_password_login'))
    for command, parse in (('nginx', nginx_facts), ('sshd', sshd_facts)):
        try:
            require(command)
        except NotInstalled:
            continue
        facts.update(parse(run([command, '-T'])))
    return facts


SECTIONS = {
    'os': section_os,
    'kernel': section_kernel,
    'packages': section_packages,
    'stale_libraries': section_stale_libraries,
    'containers': section_containers,
    'apps': section_apps,
    'unpackaged': section_unpackaged,
    'listening': section_listening,
    'facts': section_facts,
}


def describe(error):
    if isinstance(error, ProbeError):
        return str(error)
    if isinstance(error, OSError) and error.strerror:
        return error.strerror
    return type(error).__name__


def probe(sections=None):
    result = {'sections': {}}
    for name, collect in (sections or SECTIONS).items():
        value, status = None, {'status': 'ok', 'error': None}
        try:
            value = collect()
        except NotInstalled:
            status['status'] = 'not_installed'
        except Exception as error:  # pylint: disable=broad-except
            status = {'status': 'error', 'error': describe(error)}
        result[name] = value
        result['sections'][name] = status
    return result


if __name__ == '__main__':
    json.dump(probe(), sys.stdout)
