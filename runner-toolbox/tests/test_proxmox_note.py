"""Unit tests for the Proxmox note. They need the toolbox's Python packages, so
run them through ./run/lint, or inside the toolbox from the repository root:

    python3 -m unittest discover -s runner-toolbox/tests
"""

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ruamel.yaml as yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / 'runner-toolbox' / 'scripts'
sys.path.insert(0, str(SCRIPTS))

import proxmox_note  # noqa: E402

SERVICES = [
  {'name': 'pihole', 'title': 'Pi-hole', 'upstream': 'https://10.20.1.1/', 'description': 'DNS'},
  {'name': 'n8n', 'upstream': 'http://10.20.1.110:5678/', 'description': 'Workflows'},
  {'name': 'device', 'upstream': 'http://10.20.1.1:81/', 'description': 'x', 'proxy': False},
  {'name': 'www', 'upstream': 'http://10.20.1.205:3000/', 'description': 'x', 'listed': False},
]


def guest(ip='10.20.1.99', description='What it is for.', roles=('base',)):
  return {
    'description': description,
    'terraform': {'hostname': 'example', 'ip_address': f'{ip}/16'},
    'ansible': {'roles': list(roles)},
  }


def names(ip):
  return [service['name'] for service in proxmox_note.guest_services(SERVICES, ip)]


class Services(unittest.TestCase):
  def test_address_must_match_exactly(self):
    self.assertEqual(names('10.20.1.1'), ['pihole'])
    self.assertEqual(names('10.20.1.110'), ['n8n'])
    self.assertEqual(names('10.20.1.11'), [])

  def test_unlisted_service_is_included(self):
    self.assertEqual(names('10.20.1.205'), ['www'])


class Note(unittest.TestCase):
  def test_plain_guest_has_no_empty_sections(self):
    note = proxmox_note.build_note('vm', '99', guest(), SERVICES)
    self.assertEqual(note.split('\n\n')[:2], ['## example', 'What it is for.'])
    for absent in ('|', '>', 'Set up by', 'Runbook'):
      self.assertNotIn(absent, note)
    self.assertIn('/blob/main/config/vm/99.yaml)', note)

  def test_services_and_running_stacks(self):
    containers = {'role': 'containers', 'vars': {'containers': [
      {'name': 'one', 'state': 'up'},
      {'name': 'two', 'state': 'down'},
      {'name': 'three', 'state': 'up'},
    ]}}
    note = proxmox_note.build_note(
      'lxc', '100', guest('10.20.1.1', roles=['base', containers]), SERVICES)
    self.assertIn(
      '| Service | What it does |\n| --- | --- |\n'
      '| [Pi-hole](https://pihole.homelab.matagoth.com) | DNS |', note)
    self.assertIn('config/docker/one/docker-compose.yaml), [`three`](', note)
    self.assertNotIn('`two`', note)

  def test_own_roles_are_linked_when_there_are_no_stacks(self):
    note = proxmox_note.build_note(
      'lxc', '99', guest(roles=['base', 'alpha', {'role': 'beta', 'vars': {}}]), SERVICES)
    self.assertIn('ansible/roles/alpha/README.md), [`beta`](', note)
    self.assertNotIn('roles/base', note)

  def test_only_host_directories_count_as_data(self):
    self.assertEqual(
      proxmox_note.data_mounts([
        {'mp0': '/zpool/a,mp=/mnt/a,backup=0'},
        {'mp1': '/zpool/b,mp=/mnt/b,ro=1'},
        {'mp2': 'local-zpool:vm-1-disk-1,mp=/mnt/c'},
        {'dev0': '/dev/nvidia0,gid=44'},
        {'lxc.mount.entry': '/dev/net dev/net none bind,create=dir'},
      ]),
      [('/zpool/a', '/mnt/a'), ('/zpool/b', '/mnt/b')])

  def test_warning_stays_in_one_quote(self):
    conf = {**guest(), 'warning': 'First.\n\nSecond.\n'}
    self.assertIn(
      '\n\n> ⚠️ First.\n>\n> Second.\n\n', proxmox_note.build_note('lxc', '99', conf, SERVICES))

  def test_pipes_do_not_split_a_cell(self):
    self.assertTrue(proxmox_note.table(('h',), [('a|b',)]).endswith('| a\\|b |'))

  def test_title_falls_back_to_the_name(self):
    note = proxmox_note.build_note('lxc', '110', guest('10.20.1.110'), SERVICES)
    self.assertIn('| [n8n](', note)

  def test_no_description_means_no_play(self):
    for description in (None, '', '  \n'):
      with self.subTest(description=description):
        self.assertEqual(
          proxmox_note.note_plays('lxc', '99', guest(description=description)), [])


