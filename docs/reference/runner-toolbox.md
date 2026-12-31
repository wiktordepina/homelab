# Runner toolbox

The runner toolbox is the container image that holds every tool the homelab needs to apply changes. It is built on the runner from the `runner-toolbox/` sources in this repository and never published to a registry. This document describes what the toolbox provides and how it is invoked. For the reasoning behind the model, see [concepts/runner-model](../concepts/runner-model.md).

## What the image contains

The toolbox bundles, conceptually:

- **Terraform**. Providers are fetched from the public registry at `terraform init` time; the Proxmox provider is the upstream Telmate release, pinned to an exact version in each Terraform root, and the committed `.terraform.lock.hcl` files pin the provider checksums so every run resolves the same build.
- **Ansible** with the collections the homelab's roles depend on.
- **Linting tools** for YAML, Ansible, and Terraform, plus a playbook syntax checker.
- **General utilities** (shell, JSON and YAML processors, networking and SSH clients, version control) that the wrapper scripts rely on.
- **The wrapper scripts themselves** under `runner-toolbox/scripts/` (see below), copied in at image build time.

Versions are pinned at build time and not part of this document; they live next to the image's build inputs (`runner-toolbox/Dockerfile`, `runner-toolbox/pyproject.toml`, `runner-toolbox/uv.lock`) and are updated there.

## What the runtime expects

When the toolbox is invoked on the runner, it expects three things to be mounted into it:

