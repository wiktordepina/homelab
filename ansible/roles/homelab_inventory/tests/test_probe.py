"""Unit tests for the guest probe. Run from the role directory:

    python3 -m unittest discover -s tests
"""

import importlib.util
import unittest
from pathlib import Path
from unittest import mock

_spec = importlib.util.spec_from_file_location(
    'probe', Path(__file__).parent.parent / 'files' / 'probe.py')
probe = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe)


class Sections(unittest.TestCase):
    def test_failed_section_is_not_an_empty_one(self):
        def broken():
            raise probe.ProbeError('docker exited 1')

        def absent():
            raise probe.NotInstalled

        result = probe.probe({'a': broken, 'b': absent, 'c': lambda: []})
        self.assertIsNone(result['a'])
        self.assertEqual(result['sections']['a'], {'status': 'error', 'error': 'docker exited 1'})
        self.assertEqual(result['sections']['b']['status'], 'not_installed')
        self.assertEqual((result['c'], result['sections']['c']['status']), ([], 'ok'))

    def test_unexpected_error_hides_its_message(self):
        def broken():
            raise ValueError('password=hunter2')

        self.assertEqual(probe.probe({'a': broken})['sections']['a']['error'], 'ValueError')

    def test_command_failure_does_not_quote_output(self):
        with self.assertRaises(probe.ProbeError) as caught:
            probe.run(['sh', '-c', 'echo hunter2; echo hunter2 >&2; exit 3'])
        self.assertEqual(str(caught.exception), 'sh exited 3')

    def test_dead_docker_daemon_is_an_error(self):
        with mock.patch.object(probe, 'require'), \
                mock.patch.object(probe, 'run', side_effect=probe.ProbeError('docker exited 1')):
            result = probe.probe({'containers': probe.section_containers})
        self.assertEqual(result['sections']['containers']['status'], 'error')
        self.assertIsNone(result['containers'])


class Containers(unittest.TestCase):
    def collect(self, still_running):
        listings = iter(['aaa\nbbb\n', 'aaa\nbbb\n' if still_running else 'aaa\n'])

        def run(command):
            if command[1] == 'ps':
                return next(listings)
            if command[1] == 'inspect':
                return '{"name": "/%s", "image": "i", "image_id": "%s", "version": ""}' % (
                    command[-1], command[-1])
            if command[-1] == 'bbb':
                raise probe.ProbeError('docker exited 1')
            return 'null'

        with mock.patch.object(probe, 'require'), mock.patch.object(probe, 'run', side_effect=run):
            return probe.section_containers()

    def test_container_whose_image_vanished_with_it_is_skipped(self):
        containers = self.collect(still_running=False)
        self.assertEqual([(c['name'], c['digests']) for c in containers], [('aaa', [])])

    def test_failure_on_a_running_container_is_an_error(self):
        with self.assertRaises(probe.ProbeError):
            self.collect(still_running=True)


class Packages(unittest.TestCase):
    def parse(self, output):
        with mock.patch.object(probe, 'run', return_value=output):
            return probe.section_packages()

    def test_source_and_removed_packages(self):
        packages = self.parse(
            'ii \tlibssl3\tamd64\t3.0.1-1\topenssl\t3.0.1-1\n'
            'hi \theld\tall\t1\theld\t1\n'
            'rc \tgone\tall\t1\tgone\t1\n')
        self.assertEqual([p['name'] for p in packages], ['libssl3', 'held'])
        self.assertEqual(packages[0]['source'], 'openssl')

    def test_no_packages_is_an_error(self):
        with self.assertRaises(probe.ProbeError):
            self.parse('')


class Processes(unittest.TestCase):
    def test_other_namespaces_are_ignored(self):
        links = {'/proc/1/ns/pid': 'pid:[1]', '/proc/7/ns/pid': 'pid:[1]', '/proc/8/ns/pid': 'pid:[2]'}
        with mock.patch.object(probe.os, 'readlink', side_effect=links.__getitem__), \
                mock.patch.object(probe.os, 'listdir', return_value=['1', '7', '8', 'self']):
            self.assertEqual(probe.own_pids(), ['1', '7'])

    def test_merged_usr_ownership_both_ways(self):
        listing = mock.mock_open(read_data='/lib/systemd/systemd\n/usr/bin/dash\n')
        with mock.patch.object(probe.glob, 'glob', return_value=['x.list']), \
                mock.patch('builtins.open', listing):
            owned = probe.packaged_paths({'/usr/lib/systemd/systemd', '/bin/dash', '/opt/thing'})
        self.assertEqual(owned, {'/usr/lib/systemd/systemd', '/bin/dash'})

    def test_unknown_program_is_listed_and_known_app_is_not(self):
        links = {'/proc/5/exe': '/srv/new/thing (deleted)', '/proc/6/exe': '/usr/local/bin/forgejo',
                 '/proc/7/exe': '/home/runner/actions-runner/bin.2.1.0/Runner.Listener'}
        with mock.patch.object(probe, 'own_pids', return_value=['5', '6', '7']), \
                mock.patch.object(probe.os, 'readlink', side_effect=links.__getitem__), \
                mock.patch.object(probe.os.path, 'realpath', side_effect=lambda p: p), \
                mock.patch.object(probe, 'packaged_paths', return_value=set()):
            self.assertEqual(probe.section_unpackaged(), ['/srv/new/thing'])


