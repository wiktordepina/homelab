# Post-deploy service setup

This runbook covers the manual steps that have to happen *after* a service has been provisioned and configured by IaC, before the service is fully usable. It exists because some configuration cannot, or should not, be expressed as code in this repository.

If a step here can reasonably be moved into IaC, it should be. Treat the contents of this document as a backlog of automation candidates as much as a procedural reference.

Each service has its own page:

| Service | Host | Before the first converge | After it |
|---|---|---|---|
| [Arr stack](post-deploy/arr-stack.md) | 205 | VPN credentials, usenet accounts | Indexers, download clients, links between the apps |
| [Home Assistant](post-deploy/home-assistant.md) | 206 | - | Onboarding, trusted proxy, Hue pairing |
| [LiteLLM](post-deploy/litellm.md) | 207 | Secrets | Provider credentials, models, virtual keys |
| [Forgejo](post-deploy/forgejo.md) | 216 | - | Organisation, teams, branch protection, CI token |
| [Claude Code workstation](post-deploy/claude-code-workstation.md) | 218 | `matabot` and `forge-deploy` tokens | Login, repository grants, maitre-d password and tokens |
| [ariel](post-deploy/ariel.md) | 219 | Repository grant, LiteLLM model and key, Brave key, secrets | Checks |
| [moebius](post-deploy/moebius.md) (parked) | 220 | Dataset, repository grant, release pin, secrets | Checks, plugin settings |
| [malek](post-deploy/malek.md) | 221 | Dataset, repository grant, secrets | First run, checks |
| [NetAlertX](post-deploy/netalertx.md) | 213 | - | Scan settings, DHCP reservations, notifications |

## What belongs here

A manual step belongs in this document when at least one of the following is true:

- **The service owns its own configuration at runtime.** Some services persist their configuration in files they manage themselves (writing to disk in response to UI actions). Templating those files from Ansible would clobber the service's own writes on the next apply. The right answer is to do the initial configuration through the service's UI and document it.
- **Onboarding requires an interactive flow.** Account creation, owner setup, location and time zone selection, an admin password set in the UI: these are first-run flows that have no IaC equivalent.
- **A secret is generated through the service's UI.** Long-lived API tokens and similar credentials are issued through web UIs and shown only once. Capturing the value and storing it in the homelab's secrets requires a human in the loop.
- **An integration requires user interaction at the device.** Pairing a hub, pressing a physical link button, scanning a QR code: these cannot be automated regardless of how thorough the IaC is.

A manual step does **not** belong here when it could be expressed as a role variable, a template, or a one-time task in a configuration role. Those are bugs to fix, not entries to document.

## Format for new entries

Each service's page should be self-contained. [Home Assistant](post-deploy/home-assistant.md) is the model to copy. The header identifies the service and the container it runs in. The body lists steps in order, with each step naming what it does, why it cannot be automated, and what you need to do.

Steps that are deferred, known to be needed eventually but not done yet (for example, wiring monitoring once the service has a stable token), are marked as such with a note about what triggers them. The codeowner prefers explicit deferral over silent skipping: "we will do this later" is a useful operational state.

Steps that are *automation candidates* (things that *could* be in IaC with effort but the codeowner has not yet committed to) are marked as such, so the document also functions as a backlog.

## Adding a new entry

When provisioning a new service that has manual setup, add a page under `docs/runbooks/post-deploy/` and a row to the table above, using the same shape as the Home Assistant page: what the service is, then a numbered or bulleted list of post-deploy steps. For each step, name what cannot be automated and why; this both helps whoever performs the procedure next and identifies which steps are temporary versus inherent.

Cross-link to the page from the relevant role's notes and from any reference document that introduces the service, so the manual steps are discoverable from the places where someone first encounters the service.