- **`/pve/secrets/`**, sourced for environment variables before any tool runs.
- **`/pve/terraform/`**, used as the persistent home for state files.
- **An SSH key directory** (the runner's `~/.ssh`), used by Ansible to reach configured containers.

Those are the runner's paths. The same directories have other names on the Proxmox host, and that is where they are edited:

| | On the Proxmox host | Inside the runner |
|---|---|---|
| Secrets | `/zpool/secrets/` | `/pve/secrets/` |
| Terraform state | `/zpool/terraform/` | `/pve/terraform/` |

The repository's working tree is also mounted in at `/build`, since wrapper scripts read configuration from it and Terraform reads its own definitions from it.

If any of these mounts is missing or empty, operations fail in characteristic ways: missing secrets produce authentication errors, missing state files cause Terraform to plan as if everything were new, missing SSH keys cause Ansible to be unable to connect.

A secret file that is *present* but unreadable fails the same way as one that is absent, and this is easier to cause than it looks. The runner is an unprivileged container, so every file on the secrets mount appears inside it as owned by `nobody:nogroup` regardless of who owns it on the host: the world-read bit is the only thing that makes any of them readable. A secret written `0600` on the host, which is the instinctive mode for a secret, is silently invisible to the runner. Match the mode of the files already there.

## How to invoke it

`./run/execute_runner` is the documented entry point. It takes the name of a control-plane operation (one of the wrapper scripts under `runner-toolbox/scripts/`) and any arguments the operation needs, sets up the mounts and environment, and runs the toolbox image. Do not invoke `docker` directly; `./run/execute_runner` is the API.

Invoking `./run/execute_runner` from a developer machine is unsupported by design: the secrets and state mounts only exist on the runner. A laptop has the wrapper, but using it produces immediate errors because the inputs it depends on are not present. The codeowner intends this; see [concepts/runner-model](../concepts/runner-model.md).

## The control-plane operations

`./run/execute_runner` exposes a small set of operations, each corresponding to a single concern. They are independent; you run them in the appropriate order for the task at hand.

| Operation | Arguments | Reads | Changes |
|---|---|---|---|
| `terraform_lxc` | `<vmid> <action>` | `config/lxc/<vmid>.yaml` | The container on Proxmox |
| `ansible_lxc` | `<vmid>` | `config/lxc/<vmid>.yaml` | The container, its Proxmox note, and its Proxmox config if `pve_extra` is set |
| `terraform_vm` | `<vmid> <action>` | `config/vm/<vmid>.yaml` | The VM on Proxmox |
| `ansible_vm` | `<vmid>` | `config/vm/<vmid>.yaml` | The VM, and its Proxmox note |
| `ansible_external_host` | `<hostname>` | `config/external-hosts/<hostname>.yml` | The external host |
| `terraform_dns` | `<action>` | `terraform/dns/`, `config/services.yaml` | Internal DNS records |
| `ansible_pve` | none | `config/pve/playbook.yaml` | The Proxmox host |
| `patch_report` | `<run-url>` | `config/`, every probed host | Nothing; posts to ntfy |

`<action>` is `plan`, `apply`, `plan_destroy` or `destroy`. The two plan actions change nothing.

**Per-LXC provisioning** (`terraform_lxc <vmid> <plan|apply|plan_destroy|destroy>`). Plan or apply the Terraform configuration under `terraform/lxc/` that creates and shapes one container, identified by VMID. The plan action is read-only and is the right way to preview changes; apply mutates Proxmox. `plan_destroy` previews a destroy without performing it.

**Per-LXC configuration** (`ansible_lxc <vmid>`). Run the Ansible roles declared in `config/lxc/<vmid>.yaml`, in order. This assumes the container already exists and is reachable. If the file declares `pve_extra`, those lines are applied on the Proxmox host first, and the container is rebooted when one was added. The container's [note](lxc-schema.md#description) is written on the Proxmox host last.

Both operations refuse apply runners (`600-699`). Those are created and converged with `bootstrap/apply-runner`; see [create-runner](../runbooks/create-runner.md).

**Per-VM provisioning** (`terraform_vm <vmid> <plan|apply|plan_destroy|destroy>`). Same shape as `terraform_lxc`, against `terraform/vm/` and `config/vm/<vmid>.yaml`. Used for the small subset of services that need a VM rather than an LXC; see [reference/vm-schema](vm-schema.md) for when that applies.

**Per-VM configuration** (`ansible_vm <vmid>`). Same shape as `ansible_lxc`, but reads roles from `config/vm/<vmid>.yaml` and connects to the VM over SSH on the same `10.20.1.<vmid>` address as for LXCs. It also connects to the Proxmox host, to write the VM's note.

**Per-external-host configuration** (`ansible_external_host <hostname>`). Run the Ansible roles declared in `config/external-hosts/<hostname>.yml`, in order. There is no provisioning equivalent because the repository does not provision external hosts; the SSH user used for the connection comes from the host's `identity.ssh_user` field. See [concepts/external-hosts](../concepts/external-hosts.md).

**DNS management** (`terraform_dns <plan|apply|plan_destroy|destroy>`). Plan or apply the Terraform configuration under `terraform/dns/` that owns the internal DNS zones. This is separate from per-LXC provisioning so that a DNS change can be applied without touching any container. `destroy` removes every record it manages.

**Hypervisor configuration** (`ansible_pve`). Run Ansible against the Proxmox host itself. Used for host-level concerns that are not specific to any container.

**Patch-drift report** (`patch_report <run-url>`). Probe every guest that starts on boot (except apply runners), the hypervisor and the external hosts over SSH, read-only, and report what is behind: pending security and other package updates, reboot or restart debt (a newer kernel installed, or processes still using a deleted shared library), running containers on a moving tag whose registry digest has moved or pinned by a digest whose tag has since been rebuilt, and pinned components behind their latest upstream release. The pins it checks, and where each one's upstream lives, are listed in `config/patching/upstreams.yaml`; a new pin is only watched once it has an entry there. A scheduled workflow runs it weekly and publishes only the totals in its job summary, because the repository is public and a per-host list of missing fixes would be a map for an attacker; the per-host digest goes to ntfy. `./run/patch-report` prints the full report on a workstation, over the workstation's own SSH access. Neither changes anything, so acting on the report remains a deliberate converge.

**Repository linting** (`./run/lint`). Run the suite of static checks against the working tree. It also checks the service catalogue, renders the stack templates and confirms the workflow dropdowns match the config files and that every guest has a `description`, and runs the toolbox's own unit tests from `runner-toolbox/tests/`. Like `./run/patch-report`, it is safe to run on a developer machine, since it neither reads secrets nor writes state.

A few smaller operations exist for plumbing (`ntfy_workflow_status` for workflow notifications, `render_lxc_playbook`, `render_vm_playbook`, and `render_external_host_playbook` for generating per-host playbooks on demand) and are not normally invoked by hand.

## Lifecycle of the image

The image is keyed to the commit being applied. `run/execute_runner` tags it with the git tree hash of `runner-toolbox/` at `HEAD` (`runner-toolbox:<tree-hash>`) and builds it on the runner the first time that tag is missing. Every apply therefore runs the toolbox from its own commit, on whichever runner the job lands on. Changing the toolbox sources means a new hash and one build per runner, on that runner's next job. Anything else in the commit leaves the hash, and the image, alone.

After a build, the runner removes its other `runner-toolbox` tags and any dangling layers, so each runner holds one image. The build cache is kept, so a rebuild only redoes the layers that changed.

If `runner-toolbox/` has uncommitted changes, which only happens in a manual run on a runner, the image is built as `runner-toolbox:dirty` on every run instead, so a hash never names a tree it was not built from.

`./run/lint` on a developer machine uses its own `runner-toolbox:latest` tag, rebuilt from the working tree on every run. It is cached, so this costs seconds unless the toolbox changed.

## Adding tools

Adding a tool to the toolbox is a change to `runner-toolbox/Dockerfile` or, for a Python package, `runner-toolbox/pyproject.toml`. The exact Python versions are in `runner-toolbox/uv.lock`, so run `uv lock` in `runner-toolbox/` after editing `pyproject.toml`. After the change, the next image build picks the tool up. Wrapper scripts under `runner-toolbox/scripts/` that want to use the new tool should also be updated; otherwise the tool is present but unused.

Tools that are useful only on a developer machine (IDE plugins, formatters that are not part of the lint suite) do not belong in the toolbox. The codeowner keeps the toolbox focused on the apply path because that is what makes its contents easy to reason about.
