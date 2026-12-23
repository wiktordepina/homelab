"""Unit tests for the inventory collector. Run from the role directory:

    python3 -m unittest discover -s tests
"""

import base64
import contextlib
import datetime
import http.server
import importlib.util
import io
import json
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

_spec = importlib.util.spec_from_file_location(
    'homelab_inventory', Path(__file__).parent.parent / 'files' / 'homelab_inventory.py')
inv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(inv)

NOW = datetime.datetime(2026, 12, 23, 7, 30, tzinfo=datetime.UTC)
LXC = {'id': '110', 'kind': 'lxc', 'name': 'nginx', 'status': 'running'}
VM = {'id': '214', 'kind': 'vm', 'name': 'vm-01', 'status': 'running'}


def probe_data(**changes):
    data = {
        'os': {'id': 'debian', 'version': '13', 'codename': 'trixie'},
        'kernel': {'running': '7.0', 'newest': None, 'reboot_required': False},
        'packages': [{'name': 'a', 'architecture': 'all', 'version': '1', 'source': 'a',
                      'source_version': '1'}],
        'stale_libraries': [], 'containers': [], 'apps': [], 'unpackaged': [], 'listening': [],
        'nginx': {'http2': True, 'http3': False},
        'sshd': {'password_authentication': False, 'root_password_login': False},
    }
    data['sections'] = {name: {'status': 'ok', 'error': None} for name in inv.SECTIONS}
    data.update(changes)
    return data


def encoded(**changes):
    return json.dumps(probe_data(**changes)).encode()


class RunLimited(unittest.TestCase):
    def test_passes_stdin_and_returns_stdout(self):
        self.assertEqual(inv.run_limited(['cat'], b'x' * 200000), b'x' * 200000)

    def test_timeout_kills_the_command_and_its_children(self):
        with tempfile.TemporaryDirectory() as folder:
            pid_file = Path(folder) / 'pid'
            started = time.monotonic()
            with self.assertRaisesRegex(inv.CollectError, 'timed out'):
                inv.run_limited(['sh', '-c', f'sleep 30 & echo $! > {pid_file}; wait'], timeout=0.5)
            self.assertLess(time.monotonic() - started, 5)
            self.assertTrue(self.gone(int(pid_file.read_text())))

    @staticmethod
    def gone(pid):
        for _ in range(50):
            try:
                state = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0]
            except OSError:
                return True
            if state == 'Z':
                return True
            time.sleep(0.05)
        return False

    def test_oversized_output_is_an_error(self):
        with self.assertRaisesRegex(inv.CollectError, 'output over'):
            inv.run_limited(['sh', '-c', 'yes'], limit=1000, timeout=10)

    def test_exit_codes(self):
        for code, message in ((3, 'exited 3'), (124, 'timed out')):
            with self.subTest(code=code), self.assertRaisesRegex(inv.CollectError, message):
                inv.run_limited(['sh', '-c', f'exit {code}'])

    def test_missing_command(self):
        with self.assertRaises(inv.CollectError):
            inv.run_limited(['no-such-command-here'])


