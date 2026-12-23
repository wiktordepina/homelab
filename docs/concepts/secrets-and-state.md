# Secrets and state

Two kinds of sensitive data live outside the repository: **secrets** (credentials the homelab needs to talk to upstream services) and **Terraform state** (the record of what infrastructure exists). Both are stored on the Proxmox host's persistent storage and made available to the apply runner, and to a few services on the host itself. Neither is copied to another machine.

This document explains the contract and the reasons for it.

## Where they live

Secrets live in one directory on the Proxmox host, structured as a small set of shell scripts that export environment variables when sourced. Each script holds one logical credential or a tightly grouped set of related credentials. The runner's SSH key is kept in the same directory.

Terraform state lives in a second directory on the same host, with one state file per logical scope (per container or VM, plus a state file for the DNS plan). Splitting state by scope means an operation on one container cannot lock or corrupt the state of another.

Both directories are mounted into the runner, and from there into the toolbox container. Scripts source the secrets directory and operate against the state directory as if they were local. The paths differ between the host and the runner, which is easy to trip over; the [runner toolbox reference](../reference/runner-toolbox.md#what-the-runtime-expects) has both.

```mermaid
flowchart LR
    subgraph H["Proxmox host"]
        S["Secrets store"]
        T["Terraform state"]
        subgraph R["Apply runner"]
            X["Toolbox<br/>sources secrets<br/>into its environment"]
        end
    end
    S -- "mounted" --> X
    X <-- "mounted, read and written" --> T
    X -- "only the values<br/>its roles need" --> G["Guest config"]
```

## Why they do not leave the host

The codeowner made a deliberate decision: credentials and state never get copied to a developer machine. The reasoning is twofold.

**Audit and accountability.** Applies normally go through CI, on a known machine, with a recorded log. The exceptions are the runner bootstrap and a manual run on the runner. There is no parallel history of "I ran this from my laptop" to reconstruct.

**Blast radius.** A laptop is portable, easily compromised, and routinely connected to networks that the homelab does not control. Confining credentials to the host means no copy is left behind on a lost or discarded device. It does not contain a compromised one: a machine whose SSH key opens the Proxmox host can read everything there, so that key needs the same care as the secrets.

The cost is a slower local feedback loop: you merge and dispatch an apply, rather than applying directly. The codeowner accepts this cost. It is the system's most important security boundary and the one most worth defending against optimisation.

## The contract for new secrets

A new secret joins the others on the host, one script per logical credential. The role or plan that needs it reads it from the environment, and the role asserts that it is present, so a missing value stops the converge. What the secret is for, where it comes from and how it is rotated is written down with the role. The steps are in the [add-service runbook](../runbooks/add-service.md#adding-a-secret).

Each operation sources every `*.sh` file in the store when it starts, so a newly added secret is immediately available to subsequent runs. Applying a role copies the secrets it needs into the guest, so a rotated secret takes effect only once that guest is converged.

There is no central registry, no vault server, and no envelope encryption, just shell scripts on a hardened host. The codeowner considers this appropriate at this scale and would reconsider at a larger one.

## What happens when a secret is missing

A missing secret reaches Ansible as an empty string, because an environment lookup does not fail. A secret the runner is not allowed to read looks exactly the same: the runner is unprivileged, so only world-readable files are visible to it.

Newer roles assert that their secrets are present and stop with a message naming the variable, and the DNS operation does the same. Older roles do not, and there the result is a confusing downstream error: an authentication failure, or a config file with a blank password. The [troubleshooting runbook](../runbooks/troubleshooting.md#an-apply-fails-with-an-authentication-error) starts from that symptom.

## State and recovery

Terraform state is the source of truth for "what infrastructure exists according to the planner". If it is lost, Terraform's view of the world disappears, and the next apply will try to recreate everything (or, more dangerously, will create duplicates next to existing resources).

State is therefore treated as precious. It lives on persistent storage, on a pool with redundancy, on the same host that runs the runner.

Both the state and the secrets are snapshotted on the host, each on the schedule that suits how it changes. Secrets change rarely and every change matters, so they are snapshotted whenever they change, keeping the last few versions however old. State changes on every apply, so it is snapshotted once a day, keeping the last few days. That recovers from a bad apply, a corrupted state file or a mistaken deletion; the [zfs_snapshots role](../../ansible/roles/zfs_snapshots/README.md) covers restoring a single file. It does not recover from losing the pool: there is no off-host backup today. The codeowner accepts that gap and considers it a reasonable thing to fix when the cost of doing so falls below the cost of a state-loss incident.

If state and reality drift — for example, after a manual change made on the Proxmox host outside of IaC — Terraform will detect the drift on the next plan. Reconciling it is a normal operation; details are in the troubleshooting runbook.
