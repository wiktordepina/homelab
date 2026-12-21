---
name: patch-sweep
description: Run a homelab patch sweep from the patch-drift report - converge hosts, bump pins, clear restart debt and plan PVE reboots, one host at a time with the operator's approval. Use when asked for a patch sweep, to act on the drift report, or to catch up on updates across the fleet.
---

# /patch-sweep

Follow [docs/runbooks/patch-sweep.md](../../../docs/runbooks/patch-sweep.md). It is the procedure; this file only adds how Claude runs it.

## Start

1. Read the runbook in full.
2. Run `./run/patch-report` and keep the output in the session scratchpad, never in the repository.
3. Sort every finding into the runbook's five buckets and show the plan as a table: host, bucket, proposed action, and whether it needs a snapshot first. Say which items you propose to defer and why.
4. Wait for the operator to approve or trim the plan before changing anything.

## Rules

- **Ask before every change to a host,** naming it: each workflow dispatch, snapshot, service restart and reboot. An approval covers the host and action it named, not the rest of the plan.
- **One host at a time.** Probe with `./run/patch-report --only <vmid>` before and after each host, and report the difference.
- **The runner is the only execution surface.** Converge through the `_lxc.yml`, `_vm.yml` and `_external_host.yml` workflows. Never run `terraform` or `ansible` from the workstation, never `pct`, and never converge an apply runner: those go through `bootstrap/apply-runner`, which is the operator's to run.
- **PVE is the operator's.** Propose its `apt full-upgrade` and reboot with the runbook's DKMS check; do not run them. Snapshots and read-only checks on PVE through `./run/pve-ssh` are fine once approved.
- **No findings in public text.** The repository is public. Pin-bump commits and PRs name the component and versions, never which host is missing which fix, pending package lists, restart debt or anything else from the report.
- **Pin bumps follow the repository's PR rules:** a topic branch, one commit per component, release notes read first, major versions raised with the operator before any change.
- **Waits run in the background.** Watch workflow runs with `gh run watch` in a background command rather than a long foreground sleep.

## Finish

The last two steps use the operator's companion tooling (a board and `mc-tool-reminders`); skip them where those are not installed.


- Run `./run/patch-report` once more and summarise what changed, what remains and why.
- Offer a board card for each deferred item, and the deletion of each pre-sweep snapshot once its host is healthy.
- Set the next sweep's reminder, for 09:00 on the first Monday of next month (after that morning's drift report): `mc-tool-reminders set '<yyyy-mm-dd> 9am' 'Run /patch-sweep in homelab'`. Reminders do not repeat, so each sweep sets the next.