class RealGuests(unittest.TestCase):
  def test_every_repository_link_resolves(self):
    services = proxmox_note.load_services(REPO / 'config' / 'services.yaml')
    for kind in ('lxc', 'vm'):
      for config in sorted((REPO / 'config' / kind).glob('*.yaml')):
        conf = yaml.YAML(typ='safe').load(config.read_text())
        note = proxmox_note.build_note(kind, config.stem, conf, services)
        for path in re.findall(re.escape(proxmox_note.REPO_URL) + r'/([^)]+)', note):
          with self.subTest(config=config.name, path=path):
            self.assertTrue((REPO / path).is_file())


class Renderers(unittest.TestCase):
  def test_note_is_the_last_play(self):
    for kind in ('lxc', 'vm'):
      config = min((REPO / 'config' / kind).glob('*.yaml'))
      with self.subTest(config=config.name):
        rendered = subprocess.run(
          [sys.executable, str(SCRIPTS / f'render_{kind}_playbook'), config.stem],
          cwd=REPO, capture_output=True, text=True, check=True).stdout
        plays = yaml.YAML().load(rendered)
        self.assertEqual(
          [play['name'] for play in plays][-2:],
          [f'{kind.upper()} {config.stem}', f'Proxmox note for {config.stem}'])


class Play(unittest.TestCase):
  """Runs the play through Ansible, with stand-ins for pvesh, pct and qm."""

  TEXT = 'Braces {{ nope }} {% raw %}, $HOME, "double" and \'single\', café.\n\nNext: paragraph'

  def run_play(self, kind, current):
    with tempfile.TemporaryDirectory() as tmp:
      tmp = Path(tmp)
      (tmp / 'config.json').write_text(json.dumps(current))
      stubs = {
        'pvesh': f'#!/bin/sh\necho "$2" > {tmp}/path\ncat {tmp}/config.json\n',
        'pct': f'#!/bin/sh\nprintf "%s\\0" pct "$@" > {tmp}/set\n',
        'qm': f'#!/bin/sh\nprintf "%s\\0" qm "$@" > {tmp}/set\n',
      }
      for name, body in stubs.items():
        (tmp / name).write_text(body)
        (tmp / name).chmod(0o755)

      out = io.StringIO()
      yaml.YAML().dump([proxmox_note.note_play(kind, '99', self.TEXT)], out)
      (tmp / 'play.yaml').write_text(out.getvalue())
      result = subprocess.run(
        ['ansible-playbook', '-c', 'local', '-i', f'{proxmox_note.PVE_HOST},',
         str(tmp / 'play.yaml')],
        env={**os.environ, 'PATH': f'{tmp}:{os.environ["PATH"]}'},
        capture_output=True, text=True)
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
      written = tmp / 'set'
      return (
        (tmp / 'path').read_text().strip(),
        written.read_text().split('\0')[:-1] if written.exists() else None,
      )

  def test_text_arrives_literally(self):
    path, args = self.run_play('lxc', {'hostname': 'example'})
    self.assertEqual(path, '/nodes/pve/lxc/99/config')
    self.assertEqual(args[:4], ['pct', 'set', '99', '--description'])
    self.assertEqual(args[4].strip(), self.TEXT)

  def test_vm_replaces_a_different_note(self):
    path, args = self.run_play('vm', {'description': 'Managed by Terraform.'})
    self.assertEqual(path, '/nodes/pve/qemu/99/config')
    self.assertEqual(args[:4], ['qm', 'set', '99', '--description'])

  def test_same_note_is_left_alone(self):
    _, args = self.run_play('lxc', {'description': self.TEXT + '\n'})
    self.assertIsNone(args)


if __name__ == '__main__':
  unittest.main()
