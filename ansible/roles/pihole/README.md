# pihole

Pi-hole DNS sinkhole role.

## Description

This role installs and configures Pi-hole for network-wide ad blocking and DNS filtering.

## Tasks

- Installs Pi-hole and dependencies
- Configures upstream DNS
- Sets up web admin interface

## Requirements

- Debian-based OS

## Variables

None

## Dependencies

- `base`

## Example Usage

```yaml
ansible:
  roles:
    - base
    - pihole
```

## Ports

- `53` - DNS (TCP/UDP)
- `80` - Web admin interface

## Notes

Pi-hole acts as the primary DNS resolver for the network, blocking ads and tracking domains while passing the rest to an Unbound on the same host. Unbound forwards them to Quad9 over TLS. There is no fallback: if both Quad9 addresses are out of reach, only cached names resolve.

Quad9 sees every name looked up, and answers NXDOMAIN for domains it considers malicious.
