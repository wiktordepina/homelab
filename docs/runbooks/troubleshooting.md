# Troubleshooting

This runbook is a triage guide for common failure modes. It is organised by symptom rather than by component, since most failures are first noticed by what does not work rather than by what is broken.

For each symptom, the structure is the same: what the symptom looks like, the most likely causes in rough order of probability, and where to look first.

The runbook is deliberately not exhaustive. Failures specific to one service belong with that service's documentation; failures specific to one upstream tool are usually best diagnosed using that tool's documentation. What lives here is the homelab-shaped subset: the failures that arise from the homelab's particular shape and conventions.

Known failures documented elsewhere: [Home Assistant's remote URL returns 403](post-deploy/home-assistant.md#nabu-casa-remote-url-returns-403-forbidden), and [known converge failures](patch-sweep.md#4-converge) (image prune timeout, remote access cut off for an old Home Assistant).

## A new service is unreachable

A new service has been provisioned and configured, but trying to reach it fails. The cause is almost always a missing piece of the lockstep checklist; see [add-service](add-service.md).

```mermaid
flowchart TD
    A{"Reach it by IP?"} -- "no" --> A1["Container or service is down,<br/>or the wrong address"]
    A -- "yes" --> B{"By its home.matagoth.com name?"}
    B -- "no" --> B1["Record missing, or<br/>DNS not applied"]
    B -- "yes" --> C{"By its homelab.matagoth.com name?"}
    C -- "does not resolve,<br/>or wrong site" --> C1["Catalogue entry missing, or<br/>DNS or 110 not applied"]
    C -- "error page" --> C2["Backend must trust<br/>the proxy"]
    C -- "loads, never updates" --> C3["WebSocket upgrade<br/>not forwarded"]
```

**Reach by IP works, reach by name does not.** The internal DNS record was not added or DNS was not applied. Check the internal zone for the service's hostname; if it is missing, edit the zone file and apply DNS. If the record is there but resolution fails, the issue is on the resolver side rather than the records side. Guests ask the router (`10.20.0.1`), which passes internal names to the nameserver on `201`. Ask each in turn:

```bash
dig +short @10.20.0.1 <hostname>.home.matagoth.com                         # the router
./run/host-ssh 201 'dig +short @127.0.0.1 <hostname>.home.matagoth.com'    # the nameserver
```

An answer from the second but not the first points at the router's forwarding or its cache. Do not query `201` from the laptop: it answers only its own subnet and returns `REFUSED` to everyone else, which looks like a fault and is not one.

**Reach by name works, reach via the proxy does not.** The record, the proxy block and the dashboard tile all come from one entry in `config/services.yaml`, but each is applied separately. If the name does not resolve, the DNS run that the merge started failed or never ran. If it resolves but the proxy does not answer for it, `110` has not been converged since the entry was added.

**Reach via the proxy returns errors but the backend is up.** The backend may need to be told it is behind a proxy. Some services reject forwarded headers from unknown sources, or build absolute URLs from the wrong host. See [concepts/reverse-proxy](../concepts/reverse-proxy.md) for the trusted-proxies pattern.

**Live updates do not work.** Pages load but never refresh, real-time features do nothing, dashboards are frozen. The proxy is almost certainly not forwarding the protocol upgrade headers needed for WebSockets; this is configuration on the proxy itself, not on the backend. See the same concept doc.

## An apply fails with an authentication error

A Terraform or Ansible apply fails with an authentication-related error against an upstream service: Proxmox API rejection, DNS provider 401, registry pull failure, anything that looks like "the credential is wrong".

**The credential is missing.** A required environment variable is empty. The runner sources every script in `/pve/secrets/` before applying; if a new secret was added but its file is missing on the host, the variable is empty rather than absent and the failure is downstream. On PVE, check `/zpool/secrets/` for a file containing the relevant credential.

**The credential is there but unreadable.** The runner is an unprivileged container, so it can only read files with the world-read bit. A `0600` file fails exactly like a missing one:

```bash
./run/pve-ssh 'find /zpool/secrets -type f ! -perm -o=r'
# (no output)
./run/pve-ssh 'chmod 0644 /zpool/secrets/<file>.sh'
```

**The credential is wrong.** The secret was added but the value is incorrect, has expired, or has insufficient scope. API tokens that look right but lack the necessary scope are a particularly common trap. Regenerate the credential with the right scope and update the secrets file.

**The credential has been rotated upstream without being updated locally.** Remote services occasionally rotate or revoke credentials. Confirm the credential is still valid by testing it directly against the upstream API; if it is not, replace it.

## Terraform reports state lock or unexpected drift

A Terraform apply fails because the state is locked, or because the plan shows changes nobody recently made through IaC.

**State is locked.** Another apply is using the same state file. The lock belongs to the running process and goes with it, so do not try to force it. Find the other run and let it finish:

```bash
gh run list --status in_progress
./run/host-ssh 600 'docker ps --filter name=runner'
```

**Plan shows unexpected changes to a container.** Someone has changed the container's configuration on the Proxmox host outside of IaC, or the container's configuration has drifted because of a Proxmox upgrade. The plan is correct: it shows the difference between what IaC declares and what is currently true. Reconcile by either updating `config/lxc/<vmid>.yaml` to match reality or applying to make reality match the YAML.

**Plan shows recreation of an existing resource.** This is more serious. Either an attribute that requires recreation has changed, or the state has lost track of the resource and Terraform thinks it needs to create a new one alongside the existing instance. Recreations are sometimes intended (a hostname change, for example) and sometimes catastrophic (a resource being recreated and replacing the running instance). Read the plan carefully before applying and confirm intent.

## Ansible cannot reach a container

A configuration apply fails with an SSH or unreachable error.

**The container is not running.** Provisioning succeeded but the container is stopped, perhaps because of a host reboot. Start the container and retry.

**A GPU container will not start.** 204 needs `/dev/nvidia*` on PVE. If PVE booted a kernel with no built NVIDIA module, the nodes are missing and the container refuses to start:

```bash
./run/pve-ssh 'uname -r; dkms status; systemctl --no-pager status nvidia-device-nodes | head -5'
```

Fix the module and converge PVE (`gh workflow run _pve.yml --ref main`), then start the container by hand, because the converge does not: `./run/pve-ssh pct start 204`. The [gpu_drivers README](../../ansible/roles/gpu_drivers/README.md#boot-chain-on-the-host) explains the chain.

**The container is running but the SSH service is not yet up.** Newly provisioned hosts have a brief window where they are running but the SSH service has not finished starting. The rendered playbook already waits for the connection before running any role, so this should no longer surface as a failure — if it does, the wait timed out, meaning the host took unusually long to boot or never finished. Check the console through Proxmox rather than simply retrying.

**The runner does not have an SSH key for the container.** Configuration apply expects a key to be available in the runner's mounted SSH directory (`~/.ssh` on the runner). The `runner` role installs it there from `/pve/secrets/runner_id_rsa`; if that file is missing, the role fails rather than leaving the directory empty. If the key is present but the container rejects it, the container does not trust `config/worker_id_rsa.pub`. Terraform seeds it only at creation, so a container created some other way has to be given it by hand.

**Network unreachable.** The runner cannot reach the container's address at all. Confirm the container's network attachment is correct and that its address matches `terraform.ip_address` in `config/lxc/<vmid>.yaml`. For most services that is `10.20.1.<vmid>`; `100`, `110`, the runners and anything above `255` [have their own](../reference/lxc-schema.md#vmid-ranges).

**Reachable from the same subnet only.** The container answers hosts on its own subnet, but not the runner, the laptop or PVE, and an apply fails at `Wait until LXC <vmid> is back up`. The container's MAC changed, and the router (OPNsense) still maps its address to the old one until the ARP entry expires. A container keeps its MAC across a rebuild only because `config/lxc/<vmid>.yaml` pins `hwaddr`, so this happens when a pinned `hwaddr` is changed or removed (the container then takes the new or VMID-derived MAC on the next apply), or after a `pct restore` from a dump taken before the MAC was pinned. Confirm from a neighbour on the same subnet:

```bash
./run/host-ssh <neighbour-vmid> 'ping -c2 -W1 10.20.1.<vmid>; ip neigh show 10.20.1.<vmid>'
```

Replies there but not from the laptop mean the router's entry is stale. Compare the MAC the neighbour reports with the one in `/etc/pve/lxc/<vmid>.conf`, then flush the entry for the address in OPNsense under Interfaces -> Diagnostics -> ARP Table and retry the apply.

## The runner is offline

GitHub reports the runner as offline; workflows queue but do not start.

**The runner container is stopped, or its service is.** Check from the laptop:

```bash
./run/pve-ssh 'pct status 600'                 # pct start 600 if stopped
./run/host-ssh 600 'systemctl status "actions.runner.*" --no-pager | head -5'
./run/host-ssh 600 'systemctl restart "actions.runner.*"'
```

If 600 refuses the SSH connection, push the laptop's key to it once with `./run/host-key-push 600`.

If the service is missing or will not start, re-apply the runner role from the laptop, from a checkout of `origin/main`. A workflow cannot do it, and `ansible_lxc` refuses the runner range:

```bash
bootstrap/apply-runner converge 600
```

**The runner is fine and the job is only queued.** A run waits while another run in the same `concurrency` group is in progress, which looks the same from the outside. `gh run list --status in_progress` shows it.

**The runner is running but cannot reach GitHub.** A network problem between the homelab and GitHub. Confirm the runner can resolve and reach the upstream endpoints; this is rarely the cause but is worth ruling out.

**The runner's registration has been revoked or expired.** Re-registering with a fresh token fixes this; see [create-runner](create-runner.md).

## A forge CI job cannot download something

A Forgejo Actions job on 501 or 502 fails while fetching a toolchain, package or action: `403` from the proxy, `CONNECT tunnel failed`, `Could not resolve host`, or a connect timeout.

**The name is not on the runners' egress allowlist.** Jobs reach the outside only through squid on the runner, by name. See what was refused:

```bash
./run/host-ssh <vmid> 'grep TCP_DENIED /var/log/squid/access.log | tail -20 | awk "{print \$6, \$7}"'
```

If the refused name is one the job genuinely needs, add it to `forgejo_runner_egress_allowlist` in the `forgejo_runner` role's defaults and converge every runner, one at a time. The role README's *Adding to the allowlist* section has the details.

**The tool ignores the proxy.** Nothing shows in squid's log, and the job fails on connect or resolve instead. The job tried to go round the proxy, and the firewall dropped it:

```bash
./run/host-ssh <vmid> 'nft list set inet egress observed_forward'
```

Configure the tool to use `HTTPS_PROXY` (it is already in every job's environment) rather than opening the firewall.

**Squid answered 503, not 403.** `TCP_TUNNEL/503 ... HIER_NONE` in its log is a failed DNS lookup that squid is holding on to, not a refusal. Retry a minute later. The same squid fences 218 and 219, so these checks work there too.

**The cache misses every time.** If squid's log shows `TCP_DENIED` for the runner's own address on port 40000, the daemon is sending cache traffic through the proxy. Its unit's `NO_PROXY` must include the runner's own address.

## A workflow apply succeeded but the change is not live

The CI run is green, but the change does not appear to have taken effect.

**The run was a plan.** The dispatch default is `plan`: Terraform only previews and Ansible is skipped. The run's title says which it was, for example `LXC 206 - homeassistant (plan)`. Dispatch again with `apply`:

```bash
gh run list --workflow _lxc.yml --limit 5
gh workflow run _lxc.yml --ref main -f vmid="<vmid> - <hostname>" -f tf_action=apply
```

**Nothing was dispatched.** Merging applies only DNS changes (`terraform/dns/`, `config/services.yaml`) and `config/pve/playbook.yaml`. Everything else waits for a dispatch, so a green check on `main` is usually only lint.

**Only one of the relevant control planes was applied.** The workflow's matrix includes the layers that were edited, but if a cross-cutting layer was edited (DNS, reverse proxy, monitoring) and the workflow does not include it, the change committed without being applied. Check the workflow definition against the layers that were edited in the commit.

**The change was applied but caching is in the way.** Browser caches and DNS caches both routinely conceal a successful change. A hard reload, a new browser session, or waiting for the relevant TTL to expire usually clears it. If the homelab's internal resolver is itself caching aggressively, reduce the record's TTL for the next change cycle.

**An earlier converge failed part-way.** Ansible queues restarts until the end of a run, so a converge that fails after writing a file never restarts the service, and the next one sees nothing to change. Compare when the service started with when its config changed, then restart it:

```bash
./run/host-ssh <vmid> 'systemctl show -p ActiveEnterTimestamp <service>; stat -c %y <config-file>'
./run/host-ssh <vmid> 'systemctl restart <service>'
```

**The applied state is correct but a downstream service has not picked it up.** Some services reload only on signal, restart, or schedule. A reverse proxy reload after a configuration edit, a service restart after a configuration file change, a metrics collector reload after a scrape change: these may need to be triggered explicitly and may be missing from the configuration role. The fix is in the role, not in the apply.

## When in doubt

A surprising number of homelab failures resolve to one of two root causes: a missing piece of the lockstep checklist, or a secret that is missing or unreadable. When triage gets stuck, walk through the [add-service](add-service.md) lockstep against the service in question, and inspect the runner's environment for the secrets the apply expects. One of the two will usually surface the problem.

If the problem is not in either, suspect drift between IaC and reality (something changed by hand on the host) and run a plan against the relevant control planes to surface it. Drift hides the truth in plain sight: the apply succeeds, but it is not applying the thing you think it is.
