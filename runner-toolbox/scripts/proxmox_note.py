"""Build a guest's Proxmox note, and the play that writes it.

Shared by render_lxc_playbook and render_vm_playbook. The note is Markdown,
which the Proxmox UI renders in the guest's Notes panel.
"""

from urllib.parse import urlsplit

import ruamel.yaml as yaml

PVE_HOST = '192.168.200.100'
PVE_NODE = 'pve'
SERVICE_DOMAIN = 'homelab.matagoth.com'
REPO_URL = 'https://github.com/wiktordepina/homelab/blob/main'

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


def build_note(kind, vmid, conf, services):
  """The note's Markdown, or None when the guest has no description."""
  description = (conf.get('description') or '').strip()
  if not description:
    return None

  ip = conf['terraform']['ip_address'].split('/')[0]
  blocks = [f"## {conf['terraform']['hostname']}", description]

  links = [
    f"- [{service.get('title', service['name'])}](https://{service['name']}.{SERVICE_DOMAIN}): "
    f"{service['description']}"
    for service in guest_services(services, ip)
  ]
  if links:
    blocks.append('\n'.join(['**Services**', '', *links]))

  stacks = running_stacks(conf.get('ansible', {}).get('roles'))
  if stacks:
    blocks.append('**Stacks:** ' + ', '.join(f'`{stack}`' for stack in stacks))

  path = f'{KINDS[kind][0]}/{vmid}.yaml'
  blocks.append(f'*Written from [{path}]({REPO_URL}/{path}). Edits made here are overwritten.*')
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
  if not conf.get('description'):
    return []
  return [note_play(kind, vmid, build_note(kind, vmid, conf, load_services()))]
