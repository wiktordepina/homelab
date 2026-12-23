# Networking

The homelab assumes a flat routed network is provided to it. It does not configure routing, gateways, or upstream resolution. This document describes the conventions the homelab itself imposes on top of that fabric.

## Assumed fabric

A `10.20.0.0/16` network is available, with a gateway and an upstream resolver, supplied by an external router that is out of scope for this repository. The Proxmox host has management connectivity on a separate management network. Both are taken as given.

Containers attach to the homelab subnet via a Proxmox bridge. The bridge configuration is part of the host's hypervisor setup and not managed here.

The router also carries separate networks for personal devices, IoT and management. Guests live on the homelab subnet; the few that need to see the others get extra interfaces. The layout is recorded in [reference/switch-and-ap](../reference/switch-and-ap.md).

## VMID is identity

The most important convention is that the guest's ID is the service's identity. Containers and VMs share one VMID space, and the rule is the same for both. The same number determines:

- The guest's IP address, by a fixed mapping into the homelab subnet (`10.20.1.<vmid>`).
- The hostname under the internal DNS zone (`<hostname>.home.matagoth.com`).
- The file in which the guest is declared (in `config/lxc/` or `config/vm/`, named after the VMID).
- The argument to every command that targets the guest.

The codeowner treats this rule as rigid because every other convenience in the system depends on it. Knowing the VMID lets you predict everything else about the guest without consulting any table. Breaking the mapping does not just inconvenience whoever is operating the homelab; it silently misroutes DNS, monitoring, and the SSH targets that the runner uses to reach guests.

A small number of infrastructure containers (the DNS filter, the reverse proxy) sit at addresses that are deliberately memorable rather than VMID-derived. These are the only exceptions; they are baked into the fabric and not expected to grow in number.

## Address ranges

The VMID space is partitioned by purpose, not by allocation. The ranges are conventions, not enforced limits.

| Range | Purpose | Address | Holds credentials |
|---|---|---|---|
| `100-199` | **Infrastructure** that other services depend on, such as DNS filtering and the reverse proxy | Memorable, set by hand | Its own only |
| `200-499` | **Applications**, the services that exist for their own sake | Offset from the VMID | Its own only |
| `500-599` | **CI runners**, which run other repositories' workflows | Own subnet, by position in the range | None of the homelab's |
| `600-699` | **Apply runners**, which run the applies themselves | Own subnet, by position in the range | All secrets and state |

The two kinds of runner are split because they hold different trust. A number that says which kind it is says what the container can reach, without anyone having to check.

The mapping is an offset from `10.20.1.0`, so an application numbered above 255 rolls over into the next subnet instead of running out of octet: 255 is followed by `10.20.2.0`. Runners do not roll over. Each runner range occupies a subnet of its own, indexed by position within the range rather than by the whole VMID. The address is still derivable from the number; the arithmetic is just different, and [reference/lxc-schema](../reference/lxc-schema.md) records it.

Allocating a VMID is a small act of design: pick a free number in the appropriate range and that number becomes the service's identity for as long as the service exists.

## Internal name resolution

Guests send every lookup to the upstream router's resolver. The router answers external names itself and passes queries for the internal zones to a nameserver inside the homelab, which is authoritative for those zones and answers nothing else. The internal zones exist so that services can find each other by name.

The two halves fail differently. If the internal nameserver is down, homelab names stop resolving and external names carry on. If the router's resolver is down, nothing resolves. The codeowner accepts both risks and keeps each piece simple.

The Proxmox host uses the router's resolver as well, so it sees the same names as the guests. It does not depend on any guest for this: with the internal nameserver down, the host loses homelab names and nothing else.

```mermaid
flowchart LR
    G["Guests"] -- "every lookup" --> R["Router's resolver"]
    H["Proxmox host"] -- "every lookup" --> R
    R -- "internal zones" --> N["Internal nameserver"]
    R -- "everything else" --> I["The internet"]
```

## Traffic flow at a glance

Traffic to a service can arrive through three paths, described in detail in [domains-and-tls](domains-and-tls.md):

- **Direct internal access** by name or address, used by other containers and by anyone on the LAN who does not need TLS.
- **LAN-side reverse proxy**, terminating TLS for browsers on the LAN that prefer named, encrypted endpoints.
- **Public Cloudflare Tunnel**, for the small set of services that are intentionally exposed to the internet.

Outbound traffic from most guests goes through the upstream router and is not filtered by this repository. Guests that run code nobody reviewed, or that read untrusted content, are the exception: the CI runners and the agent hosts can reach the outside only through a local proxy that decides by name, with a firewall that drops anything trying to go round it.
