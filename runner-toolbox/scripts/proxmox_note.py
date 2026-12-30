"""Build a guest's Proxmox note, and the play that writes it.

Shared by render_lxc_playbook and render_vm_playbook. The note is Markdown,
which the Proxmox UI renders in the guest's Notes panel.
"""

import re
from pathlib import PurePosixPath
from urllib.parse import urlsplit

import ruamel.yaml as yaml

PVE_HOST = '192.168.200.100'
PVE_NODE = 'pve'
SERVICE_DOMAIN = 'homelab.matagoth.com'
REPO_URL = 'https://github.com/wiktordepina/homelab/blob/main'

# Roles that many guests share, which say nothing about what this one is for.
SHARED_ROLES = {'base', 'docker', 'node_exporter', 'service_catalogue'}

# Per guest kind: the config directory, the pvesh path segment, the CLI.
KINDS = {
  'lxc': ('config/lxc', 'lxc', 'pct'),
  'vm': ('config/vm', 'qemu', 'qm'),
}


def load_services(path='./config/services.yaml'):
  with open(path) as catalogue:
    return yaml.YAML(typ='safe').load(catalogue)['services']


def guest_services(services, ip):
  """The services proxied to this address. `proxy: false` names do not resolve."""
  return [
    service for service in services
    if service.get('proxy', True) and urlsplit(service['upstream']).hostname == ip
  ]


def running_stacks(roles):
  return [
    container['name']
    for role in roles or []
    if not isinstance(role, str) and role.get('role') == 'containers'
    for container in role.get('vars', {}).get('containers', [])
    if container.get('state') == 'up'
  ]


def data_mounts(pve_extra):
  """Host directories mounted into the guest, as (host path, guest path) pairs."""
  mounts = []
  for entry in pve_extra or []:
    for key, value in entry.items():
      source, *options = str(value).split(',')
      target = dict(option.split('=', 1) for option in options if '=' in option).get('mp')
      if re.fullmatch(r'mp\d+', key) and source.startswith('/') and target:
        mounts.append((source, target))
  return mounts


def setup_links(roles):
  """Links to what sets the guest up: its running stacks, else its own roles."""
  stacks = running_stacks(roles)
  if stacks:
    return [
      repo_link(f'`{stack}`', f'config/docker/{stack}/docker-compose.yaml') for stack in stacks
    ]
  names = [role if isinstance(role, str) else role.get('role') for role in roles or []]
  return [
    repo_link(f'`{name}`', f'ansible/roles/{name}/README.md')
    for name in names if name not in SHARED_ROLES
  ]


def repo_link(text, path):
  return f'[{text}]({REPO_URL}/{path})'


def table(header, rows):
  lines = [header, ('---',) * len(header), *rows]
  return '\n'.join(
    '| ' + ' | '.join(cell.replace('|', '\\|') for cell in line) + ' |' for line in lines)


def build_note(kind, vmid, conf, services):
  """The note's Markdown, or None when the guest has no description."""
  description = (conf.get('description') or '').strip()
  if not description:
    return None

  ip = conf['terraform']['ip_address'].split('/')[0]
  roles = conf.get('ansible', {}).get('roles')
  blocks = [f"## {conf['terraform']['hostname']}", description]

  warning = (conf.get('warning') or '').strip()
  if warning:
    blocks.append('\n'.join(f'> {line}'.rstrip() for line in f'⚠️ {warning}'.split('\n')))

  proxied = guest_services(services, ip)
  if proxied:
    blocks.append(table(('Service', 'What it does'), [
      (f"[{service.get('title', service['name'])}](https://{service['name']}.{SERVICE_DOMAIN})",
       service['description'])
      for service in proxied
    ]))

  mounts = data_mounts(conf.get('pve_extra'))
  if mounts:
    blocks.append(table(('Data kept outside the guest', 'Mounted at'), [
      (f'`{source}`', f'`{target}`') for source, target in mounts
    ]))

  links = []
  setup = setup_links(roles)
  if setup:
    links.append('**Set up by:** ' + ', '.join(setup))
  runbook = conf.get('runbook')
  if runbook:
    links.append('**Runbook:** ' + repo_link(PurePosixPath(runbook).stem, runbook))
  if links:
    blocks.append(' · '.join(links))

  path = f'{KINDS[kind][0]}/{vmid}.yaml'
  blocks.append(f'*Written from {repo_link(path, path)}. Edits made here are overwritten.*')
  return '\n\n'.join(blocks)


def note_play(kind, vmid, note):
  """The play that sets the note, when it differs from the current one."""
  _, api_path, cli = KINDS[kind]
  return {
    'name': f'Proxmox note for {vmid}',
    'hosts': PVE_HOST,
    'gather_facts': False,
    'vars': {
      # !unsafe stops Ansible from templating braces in the text.
      'proxmox_note': yaml.comments.TaggedScalar(note, style='|', tag='!unsafe'),
    },
    'tasks': [
      {
        # Not `pct config` / `qm config`: those print the text percent-encoded.
        'name': 'Read the current note',
        'ansible.builtin.command': {
          'argv': ['pvesh', 'get', f'/nodes/{PVE_NODE}/{api_path}/{vmid}/config',
                   '--output-format', 'json'],
        },
        'register': 'guest_config',
        'changed_when': False,
      },
      {
        'name': 'Set the note',
        'ansible.builtin.command': {
          'argv': [cli, 'set', str(vmid), '--description', '{{ proxmox_note }}'],
          # The module expands $VAR in arguments by default.
          'expand_argument_vars': False,
        },
        # PVE returns the text with a newline added.
        'when': "(guest_config.stdout | from_json).description | default('') | trim"
                " != proxmox_note | trim",
      },
    ],
  }


def note_plays(kind, vmid, conf):
  """The plays to append after the guest's own, so that a note that cannot be
  written never stops the guest from converging."""
  note = build_note(kind, vmid, conf, load_services())
  return [note_play(kind, vmid, note)] if note else []
