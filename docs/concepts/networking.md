# Networking

The homelab assumes a flat routed network is provided to it. It does not configure routing, gateways, or upstream resolution. This document describes the conventions the homelab itself imposes on top of that fabric.

## Assumed fabric

A `10.20.0.0/16` network is available, with a gateway and an upstream resolver, supplied by an external router that is out of scope for this repository. The Proxmox host has management connectivity on a separate management network. Both are taken as given.

Containers attach to the homelab subnet via a Proxmox bridge. The bridge configuration is part of the host's hypervisor setup and not managed here.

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

- **`100–199`** is reserved for **infrastructure** containers — services that other services depend on, such as DNS filtering and the reverse proxy.
- **`200–499`** is reserved for **applications** — the services that exist for their own sake.
- **`500–599`** is reserved for **CI runners** — the executors that run other repositories' workflows and hold no credentials.
- **`600–699`** is reserved for **apply runners** — the executors that run the applies themselves, with the secrets and state mounted in.

The two kinds of runner are split because they hold different trust. A number that says which kind it is says what the container can reach, without anyone having to check.

A VMID over 255 does not fit in an octet, so the mapping above only reaches that far. Applications stay at 255 or below; nothing defines an address for the rest of their range. Runners are always above it, so each runner range occupies a subnet of its own, indexed by position within the range rather than by the whole VMID. The address is still derivable from the number; the arithmetic is just different, and [reference/lxc-schema](../reference/lxc-schema.md) records it.

Allocating a VMID is a small act of design: pick a free number in the appropriate range and that number becomes the service's identity for as long as the service exists.

## Internal name resolution

Containers resolve internal names through a homelab-resident nameserver, not through the upstream router's resolver. The internal zone exists so that services can find each other by name without depending on anything outside the homelab. Anyone on the LAN, configured to use the same nameserver, sees the same names.

Containers also resolve external names through the same internal resolver, which forwards upstream. There is no split-horizon or per-container resolver configuration; everything goes through the one nameserver. If it is down, the homelab cannot resolve names — that is a risk the codeowner accepts, mitigated by keeping the resolver simple.

The Proxmox host does not use the internal resolver. It resolves names through its own upstream configuration. This is occasionally surprising when troubleshooting from the host, and is a deliberate choice by the codeowner: the host's reachability should not depend on a service running on top of itself.

## Traffic flow at a glance

Traffic to a service can arrive through three paths, described in detail in [domains-and-tls](domains-and-tls.md):

- **Direct internal access** by name or address, used by other containers and by anyone on the LAN who does not need TLS.
- **LAN-side reverse proxy**, terminating TLS for browsers on the LAN that prefer named, encrypted endpoints.
- **Public Cloudflare Tunnel**, for the small set of services that are intentionally exposed to the internet.

Outbound traffic from containers goes through the upstream router and is not shaped or filtered by this repository.