class Guests(unittest.TestCase):
    PCT = ('VMID       Status     Lock         Name\n'
           '110        running                 nginx\n'
           '220        stopped    backup       moebius\n'
           '991        stopped                 docker-template\n')
    QM = ('      VMID NAME                 STATUS     MEM(MiB)   BOOTDISK(GiB) PID\n'
          '       214 vm-01                running    512                4.00 5198\n'
          '      9000 tmpl                 stopped    1024               0.00 0\n')

    def test_lists_without_templates(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, text in (('lxc/110', ''), ('lxc/220', '[old]\ntemplate: 1\n'),
                               ('lxc/991', 'template: 1\n'), ('qemu-server/214', ''),
                               ('qemu-server/9000', 'template: 1\n[snap]\n')):
                path = root / f'{name}.conf'
                path.parent.mkdir(exist_ok=True)
                path.write_text(text)
            with mock.patch.object(inv, 'PVE_CONFIG', root), \
                    mock.patch.object(inv, 'run_limited', side_effect=[self.PCT.encode(), self.QM.encode()]):
                guests = inv.list_guests('lxc') + inv.list_guests('vm')
        self.assertEqual([(g['id'], g['name'], g['status']) for g in guests], [
            ('110', 'nginx', 'running'), ('220', 'moebius', 'stopped'), ('214', 'vm-01', 'running')])

    def test_unreadable_config_keeps_the_guest(self):
        self.assertFalse(inv.is_template(Path('/nonexistent/1.conf')))

    def test_stopped_guest_is_not_probed(self):
        with mock.patch.object(inv, 'run_limited') as run:
            result = inv.collect_guest({**LXC, 'status': 'stopped'}, b'')
        run.assert_not_called()
        self.assertEqual((result['status'], result['errors']), ('stopped', []))

    def test_failed_guest_has_no_package_list(self):
        with mock.patch.object(inv, 'run_limited', side_effect=inv.CollectError('timed out')):
            result = inv.collect_guest(LXC, b'')
        self.assertEqual((result['status'], result['errors']), ('error', ['timed out']))
        self.assertNotIn('packages', result)


class GuestAgent(unittest.TestCase):
    def collect(self, reply):
        with mock.patch.object(inv, 'run_limited', return_value=json.dumps(reply).encode()):
            return inv.collect_guest(VM, b'')

    def test_success(self):
        reply = {'exited': 1, 'exitcode': 0, 'out-data': encoded().decode()}
        self.assertEqual(self.collect(reply)['status'], 'ok')

    def test_failures(self):
        good = {'exited': 1, 'exitcode': 0, 'out-data': encoded().decode()}
        for change, message in (
            ({'pid': 12, 'exited': 0}, 'timed out'),
            ({'out-truncated': 1}, 'output cut off by the guest agent'),
            ({'exitcode': 1}, 'exited 1'),
            ({'exitcode': 124}, 'timed out'),
            ({'out-data': '{"sections": {'}, 'output is not valid JSON'),
        ):
            with self.subTest(change=change):
                self.assertEqual(self.collect({**good, **change})['errors'], [message])


class UntrustedOutput(unittest.TestCase):
    def test_unknown_fields_are_dropped(self):
        data = probe_data(environment={'SECRET': 'x'})
        data['os']['extra'] = 'x'
        result, errors = inv.read_probe(json.dumps(data).encode())
        self.assertEqual(errors, [])
        self.assertNotIn('environment', result)
        self.assertEqual(set(result['os']), {'id', 'version', 'codename'})

    def test_wrong_type_fails_that_section_only(self):
        result, errors = inv.read_probe(encoded(packages='lots', unpackaged=[1]))
        self.assertEqual(errors, ['packages: unexpected output', 'unpackaged: unexpected output'])
        self.assertIsNone(result['packages'])
        self.assertEqual(result['os']['id'], 'debian')

    def test_missing_section_is_an_error(self):
        data = probe_data()
        del data['sections']['packages'], data['listening']
        self.assertEqual(inv.read_probe(json.dumps(data).encode())[1], [
            'packages: missing from the probe output', 'listening: missing from the probe output'])

    def test_section_and_app_errors_make_the_guest_partial(self):
        data = probe_data(apps=[{'name': 'forgejo', 'status': 'error', 'version': None, 'error': 'no version found'}])
        data['sections']['containers'] = {'status': 'error', 'error': 'docker exited 1'}
        with mock.patch.object(inv, 'run_limited', return_value=json.dumps(data).encode()):
            result = inv.collect_guest(LXC, b'')
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['errors'], ['containers: docker exited 1', 'app forgejo: no version found'])
        self.assertIsNone(result['containers'])

    def test_strings_are_capped_and_stripped_of_control_characters(self):
        text = inv.clean('a\x1b[31m\n' + 'x' * 1000, str)
        self.assertTrue(text.startswith('a?[31m?'))
        self.assertEqual(len(text), inv.STRING_LIMIT)

    def test_malformed_json(self):
        for data in (b'', b'[]', b'{"sections": 1}', b'[' * 100000):
            with self.subTest(data=data[:20]), self.assertRaises(inv.CollectError):
                inv.read_probe(data)


