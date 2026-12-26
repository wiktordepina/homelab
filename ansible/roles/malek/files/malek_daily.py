#!/usr/bin/env python3
"""Run malek's daily sequence: import today's snapshot, update, match.

Exits 1 if any step failed. `match` runs after a failed `update`, because
whatever does not depend on the failed feed can still be checked. It does not
run without a snapshot from today: malek would match yesterday's again and save
today's answers over yesterday's counts.
"""

import argparse
import datetime
import re
import subprocess
import sys
import time
from pathlib import Path

POLL_SECONDS = 30


def log(message):
    print(f'malek-daily: {message}', flush=True)


def todays_snapshot(directory, today):
    """Return the newest snapshot dated today (UTC), or None."""
    name = re.compile(rf'inventory-{today:%Y%m%d}T\d{{6}}Z\.json')
    return max((path for path in directory.iterdir() if name.fullmatch(path.name)), default=None)


def wait_for_snapshot(directory, wait):
    deadline = time.monotonic() + wait
    while True:
        snapshot = todays_snapshot(directory, datetime.datetime.now(datetime.UTC))
        if snapshot or time.monotonic() >= deadline:
            return snapshot
        time.sleep(POLL_SECONDS)


def succeeded(malek, *args):
    code = subprocess.run([malek, *args], check=False).returncode
    if code:
        log(f'{args[0]} failed (exit {code})')
    return code == 0


def run(malek, directory, wait):
    snapshot = wait_for_snapshot(directory, wait)
    if snapshot is None:
        log(f'no snapshot from today in {directory}, so nothing was matched')
        return 1
    if not succeeded(malek, 'import', str(snapshot)):
        log('nothing was matched')
        return 1
    updated = succeeded(malek, 'update')
    matched = succeeded(malek, 'match')
    return 0 if updated and matched else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--malek', default='malek')
    parser.add_argument('--inventory', type=Path, required=True)
    parser.add_argument('--wait', type=int, default=0, help="seconds to wait for today's snapshot")
    args = parser.parse_args()
    return run(args.malek, args.inventory, args.wait)


if __name__ == '__main__':
    sys.exit(main())
