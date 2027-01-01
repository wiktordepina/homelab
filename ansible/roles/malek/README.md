# malek

Runs malek once a day on its own LXC: it matches PVE's inventory of the homelab against public vulnerability data and keeps the findings and daily counts. What malek matches and how to read its report are in its own repository (`matagoth-zaibatsu/malek`, `README.md`); this README covers how it is deployed.

## The daily run

`malek.timer` starts `malek.service` at 08:30 on this host's clock (UTC), after the inventory's longest possible run on PVE. The service runs `malek-daily`, which:

1. waits up to an hour for a snapshot dated today, then imports the newest one;
2. runs `malek update`, up to three times, five minutes apart: squid keeps answering 503 for a few minutes after a failed DNS lookup;
3. runs `malek match`, even when `update` failed, because whatever does not depend on the failed feed can still be checked.

It fails if any step failed. Without a snapshot from today, or when the import failed, it stops before `match`, because malek refuses to match an earlier day's snapshot. A day that was missed stays missing.

A failure sends one ntfy alert through the `host_alerts` role. `match` fails whenever something that should have been checked was not, and its alert names up to three causes; the report lists everything. A guest the inventory could not read therefore alerts twice, once from PVE and once from here. Nothing alerts when this host itself is down.

The converge ends by logging in to ntfy with the token, without sending anything, so it fails if ntfy's host has not been converged with the `malek` user. It enables the timer but does not start a run. A run takes hours when the cache is empty, and it fails when any guest or feed does.

A run that succeeds sends nothing, whatever it found. Findings are only stored, and `malek-report` is the only way to see them: no alert does not mean nothing needs patching.

## Reading the results

```bash
./run/host-ssh 221 'malek-report'          # the newest day; add --all or --date YYYY-MM-DD
./run/host-ssh 221 'malek-report counts'   # one line per day
./run/host-ssh 221 'systemctl list-timers malek.timer; journalctl -u malek --since -24h --no-pager'
```

Use `malek-report`, not `malek`: as root, `malek` opens an empty database of root's own.

## The fences

- **Inbound**, a table of the role's own, `inet ingress`: SSH from the usual sources and node_exporter from Prometheus. malek listens on nothing.
- **Outbound**, the `egress_proxy` role: the service reaches the internet through squid. squid allows only the names in `malek_egress_allowlist`: the feeds, the sources of the apps' own advisories (GitHub, OSV and Codeberg), Proxmox's forum for its advisories, FreeBSD's VuXML and OPNsense's package repository for the firewall, and the registries the homelab's images come from. ntfy is the only LAN destination besides the resolver. To see what a new image needs, set `malek_egress_enforce: false` for one run and read squid's log, as the [egress_proxy](../egress_proxy/README.md#observation-then-enforcement) role describes.

GitHub allows 60 requests an hour without a token, shared by everything behind the house's address. An update needs about 16, so the three tries fit, but several runs by hand within an hour may not.

An image from a registry that is not on the allowlist cannot be fetched, and fails the run every day until it is added. Registries hand their layers to other hosts, sometimes to several. A domain that belongs to the registry can be allowed with a leading dot. Never allow a shared storage domain that way, because anyone can have a bucket there.

## Installing a release

`malek_version`, `malek_commit` and `malek_sha256` pin a release on the forge. It is checked and downloaded on the apply runner and copied here, as the [moebius](../moebius/README.md#installing-a-release) role does, so this host never holds a forge credential.

Grype and Syft come from their GitHub releases, checked by sha256. Their versions are the ones in the `mise.toml` of the pinned malek release. Change them together with malek: it recognises some of Grype's warnings by their wording, and a new Syft makes it fetch every image again.

A new malek upgrades the database when it first opens it, and an older one refuses the result. How to go back is in the [post-deploy runbook](../../../docs/runbooks/post-deploy/malek.md#going-back-to-an-older-release).

## What lives where

| Path | Owner, mode | Contents |
|------|-------------|----------|
| `/usr/local/bin/malek`, `grype`, `syft` | root `0755` | The pinned binaries |
| `/usr/local/bin/malek-daily` | root `0755` | The daily sequence, from `files/malek_daily.py` |
| `/usr/local/sbin/malek-report` | root `0755` | Reads the results as the service user |
| `/opt/malek/*.tar.gz` | root `0644` | The Grype and Syft downloads, kept so a changed pin is noticed |
| `/etc/malek/ntfy.sh` | root `0600` | The ntfy token `host-alert` uses |
| `/var/lib/malek/` | malek `0750` | `malek.db`; a bind mount of `/zpool/malek` on PVE, with 14 daily snapshots |
| `/var/cache/malek/` | malek `0750` | Feeds, Grype's data, one package list per image, and `tmp/`, where Syft unpacks images. Safe to delete between runs |
| `/mnt/inventory/` | read-only | A bind mount of `/zpool/inventory` on PVE |

Images are unpacked under `/var/cache/malek/tmp` because Debian 13 keeps `/tmp` in memory.

## Secrets

`MALEK_FORGE_TOKEN` in `/pve/secrets/malek.sh`, and `NTFY_MALEK_PASSWORD_HASH` and `NTFY_MALEK_TOKEN` in `/pve/secrets/ntfy.sh`, which the `ntfy` role reads too. The ntfy user can write to `homelab-alerts` and read nothing. How each is made and rotated is in the [post-deploy runbook](../../../docs/runbooks/post-deploy/malek.md).

## Tests

```bash
cd ansible/roles/malek && python3 -m unittest discover -s tests
```
