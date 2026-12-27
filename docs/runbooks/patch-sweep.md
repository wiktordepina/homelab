# Patch sweep

The weekly patch-drift report says what the fleet is behind on; this runbook is how to act on it. Run a sweep monthly, or sooner when the report shows something urgent (a security bulletin for an exposed service, a pinned component with a CVE).

A sweep is deliberate: every change goes through the normal converge path, one host at a time, with a probe before and after. Nothing here runs unattended.

## 1. Get the full report

The scheduled run only publishes totals, because this repository is public. Print the full report on a workstation:

```bash
./run/patch-report | less
```

It needs SSH to the fleet (the same access as `./run/host-ssh`) and takes about ten seconds. When `gh` is logged in it uses that token for the GitHub release lookups; without one, a few runs in an hour exhaust the unauthenticated limit and the pins show as "Could not check".

Probe a subset with `--only`, which matches the start of a host's name:

```bash
./run/patch-report --only 206 pve
```

Keep the report out of the repository, issues and PR text, and do not leave it in a shared directory: a per-host list of missing fixes is a map for an attacker.

## 2. Sort the findings

Every line of the report falls into one of five buckets. Work through them in this order: a converge installs updates, which can add restart debt, so restarts and reboots come after converges and clear both at once.

| Bucket | Report section | Action |
|---|---|---|
| Already handled | Security column, on a host with unattended-upgrades | Leave it, unless it has sat for more than two days |
| Converge | Other column, Container images (`newer image on the registry`) | Converge the host |
| Pin bump | Pinned components, Container images (`tag rebuilt upstream`) | Branch, bump, PR, converge |
| Restart debt | Restart / reboot column | Restart services, or reboot the guest |
| Kernel and PVE | `kernel:` lines, the `pve` row | Reboot the VM; PVE by hand |

Unreachable hosts are a finding of their own: find out why before trusting the rest of the report.

## 3. Already handled

Guests (through `base`) and the PVE host install Debian security updates daily, security suite only. Debian randomises the two apt timers, so on some hosts the install runs before the list refresh and a fix lands up to a day late. A security package pending for one day is expected.

If one has been pending for longer, check the host:

```bash
./run/host-ssh <vmid> 'unattended-upgrade --dry-run --debug 2>&1 | grep -E "Allowed origins|pkgs that look like"'
./run/host-ssh <vmid> 'journalctl -u apt-daily -u apt-daily-upgrade --since -3d --no-pager | tail -20'
```

An "apt lists Nd old" note means the daily refresh is not running at all. Converging the host reinstates the timers.

## 4. Converge

A converge runs `base` (`apt upgrade`, autoremove), re-pulls every image the host runs and restarts containers whose image changed, and runs each role's own update step (`pihole -up` on 100). That clears moving-tag images and most of the Other column.

`base` uses a plain `apt upgrade`, which holds back a package that needs a new dependency or the removal of another. If the Other column still lists packages after a converge, look at what a full upgrade would do before running it:

```bash
./run/host-ssh <vmid> 'apt-get -s full-upgrade | grep -E "^(Inst|Remv)"'
./run/host-ssh <vmid> 'apt-get -y full-upgrade'
```

Do not run the second line if the first shows a removal you do not expect.

Snapshot before converging. A converge can pull an image that migrates its data, and state lives in more places than the `pve_extra` mounts: Docker named volumes and service databases sit on the guest's own root disk. Snapshot the root disk of every guest you converge, plus each `pve_extra` dataset it has:

```bash
./run/pve-ssh 'zfs snapshot zpool/subvol-<vmid>-disk-0@pre-sweep-<yyyy-mm-dd>'   # LXC root disk
./run/pve-ssh 'zfs snapshot zpool/vm-<vmid>-disk-0@pre-sweep-<yyyy-mm-dd>'       # VM disk
yq '.pve_extra' config/lxc/<vmid>.yaml
./run/pve-ssh 'df --output=source <host-path-from-the-mount>'
./run/pve-ssh 'zfs snapshot <dataset>@pre-sweep-<yyyy-mm-dd>'
```

`df` names the dataset holding a mount's host path. Some services keep their data in a plain directory on the root `zpool` dataset (Home Assistant's `/zpool/homeassistant`, for one), so that snapshot is `zpool@pre-sweep-<yyyy-mm-dd>`, non-recursive. Snapshots cost nothing until the data changes.

> [!WARNING]
> A dispatch with `tf_action=apply` runs `terraform apply` before Ansible, with no confirmation. If the host's YAML has changed since its last apply, or the container drifted, the patch converge becomes a reshape. When in doubt, dispatch `tf_action=plan` first and read the plan.

Probe, converge, probe again, one host at a time:

```bash
./run/patch-report --only <vmid>
gh workflow run _lxc.yml --ref main -f "vmid=<vmid> - <hostname>" -f tf_action=apply
gh run list --workflow _lxc.yml --limit 1
gh run watch <run-id> --exit-status
./run/patch-report --only <vmid>
```

The dropdown value is `<vmid> - <hostname>`, exactly as in the workflow's options. VMs use `_vm.yml` the same way. External hosts use `_external_host.yml -f hostname=<name>`, and only when they are powered on.

Converged with care, or not at all:

- **Hosts running moving tags** (for example Open WebUI's `main` on 207, Home Assistant's `stable` on 206, the `latest` stacks on 205) pull whatever upstream has published when converged. Snapshot first and check the service afterwards.
- **Apply runners (600-699)** are converged only with `bootstrap/apply-runner converge <vmid>` from a checkout of `origin/main`; see the [create-runner runbook](create-runner.md). The report does not probe them.
- **Parked guests** (`start_on_boot: false`, today 220) are not probed either. Do not converge one just to patch it, because an apply starts it; it catches up when it is brought back.

Known converge failures:

- **`Prune images` times out** ("Read timed out. (read timeout=60)") on a host with many old layers. The prune carries on and finishes on the host. Dispatch the converge again.
- **Home Assistant upgraded, remote access still dead.** Nabu Casa cuts off remote access for an HA version named in a security bulletin, and sends an email saying which version to reach. The remote URL then drops the TLS handshake (curl exit 35). Upgrading fixes it; restarting does not.

When a stack moves from a moving tag to a digest pin, remove the old tag on the host after its first converge. Otherwise the converge's image update keeps re-pulling an image nothing runs:

```bash
./run/host-ssh <vmid> 'docker image rm <image>:<old-tag>'
```

To go back, stop the guest and roll back its root disk and its own datasets. `zfs rollback` refuses if a newer snapshot exists; do not add `-r` without checking what it would delete:

```bash
./run/pve-ssh 'pct stop <vmid> && zfs rollback zpool/subvol-<vmid>-disk-0@pre-sweep-<yyyy-mm-dd> && pct start <vmid>'
```

Never roll back `zpool` itself: it holds other services' data. Copy the one directory out of the snapshot instead, with the guest stopped:

```bash
./run/pve-ssh 'rsync -a --delete /zpool/.zfs/snapshot/pre-sweep-<yyyy-mm-dd>/homeassistant/ /zpool/homeassistant/'
```

Then pin the image to the version that worked, or the next converge pulls the bad one again.

Afterwards, delete the snapshots once the services are confirmed healthy:

```bash
./run/pve-ssh 'zfs list -t snapshot -o name,used | grep pre-sweep'
./run/pve-ssh 'zfs destroy <dataset>@pre-sweep-<yyyy-mm-dd>'
```

## 5. Pin bumps

A pinned component moves only when its pin does. For each one behind:

1. Read the upstream release notes between the pinned and the latest version. A major version, a database migration or a removed feature makes it its own change, with its own plan (Jellyfin's is in [upgrade-jellyfin](upgrade-jellyfin.md)). Check that "latest" is the release line actually run: GitHub's latest release can belong to another track.
2. On a topic branch, bump the pin and anything pinned with it (a checksum, a URL). One commit per component.
3. Lint, open a PR, merge, then converge the hosts that use it as in step 4.

For a rebuilt tag (`tag rebuilt upstream`) the version stays the same and only the digest moves. A converge does not clear that row. Get the new digest with:

```bash
docker buildx imagetools inspect <image>:<tag> | awk '/^Digest:/{print $2}'
# sha256:...
```

Pins and where their upstream lives are listed in `config/patching/upstreams.yaml`. A pin is only watched once it has an entry there.

### Python dependencies

The drift report does not cover the toolbox's `uv.lock` or the pinned `requirements.txt` files in the roles. Dependabot does: it raises a pull request for each group of security fixes, as configured in `.github/dependabot.yml`. A role that gains a `requirements.txt` needs its directory added there. Dependabot sees only the packages the file names, so pin the indirect ones too. `./run/lint` installs each file, imports the role's module and fails on any package left unpinned. It does not run the module, so read the release notes of a major version before merging it.

The pull requests also depend on a repository setting that lives only in GitHub. This prints `true` when it is on:

```bash
gh api repos/{owner}/{repo}/automated-security-fixes --jq .enabled
```

If it prints `false`, turn it on:

```bash
gh api -X PUT repos/{owner}/{repo}/automated-security-fixes
```

Dependabot cannot always produce a fix, so list the open alerts during a sweep as well:

```bash
gh api --paginate 'repos/{owner}/{repo}/dependabot/alerts?state=open' \
  --jq '.[] | [.security_advisory.severity, .dependency.manifest_path, .dependency.package.name, .security_vulnerability.first_patched_version.identifier] | @tsv' | sort -u
```

Upgrade only the packages named, so that Ansible itself does not move to a new major version as a side effect:

```bash
cd runner-toolbox && uv lock -P <package>
```

After merging, a toolbox change takes effect on the next workflow run. A role change needs its hosts converged as in step 4.

### GitHub Actions

The workflows pin each action by commit SHA, with its version in a comment. Dependabot raises one pull request a month for all of them, once a release is 14 days old. Its branch only runs `Lint`, on GitHub's own runners, but once merged `actions/checkout` runs on the apply runner, next to the secrets store. Read the release notes first, and check that each SHA is the one its tag points to:

```bash
gh api repos/<owner>/<action>/commits/<tag> --jq .sha
```

GitHub raises no alerts for actions pinned by SHA, so a security fix waits for that pull request too. Check for published advisories during a sweep, and bump the pin by hand if one affects the pinned version:

```bash
grep -rhoE 'uses: [^. ][^@ ]+@' .github/workflows | sed 's/uses: //; s/@//' | sort -u | while read -r action; do
  gh api "advisories?ecosystem=actions&affects=${action}" \
    --jq '.[] | [.severity, .ghsa_id, .vulnerabilities[0].package.name, .vulnerabilities[0].vulnerable_version_range, .vulnerabilities[0].first_patched_version] | @tsv'
done
# no output: no advisories
```

## 6. Restart debt

"Replaced libs still loaded" means a library was upgraded under running processes: they keep the old copy, security fix or not, until they restart. `reboot-required` on an LXC means the same thing, since LXCs share the PVE kernel.

Restart only the listed services when they are few and named:

```bash
./run/host-ssh <vmid> 'systemctl restart <service>'
```

When the list includes `dbus-daemon`, `systemd-logind` or most of the host's daemons (a glibc update does this), reboot the guest instead:

```bash
./run/host-ssh <vmid> 'systemctl reboot'
```

Reboot one guest at a time and wait for it to come back. Never reboot two of the DNS path together (100 Pi-hole, 201 bind9), nor the reverse proxy (110) and the tunnel (208) together. A reboot of 206 can leave Home Assistant's cloud integration stuck in setup; see step 7.

Probe the host again afterwards: the row should drop out of the report.

## 7. Kernels and the PVE host

A `kernel:` line on a VM means it runs an older kernel than the newest installed. Reboot it as in step 6.

PVE takes only Debian security updates unattended; Proxmox packages and kernels arrive by hand:

```bash
./run/pve-ssh -t 'apt update && apt full-upgrade'   # -t: apt may ask about a changed config file
```

Always `full-upgrade` on PVE, never `upgrade`, which can hold back packages that need new dependencies.

Before rebooting into a new kernel, confirm the NVIDIA module was built for it:

```bash
./run/pve-ssh 'ls /boot/vmlinuz-*; dkms status'
./run/pve-ssh gpu-drivers-module-check        # prints nothing when every kernel has the module
```

Every kernel that can boot needs a line `nvidia-tesla-535/<version>, <kernel>, x86_64: installed`. If the new kernel has none, do not reboot: the host comes up without its GPU and the GPU containers fail.

The reboot takes every guest down, including DNS, the proxy and the apply runner, so names do not resolve and no workflow can run until they are back. `./run/pve-ssh` uses a bare address and keeps working. Check that nothing is applying, then reboot:

```bash
gh run list --status in_progress
./run/pve-ssh 'systemctl reboot'
```

Then check:

```bash
./run/pve-ssh 'uname -r; nvidia-smi -L; systemctl --failed --no-legend; pct list; qm list'
./run/host-ssh 204 'nvidia-smi -L'
./run/patch-report --only pve
```

Every guest restarts at once, and the spinning pool is saturated for several minutes; services are slow to start. Home Assistant's cloud integration can hang in setup during that window ("Waiting for integrations to complete setup: cloud" in its log, remote URL dead, HA otherwise up). Once the host has settled, restart the container:

```bash
./run/host-ssh 206 'docker restart homeassistant'
```

I/O pressure (`/proc/pressure/io`) stays high on this host even when idle: ZFS's `txg_sync` thread sleeps in uninterruptible wait, which counts as I/O pressure. Judge load by `zpool iostat -vl` latencies instead.

Once a new kernel has run without trouble for a while, remove the old ones with the [prune-pve-kernels runbook](prune-pve-kernels.md).

## 8. Close the sweep

- Run `./run/patch-report` once more. What remains should be deliberate: deferred pins, hosts left alone.
- Give each deferred item a card, with the reason it waits.
- Delete the pre-sweep snapshots.
