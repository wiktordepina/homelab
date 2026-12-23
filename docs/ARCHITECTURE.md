# Architecture

This document is the entry point for understanding the homelab. It describes the high-level model in prose and indexes the rest of the documentation by category.

If you are looking for *what to do*, jump to the [runbooks](#runbooks). If you are looking for *why things are the way they are*, start with [concepts](#concepts). If you are looking for *the shape of a configuration artefact*, see [reference](#reference).

## A note on voice

The homelab is owned and operated by the codeowner (@wiktordepina). Decisions and preferences attributed to the codeowner in these docs are exactly that — deliberate choices grounded in one person's needs, not universal recommendations. When the docs address you directly ("you provision a container", "you check the pool status"), they mean whoever is currently performing that procedure, which in practice is almost always the codeowner.

## What this is

A single Proxmox VE host running a collection of LXC containers and a few VMs, broadly one per service, plus an external host for hardware the server lacks. All of it is declared and reconciled by Terraform and Ansible. The repository is the source of truth for everything that lives on the Proxmox host; what the host itself needs by hand is listed under [assumed inputs](#assumed-inputs).

The system is small enough to fit in one head, and the documentation is deliberately kept at that scale. Where a decision is non-obvious, the rationale lives next to the description.

## The model in one paragraph

Each service is described by a single YAML file in `config/lxc/` (or `config/vm/`), keyed by its VMID. That file feeds two control planes: Terraform creates and shapes the guest on Proxmox, and Ansible configures it once it exists. Cross-cutting concerns — internal DNS, the LAN-side reverse proxy, public exposure, monitoring — are declared separately and updated in lockstep when a service is added or removed. Everything is executed inside a purpose-built container image (the *runner toolbox*, built from `runner-toolbox/`) on a self-hosted GitHub Actions runner; that runner is the only place secrets and state exist.

```mermaid
flowchart LR
    Y["One YAML per guest"]
    C["Cross-cutting files<br/>DNS, service catalogue,<br/>monitoring"]
    subgraph R["Apply runner: toolbox, secrets, state"]
        T["Terraform"]
        A["Ansible"]
    end
    Y --> T
    Y --> A
    C --> T
    C --> A
    T -- "creates and shapes" --> G["Guest"]
    A -- "configures" --> G
    T -- "records" --> D["Internal DNS"]
    A -- "backends, scrapes" --> P["Proxy, dashboard,<br/>monitoring"]
```

## Boundaries

Some boundaries are load-bearing. They explain why parts of the system look the way they do.

**Host vs. container.** The Proxmox host is treated as a hypervisor, not as a service host. Services run in LXC containers or VMs, never directly on the host. The host has its own narrow Ansible target for hypervisor-level concerns; everything else stays in the guests.

**Runner vs. laptop.** The full execution path — Terraform applies, Ansible runs, secret access, state mutation — only exists on the runner. A developer laptop can lint and reason about the code, but it cannot apply changes, with one exception: the bootstrap that creates and converges the apply runner itself. This is a deliberate choice by the codeowner and is discussed in [concepts/runner-model](concepts/runner-model.md) and [concepts/secrets-and-state](concepts/secrets-and-state.md).

**IaC vs. manually configured.** Almost everything is declared in this repository. The notable exception is the public-exposure layer (Cloudflare Tunnel routes), which is currently configured by hand in the Cloudflare dashboard. The codeowner acknowledges this as technical debt rather than a permanent design choice; see [concepts/domains-and-tls](concepts/domains-and-tls.md).

## Assumed inputs

This repository describes a steady state. It does not bootstrap from a bare environment. The following are taken as already provided when the IaC runs:

- A routed `10.20.0.0/16` network with a gateway and upstream resolver, supplied by a separate OpenSense device that this repository does not manage.
- A Proxmox VE host with ZFS-backed storage, reachable on the management network, with persistent directories prepared for secrets (including the shared apply-runner SSH key) and Terraform state.
- A developer machine that can reach the Proxmox host over SSH. The apply runner is not assumed: the bootstrap creates it from the repository, and a GitHub registration token is the one input it asks for (see [runbooks/create-runner](runbooks/create-runner.md)).
- A Cloudflare account and tunnel credential, with any public routes configured manually.
- A cloud-init template for VMs to clone, built once on the host (see [runbooks/build-vm-template](runbooks/build-vm-template.md)).
- For an external host: its operating system, address and the runner's SSH key (see [runbooks/add-external-host](runbooks/add-external-host.md)).

Establishing those inputs is mostly out of scope for this documentation set; where a runbook exists, it is linked above.

## The control planes

Each entry point is invoked through the `run/execute_runner` wrapper script with a sub-command:

| Target | Create or shape | Configure |
|---|---|---|
| LXC container | `terraform_lxc` | `ansible_lxc` |
| Virtual machine | `terraform_vm` | `ansible_vm` |
| External host | by hand | `ansible_external_host` |
| Proxmox host | by hand | `ansible_pve` |
| Internal DNS zones | `terraform_dns` | n/a |

A separate read-only `patch_report` runs weekly. Arguments are in the [runner toolbox reference](reference/runner-toolbox.md).

Merging to `main` applies only two of these: the DNS zones, when their Terraform or the service catalogue changes, and the Proxmox host playbook. Everything else waits for a workflow you dispatch, and the default action is `plan`, which changes nothing.

Each control plane is single-purpose. The HomeLab IAC workflow dispatches all of them except the Proxmox host, but does not order one group after another; ordering and lockstep are your responsibility, guided by the [add-service runbook](runbooks/add-service.md).

## Fundamental principles

These are the non-shifting decisions that shape everything else. They are repeated in the relevant concept docs with rationale, and listed here as a quick orientation.

1. **VMID is identity.** A service's container ID determines its IP, its DNS name, and its place in the codeowner's mental model. Breaking the mapping breaks the system's legibility.
2. **The runner is the only execution surface.** Secrets and state live on the runner, not on laptops. All applies happen there.
3. **Lockstep additions.** Adding a service touches several files across Terraform, Ansible, DNS, the reverse proxy, monitoring, and CI. Skipping any of them leaves the service half-deployed.
4. **One YAML per container.** A container's full description — resources, mounts, roles, role variables — lives in one file, named after the VMID.
5. **IaC for everything except public exposure.** The Cloudflare Tunnel route table is the one carve-out, and it is acknowledged rather than hidden.

## Documentation index

### Concepts

Durable explanations of *what* and *why*. Read these to build a model of the system.

- [Architecture in depth](concepts/architecture.md) — single-host philosophy, the IaC loop, control planes.
- [Networking](concepts/networking.md) — VMID-as-identity, address ranges, traffic flow, the role of the upstream router.
- [Domains and TLS](concepts/domains-and-tls.md) — the three zones (internal discovery, LAN-side proxy, public), where SSL terminates, what is and is not in IaC.
- [Secrets and state](concepts/secrets-and-state.md) — where they live, why they do not leave the host, what happens when they are missing.
- [Runner model](concepts/runner-model.md) — the toolbox image lifecycle, the lint-versus-apply split, why the runner is the only execution surface.
- [Service lifecycle](concepts/service-lifecycle.md) — the lockstep model, role ordering conventions, addition and removal.
- [Reverse proxy](concepts/reverse-proxy.md) — proxy responsibilities, recurring footguns (WebSockets and similar live-update protocols).
- [External hosts](concepts/external-hosts.md) — why some workloads run on bare metal outside the Proxmox host, and the boundary the repository draws around them.

### Reference

Schemas and contracts. Read these to understand the shape of a configuration artefact.

- [LXC schema](reference/lxc-schema.md) — the YAML contract for declaring a container.
- [VM schema](reference/vm-schema.md) — the YAML contract for declaring a full Proxmox VM, and the rule for choosing one over an LXC.
- [External-host schema](reference/external-host-schema.md) — the YAML contract for declaring an external host.
- [Service catalogue](reference/service-catalogue.md) — the YAML contract for a proxied service, shared by DNS, the reverse proxy, and the index dashboard.
- [Runner toolbox](reference/runner-toolbox.md) — what the toolbox provides and how it is invoked, by purpose.
- [Docker stacks](reference/docker-stacks.md) — conventions for stacks running on the shared docker host.
- [Switch and access point](reference/switch-and-ap.md) — the working state of the managed switch and AP, including the VLAN-to-port and SSID-to-VLAN maps.

### Runbooks

Procedures. Read these to perform a specific operation.

- [Add a service](runbooks/add-service.md) — the lockstep walkthrough.
- [Add an external host](runbooks/add-external-host.md) — the lockstep walkthrough for a bare-metal host outside the Proxmox host.
- [Build the default VM template](runbooks/build-vm-template.md) — one-time PVE-host procedure to create the cloud-init template VMs clone from.
- [Create a runner](runbooks/create-runner.md) — provisioning an apply runner or a Forgejo Actions CI runner, and why the two are not the same machine.
- [Rotate the wildcard SSL certificate](runbooks/rotate-wildcard-cert.md) — renewal of the LAN-side wildcard cert.
- [Replace a disk in the ZFS pool](runbooks/replace-zfs-disk.md) — physical disk replacement and resilver.
- [Patch sweep](runbooks/patch-sweep.md) — acting on the weekly patch-drift report: converges, pin bumps, restart debt and PVE kernel reboots, host by host.
- [Prune old PVE kernels](runbooks/prune-pve-kernels.md) — removing old kernels, their headers and NVIDIA modules from the PVE host, with the guards that keep `proxmox-ve` installed.
- [Upgrade Jellyfin across a major version](runbooks/upgrade-jellyfin.md) — backup, plugin removal and an uninterrupted first start around the converge; rebuilding 204 onto a new Debian release with its state restored.
- [Post-deploy service setup](runbooks/post-deploy-setup.md): manual steps that cannot be expressed in IaC, one page per service.
- [Troubleshooting](runbooks/troubleshooting.md) — common failure modes and where to look first.