class Listening(unittest.TestCase):
    def collect(self, line, own):
        with mock.patch.object(probe, 'run', return_value=line), \
                mock.patch.object(probe.os, 'readlink', return_value='pid:[1]'), \
                mock.patch.object(probe, 'in_namespace', return_value=own):
            return probe.section_listening()

    def test_ipv6_listener(self):
        line = 'tcp LISTEN 0 128 [::]:22 [::]:* users:(("sshd",pid=9,fd=4))'
        self.assertEqual(self.collect(line, True), [{
            'proto': 'tcp', 'address': '::', 'port': 22, 'process': 'sshd', 'other_namespace': False}])

    def test_host_network_container_keeps_the_port_only(self):
        entry = self.collect('udp UNCONN 0 0 *:1900 *:* users:(("python3",pid=9,fd=4))', False)[0]
        self.assertEqual((entry['port'], entry['process'], entry['other_namespace']), (1900, None, True))

    def test_listener_without_a_process(self):
        entry = self.collect('udp UNCONN 0 0 0.0.0.0:51820 0.0.0.0:*', True)[0]
        self.assertEqual((entry['process'], entry['other_namespace']), (None, False))


class Facts(unittest.TestCase):
    def test_nginx(self):
        for config, http2, http3 in (
            ('listen 443 ssl http2;', True, False),
            ('  http2 on;\n  listen 443 quic reuseport;', True, True),
            ('# http2 on;\n listen 443 ssl; # http2', False, False),
            ('http2 off;', False, False),
        ):
            with self.subTest(config=config):
                self.assertEqual(probe.nginx_facts(config), {'http2': http2, 'http3': http3})

    def test_sshd(self):
        def facts(root, password, interactive='no'):
            return tuple(probe.sshd_facts(
                f'permitrootlogin {root}\npasswordauthentication {password}\n'
                f'kbdinteractiveauthentication {interactive}').values())

        self.assertEqual(facts('without-password', 'yes'), (True, False))
        self.assertEqual(facts('yes', 'yes'), (True, True))
        self.assertEqual(facts('yes', 'no'), (False, False))
        self.assertEqual(facts('yes', 'no', 'yes'), (False, True))

    def test_absent_service_is_null(self):
        with mock.patch.object(probe, 'require', side_effect=probe.NotInstalled):
            result = probe.probe({'nginx': probe.section_nginx, 'sshd': probe.section_sshd})
        self.assertEqual((result['nginx'], result['sshd']), (None, None))
        self.assertEqual(result['sections']['nginx']['status'], 'not_installed')

    def test_failed_sshd_keeps_the_nginx_facts(self):
        def run(command):
            if command[0] == 'sshd':
                raise probe.ProbeError('sshd exited 255')
            return 'http2 on;'

        with mock.patch.object(probe, 'require'), mock.patch.object(probe, 'run', side_effect=run):
            result = probe.probe({'nginx': probe.section_nginx, 'sshd': probe.section_sshd})
        self.assertTrue(result['nginx']['http2'])
        self.assertEqual(result['sections']['sshd']['error'], 'sshd exited 255')


class Apps(unittest.TestCase):
    OUTPUTS = {
        'pihole-core': ('CORE_VERSION=v6.6\nGITHUB_CORE_VERSION=v6.7\n', '6.6'),
        'pihole-web': ('WEB_VERSION=v6.6.1\nGITHUB_WEB_VERSION=v6.6.2\n', '6.6.1'),
        'pihole-ftl': ('v6.9', '6.9'),
        'signum-miner': ('signum-miner 2.0.0', '2.0.0'),
        'prometheus': ('prometheus, version 3.5.0 (branch: HEAD, revision: 8be3)', '3.5.0'),
        'grafana': ('grafana version 12.1.0', '12.1.0'),
        'graphite_exporter': ('graphite_exporter, version 0.16.0 (branch: HEAD)', '0.16.0'),
        'node_exporter': ('node_exporter, version 1.9.1 (branch: HEAD)', '1.9.1'),
        'telegraf': ('Telegraf 1.35.0 (git: HEAD@e7f8d676)', '1.35.0'),
        'forgejo': ('forgejo version 15.0.12+gitea-1.22.0 (release name 15.0.12)', '15.0.12+gitea-1.22.0'),
        'forgejo-runner': ('forgejo-runner version v13.0.0', '13.0.0'),
        'certbot': ('certbot 4.1.1', '4.1.1'),
        'github-actions-runner': ('/home/runner/actions-runner/bin.2.338.2', '2.338.2'),
    }

    def test_every_version_pattern(self):
        self.assertEqual({app['name'] for app in probe.APPS}, set(self.OUTPUTS))
        for app in probe.APPS:
            text, version = self.OUTPUTS[app['name']]
            with self.subTest(app=app['name']), \
                    mock.patch.object(probe, 'run', return_value=text), \
                    mock.patch.object(probe, 'read', return_value=text), \
                    mock.patch.object(probe.os, 'readlink', return_value=text):
                self.assertEqual(probe.app_version(app), version)

    def test_absent_and_failed_differ(self):
        app = {'name': 'x', 'path': '/x', 'args': [], 'pattern': 'v(.)'}
        with mock.patch.object(probe, 'APPS', [app]):
            self.assertEqual(probe.section_apps()[0]['status'], 'not_installed')
            with mock.patch.object(probe.os.path, 'lexists', return_value=True), \
                    mock.patch.object(probe, 'run', return_value='nonsense'):
                entry = probe.section_apps()[0]
        self.assertEqual((entry['status'], entry['error']), ('error', 'no version found'))


if __name__ == '__main__':
    unittest.main()
