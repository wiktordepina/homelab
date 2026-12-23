# homelab_inventory

Writes a daily JSON inventory of PVE, every guest and OPNsense to the zpool, so that other tools can see what the homelab runs without access to any host.

## Description

Runs on the PVE host. A daily timer runs `/usr/local/sbin/homelab-inventory`, which:

1. Lists guests with `pct list` and `qm list`, so guests missing from `config/` still appear. Templates are skipped. Stopped guests are listed but not probed.
2. Pipes one fixed, read-only probe (`files/probe.py`) into each running guest, through `pct exec` for containers and the guest agent for VMs, and runs it on PVE itself. Each guest has a time limit and an output limit.
3. Makes one fixed `GET` to OPNsense's `core/firmware/info`.
4. Writes `/zpool/inventory/inventory-<UTC timestamp>.json` (mode `0644`) under a temporary name, renames it, and deletes snapshots older than `homelab_inventory_keep_days`.

If anything fails, the failure is recorded in the snapshot, the rest still complete, and the service exits non-zero. List `homelab-inventory.service` in `host_alerts_units` to turn that into one ntfy alert per run. A guest that stays broken alerts every day.

A run that starts within ten minutes of PVE booting waits until ten minutes of uptime, because guests that have started are not yet ready.

A converge enables the timer but never runs the inventory. Otherwise one broken guest would fail the whole PVE converge.

## The snapshot

The top level holds `schema`, `collected_at`, `errors` (a guest list that could not be read) and `guests`. Each guest has `id`, `kind` (`host`, `lxc`, `vm` or `firewall`), `name`, `errors` and a `status`:

| `status` | Meaning |
|---|---|
| `ok` | Every section was read |
| `partial` | The guest answered, but at least one section or app failed |
| `error` | The probe failed, so there is no data |
| anything else | The state Proxmox reported, normally `stopped`; not probed |

A probed guest also has `sections`, which gives every section below its own `status` (`ok`, `error` or `not_installed`). A section that is not `ok` is `null`, never an empty list, so "could not read" is never mistaken for "nothing there".

| Section | Contents |
|---|---|
| `os`, `kernel` | Release, running and newest installed kernel, reboot flag |
| `packages` | Debian packages with their source package and versions |
| `stale_libraries` | Processes still using a deleted library |
| `containers` | Running containers: name, image, digests, and the image's version label |
| `apps` | Known software from outside Debian, with its version |
| `unpackaged` | Other running programs that no Debian package owns, by path |
| `listening` | Listening ports. `other_namespace` marks a port held by a host-network container, whose process is not named |
| `nginx` | Whether `http2` and `http3` are on in any server block |
| `sshd` | Whether `password_authentication` and `root_password_login` are on |

Only processes in the host's own PID namespace count, because PVE sees every container's processes and a Docker host sees its containers'.

`unpackaged` does not catch Python or Node apps, which run under a packaged interpreter, or tools that are not running.

The weekly drift report (`runner-toolbox/scripts/patch_report.py`) has its own probe, which overlaps with this one on kernels, deleted libraries and containers. A fix to how either reads those probably belongs in both.

The snapshots map the fleet's versions and open ports. Mount the dataset only into a container that needs it, and read-only.

The probe never outputs container environment variables, configuration files or command lines, and its errors never quote a command's output. The collector drops any field it does not expect. To collect something new, add it both to `files/probe.py` and to `SECTIONS` in `files/homelab_inventory.py`.

## Variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `homelab_inventory_dataset` | | `zpool/inventory` | Dataset for the snapshots, created if missing |
| `homelab_inventory_schedule` | | `*-*-* 07:30:00` | systemd `OnCalendar`. The default is after PVE's own upgrade window |
| `homelab_inventory_keep_days` | | `30` | Days of snapshots to keep |
| `homelab_inventory_opnsense_url` | | `https://opnsense.homelab.matagoth.com` | OPNsense base URL. The reverse proxy's name, because the firewall's own certificate is self-signed |
| `homelab_inventory_opnsense_key_file` | | `/zpool/secrets/opnsense-malek.txt` | The API key, described below |

## The OPNsense key

Create a dedicated OPNsense user holding only the `System: Firmware` privilege, generate an API key for it, and place the downloaded file (one `key=` line and one `secret=` line) on PVE by hand:

```bash
./run/pve-ssh 'umask 077; cat > /zpool/secrets/opnsense-malek.txt' < <downloaded-key-file>
./run/pve-ssh 'stat -c "%a %U %n" /zpool/secrets/opnsense-malek.txt'
# 600 root /zpool/secrets/opnsense-malek.txt
```

It is `0600`, unlike the rest of the secrets store, to keep it out of the apply runner's `/pve/secrets` mount. That is a limit, not a guarantee: the runner configures PVE as root, so a compromised runner could still read it. The reverse proxy also sees it in clear, because it ends the TLS connection. The privilege allows updating and rebooting the firewall, so either one being compromised would give an attacker that too. That risk is accepted.

## Dependencies

None. Runs on the PVE host, which has ZFS and Python. Guests need Python 3.11 or newer, and VMs need the QEMU guest agent.

## Example usage

In `config/pve/playbook.yaml`:

```yaml
roles:
  - role: host_alerts
    vars:
      host_alerts_units:
        - homelab-inventory.service
  - homelab_inventory
```

## Checking

What the last run did, and when the next one is:

```bash
./run/pve-ssh 'systemctl list-timers homelab-inventory.timer; journalctl -u homelab-inventory.service -n 20 --no-pager'
```

Run it now, then show each guest's status in the newest snapshot:

```bash
./run/pve-ssh 'systemctl start homelab-inventory.service'
./run/pve-ssh 'jq -r ".guests[] | [.id, .name, .status, (.errors | join(\"; \"))] | @tsv" "$(ls /zpool/inventory/inventory-*.json | tail -1)"'
```

Confirm that an unprivileged container's root could read it:

```bash
./run/pve-ssh 'setpriv --reuid 100000 --regid 100000 --clear-groups head -c 60 "$(ls /zpool/inventory/inventory-*.json | tail -1)"'
```

### Searching a snapshot for secrets

`tests/check_secrets.py` looks for known secrets in a snapshot and reports names, never values. It runs where the secrets already are, so none of them leave their host. Values under 8 characters are skipped. So are variables whose name marks them as a user, host, address, port, URL or public key, unless the name also says password, secret or token, or the URL contains a login. Skipped names are listed. A line that is not an assignment, as in a key file, is searched for whole.

```bash
script="$(cat ansible/roles/homelab_inventory/tests/check_secrets.py)"
snapshot="$(mktemp)"
./run/pve-ssh 'cat "$(ls /zpool/inventory/inventory-*.json | tail -1)"' > "$snapshot"

# The secrets store, on PVE
./run/pve-ssh "python3 -c $(printf %q "$script") store" < "$snapshot"
# Container environments, on each Docker host
./run/host-ssh <vmid> "python3 -c $(printf %q "$script") containers" < "$snapshot"

rm "$snapshot"
```

## Tests

```bash
cd ansible/roles/homelab_inventory && python3 -m unittest discover -s tests
```
