# Service lifecycle

A *service* in the homelab is a workload with a purpose, usually in its own LXC container, sometimes in a VM or as a stack on a shared host, plus the supporting entries that make it discoverable, reachable, monitored, and deployable. A service exists when all of those exist; it does not exist when only some of them do.

This document describes the lifecycle abstractly. The concrete walkthrough for adding a service is in [runbooks/add-service](../runbooks/add-service.md).

## What "lockstep" means

Adding a service touches several artefacts in different layers of the repository. Skipping any of them produces a half-deployed service that may appear to work in isolation but breaks the codeowner's mental model and the system's invariants.

The recurring failure mode is: a container is provisioned and configured, you can reach it by IP, and so the work *feels* complete — but the service has no DNS name, no proxy entry, no monitoring, and is not in the CI matrix. The next time someone (in practice, the codeowner months later) touches the homelab, they find inconsistent state and have to reconstruct the missing pieces.

The mitigation is a checklist that names every layer. The checklist is the runbook; the principle is that adding a service is *not* one change, it is several coordinated changes, and they belong in one commit.

## The layers a service touches

A new service typically requires changes across the following layers. Each is described conceptually here; the runbook gives the procedural detail.

| Layer | Needed when | What happens if it is skipped |
|---|---|---|
| **Guest declaration** | Always, except for a stack on a shared host, which is an entry in its host's file | There is nothing to deploy |
| **Configuration role** | No existing role fits | The guest exists but does nothing |
| **Internal DNS** | Always | Other guests cannot find it by name |
| **[Service catalogue](../reference/service-catalogue.md)** | It has a browser UI | No friendly name, no TLS, no dashboard tile |
| **Monitoring** | It exposes metrics | It fails without anyone noticing |
| **Routine deploy and manual deploy menu** | Always, except for a stack | It drifts from its declaration; lint fails without the menu entry |
| **Secrets** | It needs credentials | The deploy fails or the service starts broken |
| **Documentation** | Anything about it is not obvious | The next change starts with research |

## Role ordering inside a container

Roles execute in the order they are listed in the container's YAML. A convention has emerged for application containers:

1. **Base setup** — system packages, time, hardening primitives common to every container.
2. **Container runtime**, if the service is a docker stack rather than a native install.
3. **Hardware drivers**, if the service needs them (typically GPU).
4. **Service-specific role(s)** — the actual purpose of the container.

The order matters: base sets up apt and timezone, the runtime depends on base, drivers may depend on the runtime (for the container toolkit), and the service depends on whatever it depends on. Inverting the order produces failures that look like role bugs but are ordering bugs.

## Variables and where they belong

Roles ship with sensible defaults. Container-specific overrides live at the call site in the container's YAML, alongside the role reference. Secrets are pulled from the runner's environment at apply time; see [secrets-and-state](secrets-and-state.md).

This keeps the role generic and the container's YAML the single source of "what does this container actually look like". You can answer "what is special about this container" by reading one file.

## Parking

A service that is not needed for a while can be parked instead of removed. The guest is stopped, does not start with the host, and leaves the routine deploy, because an apply would start it. Its data, name and proxy entry stay, so its monitoring reads as down while it is parked. The declaration says that it is parked and why. A parked service is not half-deployed: the state is deliberate and written down.

## Removal

Removing a service is the lockstep model in reverse, in two changes. The first takes the service out of routine deploys, monitoring, the service catalogue and DNS, and is applied. Once nothing references the service, the guest is destroyed. The second deletes the guest's declaration together with its entry in the manual deploy menu. Those two stay until the end because the destroy reads the declaration and is started from the menu, and lint insists that they match.

Doing this in order matters because Terraform destruction is the irreversible step; the prior steps are reversible up until the moment the container goes away. If the destruction fails or reveals that something still depends on the service, the situation is recoverable. If the container is destroyed first, it is not.

Destroying a guest deletes its own disk. Data kept on the host and mounted into the guest survives, so deciding whether to keep or delete it is a separate, final step.

## When a service is "done"

A service is done when:

- It is reachable by name on the internal zone, if anything connects to it.
- It is reachable through the proxy if it has a UI.
- It appears in monitoring if it exposes metrics.
- It is in the CI matrix and the next routine deploy includes it.
- Any post-deploy manual steps that cannot be expressed in IaC are recorded in the post-deploy runbook.

Anything less is not done; it is a half-deployed service waiting to confuse someone. The lockstep checklist exists to make this state unreachable.
