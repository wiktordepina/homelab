# LXC schema

Each container is fully described by one YAML file at `config/lxc/<vmid>.yaml`, named after its VMID with no exceptions. The file is consumed by both control planes (Terraform reads the provisioning portion, Ansible reads the configuration portion) and is the single source of truth for "what is this container".

This document describes the schema. For the rationale behind the model, see [concepts/architecture](../concepts/architecture.md). For the procedural walkthrough of using it, see [runbooks/add-service](../runbooks/add-service.md).

## Top-level shape

A container file has a `description` and up to three top-level sections:

- A **provisioning** section, consumed by Terraform, declaring how the container is shaped on Proxmox.
- An optional **hypervisor extras** section, written to the Proxmox host by Ansible before it configures the container, used for per-container Proxmox configuration that is not exposed through the standard provisioning fields (mount point lines, cgroup device permissions, kernel-level entries).
- A **configuration** section, consumed by Ansible, declaring the roles to apply once the container is running.

The keys of the three sections are `terraform:`, `pve_extra:`, and `ansible:`. Both `terraform:` and `ansible:` must be present: the playbook renderer, and therefore lint, fails without the second.

```yaml
description: >-            # The container's note in the Proxmox UI
  What this container is for.
warning: >-                # Optional: a gotcha, shown at the top of the note
  What to know before touching it.
runbook: docs/runbooks/post-deploy/example.md   # Optional: linked from the note

terraform:                 # Terraform: shape on Proxmox
  vmid: 254
  hostname: example
  ip_address: 10.20.1.254/16
  memory: 1024
  start_on_boot: true

pve_extra:                 # Ansible, on the Proxmox host: raw config lines
  - mp0: /zpool/example,mp=/mnt/example,backup=0

ansible:                   # Ansible, in the container
  roles:
    - base                 # bare role name
    - role: example        # role with overrides
      vars:
        example_token: "{{ lookup('ansible.builtin.env', 'EXAMPLE_TOKEN') }}"
```

## Description

`description` says what the container is for, in a sentence or two. It becomes the container's note in the Proxmox UI, which renders Markdown. Two optional fields sit beside it: `warning`, one thing to know before touching the container, and `runbook`, the path of the runbook to link to.

The toolbox adds the rest of the note from what the repository already knows:

- a table of the services whose `upstream` in the [service catalogue](service-catalogue.md) is this container's address
- a table of the host directories mounted with an `mpN` line under `pve_extra`
- links to the compose files of the stacks that are `up` or, when there are none, to the READMEs of the container's own roles
- a link to the file

A few rules apply:

- The note is written on the Proxmox host at the end of `ansible_lxc`, and only when it differs. It never restarts the container, and if it cannot be written the job fails after the container has converged.
- Edits made in the UI are overwritten by the next converge. A catalogue change reaches the note at the next converge too.
- Terraform ignores the field, so an apply does not clear the note. A rebuilt container gets its note back when it converges.
- The repository is public. Leave out security weaknesses, where credentials live and personal details.
- In a folded block (`>-`), a new paragraph takes two blank lines. One blank line is only a line break.

Lint fails when a file has no `description`, or when a link in a note points at a file that does not exist. For apply runners the field is required but not written to Proxmox, because `bootstrap/apply-runner` does not write notes.

## Provisioning fields

The provisioning section names the container and declares its resources and network attachment. Only the identity fields are required (the VMID, hostname and address). Everything else has a default: the resource envelope, behaviour at host boot, the privileged-versus-unprivileged choice, and any additional mount points beyond the root filesystem.

