# Rotate the wildcard SSL certificate

The LAN-side reverse proxy (LXC 110, `nginx`) terminates TLS for `*.homelab.matagoth.com` using a wildcard certificate. The certificate is issued by Let's Encrypt over a DNS-01 challenge against Cloudflare, and renewed automatically by certbot running on the proxy container.

This runbook covers what to do when **automatic renewal stops working**, either silently, when the certificate is approaching expiry without having been renewed, or noisily, when a renewal attempt has produced an error. It also includes the exact commands for first-time issuance, in case the certificate is ever destroyed and needs to be re-created from scratch. Routine operation needs no manual intervention.

For the design context (which zone this certificate covers, why TLS terminates only at the proxy, the relationship to the public zone), see [concepts/domains-and-tls](../concepts/domains-and-tls.md).

## Pre-conditions

The certificate-renewal mechanism is wired up by the `certbot` and `nginx_reverse_proxy` Ansible roles when LXC 110 is configured. If LXC 110 has been provisioned but configuration has not run successfully, this runbook does not apply yet; run `ansible_lxc 110` first.

The renewal mechanism uses a Cloudflare API token for the DNS-01 challenge against the public zone. The token is one of the homelab's secrets, `CLOUDFLARE_API_TOKEN` in `/zpool/secrets/cloudflare.sh` on PVE, and is mounted into the runner. If renewal is failing because of a credential problem, the fix is to refresh the token there, not to change anything inside the proxy container.

## Diagnose first

The most useful first step is to confirm the failure mode. Three states are possible.

```mermaid
flowchart TD
    A["Expiry of cert.pem on 110"] -- "more than 30 days" --> B{"Does nginx serve<br/>the same date?"}
    B -- "yes" --> OK["Healthy, stop here"]
    B -- "no" --> R["Reload nginx,<br/>check the deploy hook"]
    A -- "less than 30 days" --> C{"certbot-renew.timer<br/>active?"}
    C -- "no" --> T["Converge 110"]
    C -- "yes" --> L{"Error in the<br/>certbot log"}
    L -- "propagation" --> P["Longer propagation wait"]
    L -- "credentials" --> K["New Cloudflare token"]
    L -- "rate limit" --> W["Wait, test with --staging"]
```

**Renewal succeeded recently and the certificate is fresh.** Check the certificate's expiry; if it is months away, the system is healthy and there is nothing to do.

```bash
# On LXC 110:
openssl x509 -enddate -noout -in /etc/letsencrypt/live/matagoth.com/cert.pem
systemctl list-timers | grep certbot
```

**Renewal is failing repeatedly.** Certbot logs the failures. Inspect the recent certbot logs on LXC 110 for the error class (DNS propagation timeout, rate limit, credential rejection, account problem) and address that specific cause.

```bash
journalctl -u certbot-renew.service -n 200
ls -lt /var/log/letsencrypt/ | head
```

**Renewal has not been attempted.** The renewal systemd timer is not running, or has been disabled. Check the timer's status on LXC 110; re-enable it if needed (or, more reliably, re-run `ansible_lxc 110` to restore it from the role).

```bash
systemctl status certbot-renew.timer
```

Each of these has a different remedy; running the renewal manually without diagnosing first wastes a renewal attempt against the rate-limited issuer.

## Common remedies

### DNS propagation timeout

Certbot provisions a temporary `_acme-challenge` TXT record for the challenge and waits for it to propagate before asking Let's Encrypt to verify. Slow propagation occasionally causes timeouts. Re-running with a longer `--dns-cloudflare-propagation-seconds` value usually succeeds.

```bash
/opt/certbot/bin/certbot renew --dns-cloudflare-propagation-seconds 120
```

This is a transient failure mode and rarely recurs; if it recurs, the problem is more likely with Cloudflare than with the homelab. To check that public DNS sees the challenge records, ask a public resolver for both while certbot is waiting; they do not exist at any other time:

```bash
dig +short TXT _acme-challenge.matagoth.com @1.1.1.1
dig +short TXT _acme-challenge.homelab.matagoth.com @1.1.1.1
```

### Credential rejection

If certbot cannot create the challenge record, the Cloudflare token is wrong, expired, or insufficiently scoped. Generate a fresh token in the Cloudflare dashboard (**My Profile -> API Tokens -> Create Token**, "Edit zone DNS" template) with the right scope:

- **Zone -> Zone -> Read**
- **Zone -> DNS -> Edit**

Limit the token to the public zone (`matagoth.com`).

Set `CLOUDFLARE_API_TOKEN` in `/zpool/secrets/cloudflare.sh` on PVE and keep the file `0644`, or the runner cannot read it. The credentials file inside the container is at `/opt/certbot/cloudflare.ini` and looks like this:

```ini
dns_cloudflare_api_token = your-api-token-here
```

Set restrictive permissions when creating it by hand:

```bash
chmod 600 /opt/certbot/cloudflare.ini
```

Converge 110 to push the credential file into the container (`gh workflow run _lxc.yml --ref main -f vmid="110 - nginx" -f tf_action=apply`), then re-run renewal. Insufficient scope is a recurring trap: a token with only `Zone -> Zone -> Read` cannot create the challenge record and produces a credential error indistinguishable from a wrong token.

### Rate limit

Let's Encrypt enforces both per-domain and per-account rate limits. If a recent batch of failed renewals exhausted the allowance, no further renewal will succeed for some time. The remedy is to wait; in the interim, the existing certificate is still valid. When a fix needs repeated attempts, use a dry run, which talks to the staging server and saves nothing:

```bash
/opt/certbot/bin/certbot renew --dry-run
```

### Disabled or removed timer

If automation has been turned off (sometimes inadvertently, sometimes by a previous troubleshooting session), re-running `ansible_lxc 110` re-installs the renewal timer. Manual edits inside the container drift away the next time configuration runs anyway, so this is usually the right fix.

## Triggering a renewal manually

When automation is healthy but a renewal needs to happen *now* (for example, immediately after rotating the Cloudflare token, to confirm everything works), invoke certbot directly on LXC 110:

```bash
# Proves the token and the DNS challenge; changes nothing
/opt/certbot/bin/certbot renew --dry-run

# Replaces the certificate even if it is not due. Counts against the rate limit.
/opt/certbot/bin/certbot renew --force-renewal
```

Plain `certbot renew` skips a certificate that is not close to expiry and still exits successfully, so it proves nothing about a new token.

A successful renewal, manual or from the timer, also reloads nginx so the new certificate is picked up without a process restart. The reload is done by a deploy hook the `certbot` role installs at `/etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh`. A plain `--dry-run` skips deploy hooks; to test the hook as well, without replacing the certificate:

```bash
/opt/certbot/bin/certbot renew --dry-run --run-deploy-hooks
journalctl -u nginx -n 5 --no-pager   # expect "Reloaded nginx.service"
```

If for any reason the hook did not fire, reload nginx by hand:

```bash
systemctl reload nginx
```

Use `--dry-run` for any manual run that is not certain to succeed. A manual production run that fails counts against the rate limit.

## First-time issuance

Needed when the certificate was destroyed or 110 was rebuilt. The role installs certbot but never issues a certificate, so the first converge of a new 110 is expected to fail when nginx restarts without one. Issue it with the command below, then dispatch the converge of 110 again.

```bash
/opt/certbot/bin/certbot certonly \
  --dns-cloudflare \
  --dns-cloudflare-credentials /opt/certbot/cloudflare.ini \
  --dns-cloudflare-propagation-seconds 60 \
  -d matagoth.com \
  -d '*.homelab.matagoth.com'
```

After issuance, the certificate files live at:

| File              | Path                                                    |
|-------------------|---------------------------------------------------------|
| Certificate chain | `/etc/letsencrypt/live/matagoth.com/fullchain.pem`      |
| Private key       | `/etc/letsencrypt/live/matagoth.com/privkey.pem`        |
| Certificate only  | `/etc/letsencrypt/live/matagoth.com/cert.pem`           |
| CA chain          | `/etc/letsencrypt/live/matagoth.com/chain.pem`          |

Each catalogue entry gets a server block that references them:

```nginx
server {
    listen 443 ssl;
    server_name <name>.homelab.matagoth.com;

    ssl_certificate     /etc/letsencrypt/live/matagoth.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/matagoth.com/privkey.pem;

    # ... rest of configuration
}
```

## After rotation

After a successful renewal:

- Confirm the new certificate's expiry has moved forward by inspecting the certificate from a client that talks to the proxy.
- Confirm nginx is serving the new certificate; certbot's deploy hook should have reloaded nginx automatically. From the laptop, the two dates must match:

  ```bash
  ./run/host-ssh 110 'openssl x509 -enddate -noout -in /etc/letsencrypt/live/matagoth.com/cert.pem'
  openssl s_client -connect 10.20.1.10:443 -servername forge.homelab.matagoth.com </dev/null 2>/dev/null | openssl x509 -enddate -noout
  ```

- Confirm at least one backend still resolves end-to-end through the proxy by hitting it from a browser.

If automation was the failure mode (timer disabled, hook missing), the next thing to do is to re-run `ansible_lxc 110` so the broken state is replaced by the IaC-defined state, and to leave a note in the troubleshooting runbook if a recurring failure is identified.
