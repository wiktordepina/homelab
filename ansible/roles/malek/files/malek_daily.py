#!/usr/bin/env python3
"""Run malek's daily sequence: import today's snapshot, update, match.

Exits 1 if any step failed. A failed `update` is tried again, because a feed can
be out of reach for a few minutes. `match` runs even when every try failed, because
whatever does not depend on the failed feed can still be checked. It does not
run without a snapshot from today, because malek refuses to match an earlier
one. Checking here first lets it wait for a snapshot that is late.
"""

import argparse
import datetime
import re
import subprocess
import sys
import time
from pathlib import Path

POLL_SECONDS = 30

UPDATE_TRIES = 3
# Squid answers 503 for minutes after a failed DNS lookup, so trying again
# straight away would get the same answer.
UPDATE_RETRY_SECONDS = 300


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


def update(malek):
    for attempt in range(UPDATE_TRIES):
        if attempt:
            log(f'trying update again in {UPDATE_RETRY_SECONDS} seconds')
            time.sleep(UPDATE_RETRY_SECONDS)
        if succeeded(malek, 'update'):
            return True
    return False


def run(malek, directory, wait):
    snapshot = wait_for_snapshot(directory, wait)
    if snapshot is None:
        log(f'no snapshot from today in {directory}, so nothing was matched')
        return 1
    if not succeeded(malek, 'import', str(snapshot)):
        log('nothing was matched')
        return 1
    updated = update(malek)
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