| Key under `terraform:` | Default | Notes |
|---|---|---|
| `vmid` | required | Matches the filename |
| `hostname` | required | |
| `ip_address` | required | With the `/16` mask |
| `cpu_core_count` | `4` | |
| `memory`, `swap` | `2048`, `512` | MiB |
| `rootfs_size` | `20G` | |
| `storage` | `local-zpool` | Pool for the root filesystem |
| `nameserver`, `gateway` | `10.20.0.1` | |
| `network_bridge` | `vmbr1` | Bridge for `eth0` |
| `start_on_boot` | `false` | `false` also leaves the container out of the patch-drift report |
| `unprivileged` | `true` | |
| `enable_nesting`, `enable_keyctl` | `true` | |
| `ostemplate` | see `terraform/lxc/variables.tf` | Changing it on an existing container replaces it |
| `hwaddr` | derived from the VMID | See [MAC address](#mac-address) |
| `mount_points`, `extra_networks` | none | See below |

`ssh_public_keys` and `start_after_creation` are set by the toolbox and must not appear in the file.

An unknown key is not an error. Terraform prints a warning about an undeclared variable and uses the default, so check the plan output after adding a field.

Three conventions are worth knowing:

- The container's address is given with its CIDR mask. The mask reflects the homelab subnet, not a per-container choice; it should match what every other container uses.
- The unprivileged default is the right answer unless a specific feature requires otherwise. GPU passthrough is the usual reason to flip it.
- `ostemplate` selects the Debian release. Set it when creating a container. Changing it later plans a replacement, which destroys the root filesystem; read the plan before applying.

## MAC address

The optional `hwaddr` field fixes the MAC address of `eth0`. A container must keep its MAC when it is rebuilt: the upstream router caches the mapping from the container's address to its MAC, and until that entry expires, routed traffic to a rebuilt container with a new MAC goes nowhere, including the runner's own converge.

When `hwaddr` is set, the container uses it. When it is omitted, the MAC is derived from the VMID: the locally administered prefix `02:00:00` followed by the VMID, zero-padded to six decimal digits and split into pairs, so `204` becomes `02:00:00:00:02:04`. The derivation needs no input from anyone and keeps the VMID readable in the address. The locally administered prefix cannot collide with the MACs Proxmox generates itself.

Containers created before the field existed have random Proxmox-generated MACs, and pin them explicitly so that adopting the field changes nothing. A new container leaves the field out. A pinned value stays for the container's life: changing or removing it changes the MAC of a running container on the next apply, which is the stale-ARP failure the field exists to prevent.

Two format rules apply, and the provisioning step rejects a value that breaks either:

- Upper case only. Proxmox stores MACs in upper case, so a lower-case value would show as a change on every plan.
- Double-quoted in the YAML. The toolbox reads YAML 1.1, where an unquoted MAC made only of digits loads as a number.

Extra network interfaces take the same `hwaddr` field with the same rules, but have no derived default: an extra interface without one gets a random MAC at creation.

## Mount points

In practice every host mount in this repository is declared as an `mpN` line under `pve_extra`, because the structured form cannot set `backup=0`. Do not use both forms in one file: they share slot numbers.

Mount points expose host directories inside the container. Each mount point declares an index, a host-side source, a container-side target, and a size. Indexes are small integers used by Proxmox to slot the mounts. The provider requires a size, but it does not limit writes to a bind-mounted host directory; use a ZFS quota for that.

Mount points declared here are visible to Terraform and Proxmox in the standard way. Mount entries declared in the *hypervisor extras* section (see below) are an alternative path used when a non-standard form is required, for example to disable backup of a particular mount.

## Extra network interfaces

The standard provisioning gives a container one network interface (`eth0`) on the homelab DMZ subnet, with an address that follows the [VMID convention](#vmid-ranges) and the gateway pointing at the upstream router. That is sufficient for almost every container.

A small number of containers (those whose job is to observe traffic on subnets the LXC fleet does not normally see) need additional interfaces on bridges that carry other VLANs. The optional `extra_networks` list expresses this: each entry attaches a further interface (`eth1`, `eth2` and so on) to a named Proxmox bridge, with an optional 802.1Q VLAN tag, an optional address, and an optional gateway.

Conventions for extra interfaces:

- The primary interface (`eth0`) remains the container's identity on the DMZ. It carries the default route. Extra interfaces should not declare a gateway; doing so creates routing conflicts that produce surprising failure modes.
- The address on an extra interface is per-subnet, not VMID-derived. The convention in this homelab is `<subnet>.250.<vmid>` for any secondary presence on a non-DMZ subnet, mnemonic across CORE, IOT, and management. The convention has a ceiling at VMID 255.
- The bridge a tagged interface attaches to must be VLAN-aware on the hypervisor and carry the relevant tag in its `bridge-vids` list.

Reach for `extra_networks` only when the container's job genuinely requires multi-subnet visibility (network monitoring, captive-portal-style services). For everything else, the single-interface default is the right answer.

## Hypervisor extras

The hypervisor extras section is an escape hatch for things that have to be expressed as raw lines in the Proxmox container configuration. The recurring uses are:

- **Hardware exposure**: granting the container access to specific device classes (GPUs, the `tun` device for VPN containers, USB peripherals) either by passing the device nodes through with Proxmox's device entries, which derive the cgroup permission from the node itself, or by declaring cgroup device permissions and bind mounts of the relevant device files. Prefer device entries for devices with dynamically assigned major numbers, such as the NVIDIA GPU; hard-coded cgroup permissions for those go stale when the numbering changes.
- **Non-standard mount declarations**: mount entries that need flags the structured mount-points form does not expose, such as opting a mount out of backup.

This section is intentionally lower-level than the rest of the schema. Edits here should be informed by the relevant Proxmox documentation; the homelab does not validate them beyond passing them through.

> [!WARNING]
> `pve_extra` is add-only. `ansible_lxc` appends each entry to `/etc/pve/lxc/<vmid>.conf` if that exact line is missing. Changing an entry leaves the old line behind, and deleting one removes nothing: take the old line out of the file on the Proxmox host by hand. Adding a line reboots the container straight away.

## Configuration section

The configuration section, under the `ansible:` key, declares the roles to apply (resolved against `ansible/roles/<name>/`), in order. Each entry is either a bare role name (when the role's defaults are sufficient) or a role-with-variables form, where the role name is paired with a map of variable overrides specific to this container.

Variable values can pull from the runner's environment using `lookup('ansible.builtin.env', '<NAME>')` to surface secrets without committing them to the repository. This is how credentials reach the container; see [concepts/secrets-and-state](../concepts/secrets-and-state.md).

The order of roles is significant: they execute in the order listed, and the codeowner's convention is base setup, then container runtime if needed, then hardware drivers if needed, then service-specific roles. See [concepts/service-lifecycle](../concepts/service-lifecycle.md).

A small inline-tasks form exists for one-off configuration that does not justify a role. Use it sparingly; when it grows past a handful of tasks, lift it into a role under `ansible/roles/<name>/`.

## VMID ranges

The VMID space is partitioned by purpose: `100-199` for infrastructure containers, `200-499` for applications, `500-599` for CI runners, `600-699` for apply runners. The ranges are conventions, not enforced limits, and exist so that anyone looking at a number can immediately tell what kind of container it is. See [concepts/networking](../concepts/networking.md) for the addressing model that the VMID feeds into.

The address follows from the VMID, by a rule per range:

- Infrastructure containers have fixed, memorable addresses: `100` is `10.20.1.1` and `110` is `10.20.1.10`.
- Applications take `10.20.1.0 + <vmid>`. Up to `255` that is `10.20.1.<vmid>`; above it the address rolls over to `10.20.2.<vmid - 256>`, so `300` is `10.20.2.44`. Skip `255` and `256`: `10.20.1.255` and `10.20.2.0` are valid in a `/16`, but some software refuses addresses ending in `.255` or `.0`.
- CI runners take `10.20.5.<vmid - 499>`: `501` is `10.20.5.2`, `502` is `10.20.5.3`.
- Apply runners take `10.20.6.<vmid - 599>`: `600` is `10.20.6.1`.

Set `ip_address` accordingly; nothing derives it for you.

An apply runner's file is read by the bootstrap, not by the `terraform_lxc` and `ansible_lxc` operations, which refuse the `600-699` range. The bootstrap accepts only a subset of the provisioning fields and requires `ostemplate`; see [create-runner](../runbooks/create-runner.md) for the list and the reasons.

## What the schema does not describe

The schema describes a container at rest: what it is, what shape it has, what configuration it should converge to. It does not describe operational state (whether the container is currently running), runtime metrics, or the relationship between containers. Cross-cutting concerns (DNS records, reverse-proxy entries, monitoring scrape targets) live in their own files and are linked to a container only through the VMID-as-identity convention.

A container file is not a complete description of a *service*. A service exists when its container exists and the cross-cutting entries that make it discoverable exist. See [concepts/service-lifecycle](../concepts/service-lifecycle.md).
