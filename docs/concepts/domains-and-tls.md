# Domains and TLS

The homelab uses three distinct zones, each with a different purpose, a different TLS story, and a different IaC story. Conflating them is the source of most "why does this not resolve" or "why is the certificate wrong" confusion.

## The three zones

**Internal discovery zone (`home.matagoth.com`).** Container hostnames live here. Names resolve directly to container IP addresses, with no proxy in between. This zone exists so that one container can find another by name, and so that anyone on the LAN can reach services without going through any kind of front door. There is no TLS on this path; it is plain HTTP (or whatever the service speaks natively). The zone is fully managed in this repository, through Terraform.

**LAN-side reverse-proxy zone (`homelab.matagoth.com`).** Names in this zone all resolve to one address: the reverse proxy. The proxy terminates TLS using a wildcard certificate and forwards to the appropriate backend. This zone exists for browsers on the LAN: it is the convenient, encrypted, named way to reach services on the LAN. It is not exposed to the internet, and it is not the canonical name a service uses to find another service. The zone is fully managed in this repository.

**Public zone (`matagoth.com`).** A small number of services are intentionally exposed to the internet. Public access goes through a Cloudflare Tunnel running in a dedicated container (`cloudflared`, the LXC in the `200`-range allocated to it); the tunnel terminates TLS at Cloudflare's edge using Cloudflare-managed certificates. The public zone routes are configured manually in the Cloudflare dashboard today. This is the one significant carve-out from "everything is IaC" — see below.

One service has a public path of its own: Home Assistant's vendor-run remote access, which ends inside Home Assistant and bypasses both Cloudflare and the reverse proxy. It is configured in Home Assistant, not here.

## The zones compared

| | Internal discovery | LAN-side proxy | Public |
|---|---|---|---|
| **Zone** | `home.matagoth.com` | `homelab.matagoth.com` | `matagoth.com` |
| **Used by** | Other guests, scripts | Browsers on the LAN | The internet |
| **Resolves to** | The guest itself | The reverse proxy | Cloudflare's edge |
| **TLS ends at** | Nowhere, traffic is plain | The reverse proxy | Cloudflare's edge |
| **Certificate** | None | Wildcard, renewed via DNS-01 | Managed by Cloudflare |
| **In this repository** | Yes | Yes | Tunnel yes, routes no |
| **Default for a new service** | Yes | If it has a browser UI | No |

The [README](../../README.md#three-ways-in) has the same three paths as a diagram.

The wildcard certificate for the LAN-side zone is renewed by an ACME client running in the reverse-proxy container, using DNS-01 against Cloudflare, which hosts the public zone. Renewal is automatic; rotation as a manual procedure is covered in [runbooks/rotate-wildcard-cert](../runbooks/rotate-wildcard-cert.md).

## What is and is not in IaC

Both internal zones, the proxy's configuration and the certificate renewal are in this repository and applied through the runner. The LAN-side proxy zone is generated from the [service catalogue](../reference/service-catalogue.md), which also produces the proxy's routes and the index dashboard, so a name cannot be declared for one and forgotten in another. Records in the internal discovery zone are declared one by one.

The public zone's *DNS records* are managed in Cloudflare. Cloudflare's *route table* — which hostname maps to which tunnel-internal target — is configured by hand in the Cloudflare dashboard. The set of public routes is small, so the codeowner has not found this painful, but it is acknowledged technical debt and a candidate for future IaC. If the set of public routes grows, that work becomes more pressing.

The tunnel *credential* (the long-lived token the tunnel uses to register itself with Cloudflare) is in the homelab's secrets store and handed to the tunnel container when the tunnel is first installed. The credential is in IaC; the routing decisions on top of it are not.

## Choosing a zone for a new service

A new service almost always needs an entry in the internal discovery zone. That is the one path that other containers will use to talk to it, and it costs nothing.

If the service has a UI that you will reach from a browser on the LAN, it usually also needs an entry in the LAN-side proxy zone. The exception is services where TLS is unwanted (some legacy admin UIs). A backend that already serves HTTPS with its own certificate can sit behind the proxy too; the proxy does not verify it.

Public exposure is opt-in and rare. The codeowner's default is *no*: a service should only appear in the public zone if there is a concrete reason for it to be reachable from the internet.

## Why three zones rather than one

The zones exist because they answer three different questions: *how do containers find each other*, *how does a browser on the LAN reach a service securely*, and *how does the internet reach the few services the codeowner chooses to expose*. Collapsing them — for example, putting all internal traffic through the LAN proxy — would couple unrelated paths and create a single point of failure where none needs to exist. The current split is verbose at setup time, but each path stays independent thereafter.
