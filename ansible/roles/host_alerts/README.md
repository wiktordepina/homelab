# host_alerts

Sends an ntfy alert when a watched systemd unit on the host fails, and gives other roles a single command for raising their own alerts.

## Description

Runs on the PVE host, and on a guest whose role depends on it (`malek`). It installs:

- `/usr/local/sbin/host-alert`, which posts a message (high priority by default) to the `homelab-alerts` ntfy topic, prefixing the title with the short hostname. It posts straight at the ntfy container rather than through DNS and the reverse proxy, the same way `backup_pull` does.
  - `host-alert <title> <message>` sends the given text.
  - `host-alert --unit <unit>` reports that `<unit>` failed, with its last 10 journal lines from this boot.

  The priority is `high` unless `HOST_ALERT_PRIORITY` sets another ntfy priority, such as `default`. Bodies are cut to 3000 bytes of valid UTF-8, because ntfy has no attachment cache here and refuses longer or non-UTF-8 bodies. The credentials reach curl as a config on stdin, so they never appear in the process list. A failing post is retried for up to ten minutes.
- `host-alert@.service`, a template that runs `host-alert --unit %i`. It wants and orders after `network-online.target`, and requires the credentials file's directory to be mounted.
- A drop-in `/etc/systemd/system/<unit>.d/host-alert.conf` with `OnFailure=host-alert@%n.service` for each unit in `host_alerts_units`. Drop-ins for units removed from the list are deleted. systemd is reloaded before the role ends, so roles that run later start their units with the alert in place.

The ten-minute retry matters at boot. Units that fail early, such as the GPU boot chain, fail before `pve-guests` starts the ntfy container (LXC 202). The alert waits for 202 to come up instead of being lost.

A boot where the same root cause fails several watched units sends one alert per unit.

## Variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `host_alerts_units` | | `[]` | Full unit names to watch, such as `nvidia-device-nodes.service`. Template instances (`foo@bar.service`) are refused |
| `host_alerts_ntfy_url` | | `http://10.20.1.202` | ntfy base URL |
| `host_alerts_ntfy_topic` | | `homelab-alerts` | ntfy topic |
| `host_alerts_ntfy_creds_file` | | `/zpool/secrets/ntfy.sh` | Shell file defining `NTFY_CREDS` (`user:password`, or `:token`) |

## On a guest

The defaults are PVE's. A guest's role sets `host_alerts_ntfy_creds_file` to a root-only file it writes itself, holding the token of an ntfy user that can only write to the topic, never the admin login. It also installs `curl`, which the Debian container template lacks. If the guest's outbound traffic is fenced, ntfy's address must be a direct destination.

## Dependencies

None. It is used by `gpu_drivers` on the host, which must run after this role and fails its converge if `host-alert` is missing.

## Example usage

In `config/pve/playbook.yaml`:

```yaml
roles:
  - role: host_alerts
    vars:
      host_alerts_units:
        - nvidia-device-nodes.service
        - nvidia-persistenced.service
  - gpu_drivers
```

## Checking

Which units are watched:

```bash
./run/pve-ssh 'systemctl show -p OnFailure nvidia-device-nodes nvidia-persistenced'
```

Send a test alert through the same path a failed unit takes, then clear the failed test unit:

```bash
./run/pve-ssh 'systemd-run --unit=host-alert-test -p OnFailure=host-alert@host-alert-test.service.service /bin/false; sleep 5; journalctl -u host-alert@host-alert-test.service.service -n 5 --no-pager; systemctl reset-failed host-alert-test'
```

Send a plain message:

```bash
./run/pve-ssh "host-alert 'Test' 'host-alert works'"
```
