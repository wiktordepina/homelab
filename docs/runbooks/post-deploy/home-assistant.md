# Home Assistant: post-deploy setup

## What the service is

Home Assistant runs as a docker container deployed via the `containers` Ansible role from the stack at `config/docker/homeassistant/`, in a dedicated LXC (206) at `10.20.1.206`. It uses host networking so that local-discovery protocols (SSDP, mDNS) work for device pairing.

Persistent config flow: `/zpool/homeassistant` on the Proxmox host -> `/mnt/homeassistant` in the LXC -> `/config` in the container.

## 1. Initial onboarding (interactive)

After `ansible_lxc 206` completes, browse to `http://10.20.1.206:8123` (or `http://homeassistant.home.matagoth.com:8123` once DNS is applied). HA presents a one-time onboarding wizard:

- Create the owner account.
- Set location, time zone (`Europe/London`), unit system.
- Skip the integration auto-discovery step until after the trusted-proxies configuration is in place; otherwise integrations bind to the wrong external URL and have to be re-paired.

## 2. Trust the reverse proxy

Until the service knows it is behind the proxy, it rejects forwarded headers and returns a 400 "Loopback / private network address detected" error when reached through the proxy hostname.

Edit `/mnt/homeassistant/configuration.yaml` (on LXC 206) and add:

```yaml
http:
  use_x_forwarded_for: true
  trusted_proxies:
    - 10.20.1.10   # nginx reverse proxy (LXC 110)
  ip_ban_enabled: true
  # Deliberately no login_attempts_threshold. HA's default is unlimited, and a
  # finite value locks the Nabu Casa remote URL out; see "Nabu Casa remote URL
  # returns 403" below.
```

Restart HA: **Settings -> System -> Restart** (or `docker restart homeassistant` on the LXC). After restart, `https://homeassistant.homelab.matagoth.com` should load.

### Nabu Casa remote URL returns 403 Forbidden

Symptom: the `*.ui.nabu.casa` URL answers `403 Forbidden` for everyone, while the LAN hostname works. Confirm with:

```sh
./run/host-ssh 206 'cat /mnt/homeassistant/ip_bans.yaml'
./run/host-ssh 206 'grep -h "http.ban" /mnt/homeassistant/home-assistant.log.1 /mnt/homeassistant/home-assistant.log | tail'
```

Expected when this is the problem: a `127.0.0.1:` entry in `ip_bans.yaml`, and log lines like
`Login attempt or request with invalid authentication from localhost (127.0.0.1). Requested URL: '/media/system/js/core.js'` followed by `Banned IP 127.0.0.1 for too many login attempts`.

Why it happens: the Nabu Casa tunnel terminates inside HA over loopback and forwards no client address, so every remote visitor (you, the companion app, and internet scanners) is `127.0.0.1` to HA. Any request answered `401` counts as a failed login for that address, the counter is cumulative for the life of the process, and the Nabu Casa hostname is discoverable through certificate-transparency logs, so scanners probing for CMS paths hit it regularly. With `login_attempts_threshold` set, loopback is eventually banned and the whole remote path goes dark. Adding `127.0.0.1` to `trusted_proxies` does nothing here: there is no forwarded header to trust.

Recover:

```sh
./run/host-ssh 206 'sed -i "/^127\.0\.0\.1:/,/banned_at/d" /mnt/homeassistant/ip_bans.yaml && docker restart homeassistant'
```

The restart is required: bans are loaded into memory at startup and editing the file alone does not lift one. Then make sure `login_attempts_threshold` is absent from the `http:` block, otherwise it will happen again. The ban feature cannot protect the Nabu Casa path (it can only ever ban loopback), so nothing is lost; for real brute-force protection enable TOTP MFA on the owner account under **Profile -> Security**.

This is *not an automation candidate* in its current form because HA writes to `configuration.yaml` itself (the UI persists changes there). Templating it from Ansible would clobber any UI-driven edits on the next `ansible_lxc` run. The right fix in the long run is to use HA's environment-variable form of the same setting, if upstream offers one.

## 3. Philips Hue integration (interaction at the device)

With `network_mode: host` already set in the docker-compose, HA can see the Hue Bridge over SSDP without any further config:

- **Settings -> Devices & services -> Add integration -> Philips Hue**.
- HA should auto-detect the Bridge IP on the LAN.
- Press the physical link button on the Bridge when prompted.

If the Bridge does not appear in auto-discovery, add it manually using its LAN IP (find it in the OPNsense DHCP leases at `https://opnsense.homelab.matagoth.com`). There is no IaC equivalent: pairing requires the physical button press.

## 4. Long-lived access token for monitoring (deferred)

Prometheus is not yet wired to scrape HA. When you want to enable it:

1. In HA: **Profile (bottom-left) -> Security -> Long-lived access tokens -> Create token**. Name it `prometheus`. Copy the token (only shown once).
2. Store the token on the Proxmox host: append `export HA_PROM_TOKEN='<token>'` to `/zpool/secrets/homeassistant.sh`, mode `0644`.
3. Make the `prometheus` role write the token to `/etc/prometheus/ha_token` (`0640 root:prometheus`). It does not do this yet, and it copies `prometheus.yaml` as it is, so a variable in that file would reach Prometheus unexpanded.
4. Add to `ansible/roles/prometheus/files/prometheus.yaml`:
   ```yaml
   - job_name: homeassistant
     metrics_path: /api/prometheus
     scheme: http
     authorization:
       credentials_file: /etc/prometheus/ha_token
     static_configs:
       - targets: ["10.20.1.206:8123"]
         labels:
           app: homeassistant
   ```
5. Re-run `ansible_lxc 210`.

This is *deferred* until monitoring is wired up, and is an *automation candidate* if upstream ever offers a non-interactive way to mint a service token.

## 5. Cloudflare Tunnel exposure (deferred)

Public access to `homeassistant.matagoth.com` is currently set up manually in the Cloudflare dashboard, the same way `ntfy.matagoth.com` is. See [concepts/domains-and-tls](../../concepts/domains-and-tls.md) for context. This step is deferred and is an *automation candidate* when the tunnel routing itself moves into IaC.