class FakeOpnsense(http.server.BaseHTTPRequestHandler):
    status, body, seen = 200, b'', []

    def do_GET(self):  # pylint: disable=invalid-name
        self.seen.append((self.path, self.headers.get('Authorization')))
        self.send_response(self.status)
        if self.status == 302:
            self.send_header('Location', '/login')
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *args):
        pass


class Opnsense(unittest.TestCase):
    FIRMWARE = {
        'product_version': '26.7.3',
        'package': [{'name': 'curl', 'version': '8.1', 'installed': '1', 'comment': 'x'},
                    {'name': 'old', 'version': '1', 'installed': '0'}],
        'plugin': [{'name': 'os-acme', 'version': '4', 'installed': '1'}],
    }

    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeOpnsense)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.key = Path(folder.name) / 'key'
        self.key.write_text('key=abc\r\nsecret=s3cr3t\r\n')
        FakeOpnsense.seen = []

    def collect(self, status=200, body=None):
        FakeOpnsense.status = status
        FakeOpnsense.body = json.dumps(self.FIRMWARE if body is None else body).encode()
        return inv.collect_opnsense(f'http://127.0.0.1:{self.server.server_port}', self.key)

    def test_installed_packages_and_plugins(self):
        result = self.collect()
        self.assertEqual((result['status'], result['version']), ('ok', '26.7.3'))
        self.assertEqual(result['packages'], [{'name': 'curl', 'version': '8.1'}])
        self.assertEqual(result['plugins'], [{'name': 'os-acme', 'version': '4'}])
        self.assertEqual(FakeOpnsense.seen, [
            ('/api/core/firmware/info', 'Basic ' + base64.b64encode(b'abc:s3cr3t').decode())])
        self.assertNotIn('s3cr3t', json.dumps(result))

    def test_redirect_is_not_followed(self):
        self.assertEqual(self.collect(status=302)['errors'], ['HTTP 302'])
        self.assertEqual(len(FakeOpnsense.seen), 1)

    def test_failures(self):
        self.assertEqual(self.collect(status=403)['errors'], ['HTTP 403'])
        self.assertEqual(self.collect(body={})['status'], 'error')
        self.assertEqual(self.collect(body={**self.FIRMWARE, 'package': []})['status'], 'error')

    def test_unreachable(self):
        result = inv.collect_opnsense('http://127.0.0.1:1', self.key)
        self.assertEqual(result['errors'], ['unreachable (ConnectionRefusedError)'])

    def test_broken_replies(self):
        for reply, error in (
            (b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nff\r\n{"a"', 'IncompleteRead'),
            (b'garbage\r\n\r\n', 'BadStatusLine'),
        ):
            with self.subTest(error=error), socket.create_server(('127.0.0.1', 0)) as server:
                def serve(server=server, reply=reply):
                    connection, _ = server.accept()
                    with connection:
                        connection.recv(65536)
                        connection.sendall(reply)

                threading.Thread(target=serve, daemon=True).start()
                result = inv.collect_opnsense(f'http://127.0.0.1:{server.getsockname()[1]}', self.key)
                self.assertEqual(result['errors'], [f'broken reply ({error})'])

    def test_unforeseen_error_is_recorded_by_type_only(self):
        with mock.patch.object(inv, 'fetch_firmware', side_effect=RuntimeError('s3cr3t')):
            self.assertEqual(self.collect()['errors'], ['RuntimeError'])
        with mock.patch.object(inv, 'probe_output', side_effect=RuntimeError('s3cr3t')):
            self.assertEqual(inv.collect_guest(LXC, b'')['errors'], ['RuntimeError'])

    def test_missing_or_malformed_key(self):
        self.key.write_text('secret=s3cr3t\n')
        self.assertNotIn('s3cr3t', json.dumps(self.collect()))
        self.key.unlink()
        self.assertEqual(self.collect()['errors'], ['key file: No such file or directory'])
        self.assertEqual(FakeOpnsense.seen, [])


class Snapshot(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_written_world_readable_with_no_leftovers(self):
        (self.folder / '.inventory-old.tmp').touch()
        target = inv.write_snapshot(self.folder, {'schema': 1}, NOW)
        self.assertEqual(target.name, 'inventory-20261223T073000Z.json')
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        self.assertEqual([p.name for p in self.folder.iterdir()], [target.name])

    def test_failed_write_leaves_nothing(self):
        with self.assertRaises(TypeError):
            inv.write_snapshot(self.folder, {'bad': object()}, NOW)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_prune_keeps_recent_and_unrelated_files(self):
        names = ['inventory-20261122T073000Z.json', 'inventory-20261123T073000Z.json',
                 'inventory-notes.json', 'other.json']
        for name in names:
            (self.folder / name).touch()
        inv.prune(self.folder, NOW, 30)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), sorted(names[1:]))

    def main(self, run):
        script = self.folder / 'probe'
        script.write_text('')
        argv = ['x', '--output-dir', str(self.folder), '--opnsense-url', 'http://127.0.0.1:1',
                '--opnsense-key-file', '/nonexistent', '--probe', str(script)]
        firewall = {'id': 'opnsense', 'kind': 'firewall', 'name': 'opnsense', 'status': 'ok', 'errors': []}
        with mock.patch.object(sys, 'argv', argv), mock.patch.object(inv, 'wait_until_ready'), \
                mock.patch.object(inv, 'collect_opnsense', return_value=firewall), \
                mock.patch.object(inv, 'run_limited', side_effect=run), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            code = inv.main()
        return code, json.loads(next(self.folder.glob('inventory-*.json')).read_text()), err.getvalue()

    def test_one_failure_still_writes_everything_else(self):
        def run(command, *_args, **_kwargs):
            if command[1] == 'list':
                return Guests.PCT.encode() if command[0] == 'pct' else Guests.QM.encode()
            if command[:3] == ['pct', 'exec', '110']:
                raise inv.CollectError('timed out')
            if command[0] == 'qm':
                return json.dumps({'exited': 1, 'exitcode': 0, 'out-data': encoded().decode()}).encode()
            return encoded()

        code, snapshot, stderr = self.main(run)
        self.assertEqual(code, 1)
        statuses = {g['id']: g['status'] for g in snapshot['guests']}
        self.assertEqual(statuses['110'], 'error')
        self.assertEqual((statuses['pve'], statuses['214'], statuses['220'], statuses['opnsense']),
                         ('ok', 'ok', 'stopped', 'ok'))
        self.assertIn('110 nginx: timed out', stderr)

    def test_failed_listing_is_recorded(self):
        def run(command, *_args, **_kwargs):
            if command[1] == 'list':
                raise inv.CollectError('exited 2')
            return encoded()

        code, snapshot, _ = self.main(run)
        self.assertEqual(code, 1)
        self.assertEqual(snapshot['errors'], ['listing lxc guests: exited 2', 'listing vm guests: exited 2'])

    def test_clean_run_exits_zero(self):
        code, _, stderr = self.main(lambda command, *a, **k: b'' if command[1] == 'list' else encoded())
        self.assertEqual((code, stderr), (0, ''))


class BootWait(unittest.TestCase):
    def test_waits_for_the_rest_of_ten_minutes(self):
        for uptime, expected in (('100.0 5', 500.0), ('9999.0 5', None)):
            with self.subTest(uptime=uptime), mock.patch.object(inv.time, 'sleep') as sleep, \
                    mock.patch.object(inv.Path, 'read_text', return_value=uptime):
                inv.wait_until_ready()
                self.assertEqual(sleep.call_args and sleep.call_args.args[0], expected)


if __name__ == '__main__':
    unittest.main()
