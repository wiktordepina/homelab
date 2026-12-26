# ntfy

ntfy push notification server role.

## Description

This role installs and configures ntfy, a simple HTTP-based pub-sub notification service.

## Tasks

- Installs ntfy server
- Configures server settings
- Sets up systemd service

## Requirements

- Debian-based OS

## Variables

Refer to `vars/main.yaml` for configuration options.

### Users

The configuration comes from environment variables in `/pve/secrets/ntfy.sh`. Every topic is closed to anyone else.

| User | Access | Variables |
|------|--------|-----------|
| `matagoth` | admin | `NTFY_PASSWORD_HASH` |
| `bridge` | read and write `mc-capture`, `mc-notify` | `NTFY_BRIDGE_PASSWORD_HASH`, `NTFY_BRIDGE_TOKEN` |
| `malek` | write `homelab-alerts` | `NTFY_MALEK_PASSWORD_HASH`, `NTFY_MALEK_TOKEN` |

`bridge` and `malek` exist only when their hash is set.

## Dependencies

- `base`

## Example Usage

```yaml
ansible:
  roles:
    - base
    - ntfy
```

## Templates

- Configuration templates in `templates/`

## Files

- Service configuration files

## Handlers

- Service restart handlers

## Usage

Once deployed, ntfy can receive notifications via HTTP:

```bash
curl -d "Deployment complete" http://ntfy.home.matagoth.com/alerts
```

## Notes

ntfy is used for CI/CD notifications and system alerts. The `runner-toolbox` includes helper functions for sending notifications.
