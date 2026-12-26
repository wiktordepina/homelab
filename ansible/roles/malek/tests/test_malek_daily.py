"""Unit tests for the daily sequence. Run from the role directory:

    python3 -m unittest discover -s tests
"""

import contextlib
import datetime
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_spec = importlib.util.spec_from_file_location(
    'malek_daily', Path(__file__).parent.parent / 'files' / 'malek_daily.py')
daily = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(daily)


class Daily(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.inventory = self.root / 'inventory'
        self.inventory.mkdir()
        self.calls = self.root / 'calls'
        self.today = datetime.datetime.now(datetime.UTC)

    def snapshot(self, days_ago=0, clock='073048'):
        day = self.today - datetime.timedelta(days=days_ago)
        path = self.inventory / f'inventory-{day:%Y%m%d}T{clock}Z.json'
        path.touch()
        return path

    def run_daily(self, failing='', wait=0, failures=99):
        """Run against a stand-in malek that records its arguments.

        The step named by `failing` fails that many times, then succeeds.
        """
        malek = self.root / 'malek'
        malek.write_text(f'#!/bin/sh\necho "$@" >> {self.calls}\n'
                         f'[ "$1" != "{failing}" ] || [ "$(grep -c "^$1" {self.calls})" -gt {failures} ]\n')
        malek.chmod(0o755)
        self.output = io.StringIO()
        with contextlib.redirect_stdout(self.output):
            code = daily.run(str(malek), self.inventory, wait)
        return code, self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_runs_every_step_on_the_newest_snapshot_of_today(self):
        self.snapshot(days_ago=1, clock='235959')
        self.snapshot(clock='073048')
        newest = self.snapshot(clock='081500')
        self.assertEqual(self.run_daily(), (0, [f'import {newest}', 'update', 'match']))

    def test_yesterdays_snapshot_is_not_matched_again(self):
        self.snapshot(days_ago=1)
        self.assertEqual(self.run_daily(), (1, []))
        self.assertIn('no snapshot from today', self.output.getvalue())

    def test_unfinished_and_foreign_files_are_ignored(self):
        path = self.snapshot()
        path.rename(self.inventory / f'.{path.name}.tmp')
        (self.inventory / 'inventory-latest.json').touch()
        self.assertEqual(self.run_daily(), (1, []))

    def test_failed_import_stops_before_match(self):
        path = self.snapshot()
        self.assertEqual(self.run_daily(failing='import'), (1, [f'import {path}']))

    def test_failed_update_still_matches_and_fails(self):
        path = self.snapshot()
        with mock.patch.object(daily.time, 'sleep') as sleep:
            result = self.run_daily(failing='update')
        updates = ['update'] * daily.UPDATE_TRIES
        self.assertEqual(result, (1, [f'import {path}', *updates, 'match']))
        self.assertEqual(sleep.call_args_list, [mock.call(daily.UPDATE_RETRY_SECONDS)] * (daily.UPDATE_TRIES - 1))
        self.assertIn('update failed (exit 1)', self.output.getvalue())

    def test_update_that_recovers_is_a_success(self):
        path = self.snapshot()
        with mock.patch.object(daily.time, 'sleep'):
            result = self.run_daily(failing='update', failures=1)
        self.assertEqual(result, (0, [f'import {path}', 'update', 'update', 'match']))

    def test_failed_match_fails(self):
        self.snapshot()
        self.assertEqual(self.run_daily(failing='match')[0], 1)

    def test_waits_for_a_late_snapshot(self):
        with mock.patch.object(daily.time, 'sleep', side_effect=lambda _: self.snapshot()) as sleep:
            code, calls = self.run_daily(wait=3600)
        self.assertEqual((code, len(calls), sleep.call_count), (0, 3, 1))


if __name__ == '__main__':
    unittest.main()
