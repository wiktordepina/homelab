# Claude Code workstation: post-deploy setup

## What the service is

A VM (218) where Claude Code runs as the unprivileged `agent` user under root-owned managed settings, configured by the `claude_workstation` role. It works on forge repositories as `matabot`. The role README covers what the settings enforce and why.

Three things the role cannot do: mint `matabot`'s token, log Claude Code in, and grant the bot repositories.

## 1. Mint the bot's forge token

Before the first converge, because the role refuses to run without it. The token goes from Forgejo straight into the secret store and is never printed:

```bash
./run/host-ssh 216 "su - git -c '/usr/local/bin/forgejo --config /etc/forgejo/app.ini \
  admin user generate-access-token \
  --username matabot \
  --token-name workstation \
  --scopes write:repository,write:issue,read:user \
  --raw'" \
| ./run/pve-ssh 'read -r t && printf "export MATABOT_FORGE_TOKEN=%s\n" "$t" > /zpool/secrets/claude_workstation.sh && chmod 0644 /zpool/secrets/claude_workstation.sh'

./run/pve-ssh 'wc -c /zpool/secrets/claude_workstation.sh'
# 68 /zpool/secrets/claude_workstation.sh
```

`read:user` is for `fj whoami` and nothing else. Mode `0644` is required, not careless: the runner is unprivileged and cannot read a `0600` secret.

## 2. Apply

One at a time, waiting for each to finish. `tf_action` matters: the default is `plan`, which goes green and changes nothing.

```bash
gh workflow run _vm.yml --ref main -f vmid="218 - workstation" -f tf_action=apply
gh workflow run _dns.yml --ref main -f tf_action=apply
```

From a runner shell the equivalent is:

```bash
./run/execute_runner terraform_vm 218 apply
./run/execute_runner ansible_vm 218
./run/execute_runner terraform_dns apply
```

A freshly created VM does not trust the laptop yet; run `./run/host-key-push 218` once before using `./run/host-ssh 218`.

## 3. Log Claude Code in

The subscription login is interactive, so it is done once by hand, as the agent:

```bash
./run/host-ssh 218
su - agent
claude
# /login → Claude account with subscription → open the URL, paste the code back
```

Still in that session, confirm the managed settings are in force:

- `/status` lists **Enterprise managed settings (file)** among the setting sources.
- `/mcp` shows no claude.ai connectors (no Gmail, Drive or Calendar).
- `/permissions` shows the managed allow and deny lists and no way to add a rule.
- Shift+Tab never offers bypass permissions mode.

Then, from the agent's shell:

```bash
fj -H http://forge.home.matagoth.com:3000 whoami
# currently signed in to matabot@forge.home.matagoth.com:3000
```

And as root, after running any Bash command in a session:

```bash
journalctl -t claude-code-audit -n 5
# ... claude-code-audit[...]: {"session_id":"…","cwd":"/home/agent/work/…","command":"git status"}
```

## 4. Grant repositories

The bot sees nothing until it is granted a repository through the `agents` team. The procedure and the checks a repository must pass first are in the [Forgejo runbook](forgejo.md). Clone granted repositories under `/home/agent/work`. The agent reaches the forge on its own address, not through the reverse proxy, but git rewrites the public URL, so the clone URL from the web UI works as it is:

```bash
git clone https://forge.homelab.matagoth.com/matagoth-zaibatsu/<repo>.git ~/work/<repo>
git -C ~/work/<repo> remote get-url origin
# https://forge.homelab.matagoth.com/matagoth-zaibatsu/<repo>.git  (fetched via http://forge.home.matagoth.com:3000/)
```

## 5. The egress fence

The role enforces from the first converge: squid lets the agent reach only the names in `claude_workstation_egress_allowlist`, and the firewall closes every other way out. The converge ends by checking that squid refuses a name off the list, so a green run means squid enforces. That a program going round the proxy is dropped is a separate check, a direct request as the agent that must time out:

```bash
./run/host-ssh 218 'runuser -u agent -- curl -sS --noproxy "*" --max-time 5 -o /dev/null https://1.1.1.1/ ; echo exit=$?'
# curl: (28) Connection timed out after 5000 milliseconds
# exit=28
```

What is being refused:

```bash
./run/host-ssh 218 'grep TCP_DENIED /var/log/squid/access.log | tail'

# Traffic that tried to go round the proxy, out and in
./run/host-ssh 218 'nft list set inet egress observed_output; nft list set inet ingress observed_input'
```

A `TCP_TUNNEL/503 ... HIER_NONE` line is not a refusal: squid is holding a failed DNS lookup (the resolver has answered `SERVFAIL` for `astral.sh` more than once). Retry a minute later.

To widen the list for a new kind of work, build it from a record rather than a guess. Set `claude_workstation_egress_enforce: false` on a branch and dispatch `_vm.yml` from it; squid then allows every name and logs it. Run the work as the agent in a throwaway home, so its tool installs start from nothing and its own home is left alone. This is how the current list was built, from Claude Code's, uv's, mise's and mait-code's installers, a mise/uv/npm project and a first memory search:

```bash
./run/host-ssh 218
date -u +%s > /var/tmp/record-start
install -d -o agent -g agent -m 0700 /var/tmp/record-home
runuser -u agent -- env HOME=/var/tmp/record-home \
  HTTP_PROXY=http://127.0.0.1:3128 HTTPS_PROXY=http://127.0.0.1:3128 \
  http_proxy=http://127.0.0.1:3128 https_proxy=http://127.0.0.1:3128 \
  NO_PROXY=localhost,127.0.0.1 no_proxy=localhost,127.0.0.1 \
  PATH=/var/tmp/record-home/.local/bin:/usr/local/bin:/usr/bin:/bin \
  bash -l
# ... run the installers or the workflow, then exit

awk -v s="$(cat /var/tmp/record-start)" '$1 >= s {print $4, $6, $7}' /var/log/squid/access.log \
  | sed -E 's#(https?://[^/]+).*#\1#' | sort | uniq -c | sort -rn
rm -rf /var/tmp/record-home /var/tmp/record-start
```

Add the names the work needs to `claude_workstation_egress_allowlist`, set enforcement back on, and dispatch again. Squid keeps two days of logs, so read the record the same day.

## 6. Run a Remote Control server

A project gets a Remote Control server when its `claude-rc@` unit runs. Projects listed in `claude_workstation_rc_projects` start at boot. Open and close the others from maitre-d's UI. If the UI is unavailable, start one as root:

```bash
./run/host-ssh 218 'systemctl start claude-rc@<project>; sleep 10; systemctl is-active claude-rc@<project>'
# active
```

It then appears in the Claude app and at claude.ai/code under the project's name. The first start in a folder marks it trusted, so there is no prompt to answer. To see what the server is showing, or to use the session by hand:

```bash
./run/host-ssh 218
su - agent
tmux -L <project> attach      # Ctrl-b d to leave it running
```

Stop it with `systemctl stop claude-rc@<project>`, which ends every session it started. A unit that is **failed** has restarted five times in fifteen minutes. The usual cause is an expired login (step 3):

```bash
./run/host-ssh 218 'systemctl status claude-rc@<project> --no-pager; journalctl -u claude-rc@<project> -n 20 --no-pager'
```

## 7. maitre-d

The `maitre_d` role installs the control service from the pinned release, fetched with `forge-deploy`'s read-only token (see [Forgejo](forgejo.md) for the `deploy` team and minting it into `/zpool/secrets/maitre_d.sh`). Two things it cannot do: set the web UI's password, and mint the MCP clients' tokens. Both run as the `maitre-d` user and read secrets from stdin or print them once, never from the command line, because the agent can read every process's arguments.

**Set the web UI password.** Until it is set, every login fails. Setting it again ends every session:

```bash
./run/host-ssh 218
runuser -u maitre-d -- /opt/maitre-d/venv/bin/maitred password set --config /etc/maitre-d/maitred.toml
# prompts twice
```

Then sign in at `https://maitre-d.homelab.matagoth.com` from the laptop or the desktop. Every other address gets a `403` from the proxy.

**Mint a token per MCP client.** The client name is what the board records as the author of cards that client creates or refines, so give each machine or agent its own. The proxy lets only the laptop and the desktop through, `/mcp` included, so any other client also needs its address in the catalogue entry's `allow`:

The token is shown once, on stdout; the token's row goes to stderr. On the laptop, send it straight into a file of its own, so it never reaches the terminal, the shell history or Claude Code's config:

```bash
umask 077 && mkdir -p ~/.config/maitre-d
./run/host-ssh 218 'runuser -u maitre-d -- /opt/maitre-d/venv/bin/maitred token mint laptop -s card:create -s card:refine --config /etc/maitre-d/maitred.toml' \
  > ~/.config/maitre-d/laptop.token
#    1  laptop   read card:create card:refine   created 2026-10-13T14:50:25+00:00  last used never  live

stat -c '%A %s' ~/.config/maitre-d/laptop.token
# -rw------- 48
```

Add maitre-d at user scope, with a `headersHelper` that reads the file each time Claude Code connects. Passing the token with `--header` would leave it in the shell history and in plain text in `~/.claude.json`:

```bash
claude mcp add-json -s user maitre-d '{"type":"http","url":"https://maitre-d.homelab.matagoth.com/mcp","headersHelper":"printf '"'"'{\"Authorization\":\"Bearer %s\"}'"'"' \"$(cat ~/.config/maitre-d/laptop.token)\""}'

claude mcp list | grep maitre-d
# maitre-d: https://maitre-d.homelab.matagoth.com/mcp (HTTP) - ✔ Connected
```

A session already running does not pick the server up; start a new one. It then has the `rmc_` tools (`rmc_list_cards`, `rmc_create_card`, `rmc_refine_card` and the other reads). A card created or refined from it shows `created_by: laptop`, and the refine adds a comment by `laptop`. The remote API cannot archive or delete, so a test card is archived on 218 as the agent:

```bash
./run/host-ssh 218 'runuser -l agent -c "mc-tool-board archive <card-id>"'
# Card #<card-id> → Archived.
```

**Rotate a client's token.** Mint a new one into the same file, reconnect, then revoke the old one by its id. Revocation takes effect on the client's next request:

```bash
./run/host-ssh 218 'runuser -u maitre-d -- /opt/maitre-d/venv/bin/maitred token mint laptop -s card:create -s card:refine --config /etc/maitre-d/maitred.toml' \
  > ~/.config/maitre-d/laptop.token
# in Claude Code: /mcp → maitre-d → Reconnect (or start a new session)

./run/host-ssh 218 'runuser -u maitre-d -- /opt/maitre-d/venv/bin/maitred token list --config /etc/maitre-d/maitred.toml'
#    1  laptop   read card:create card:refine   created …  last used …  live
#    2  laptop   read card:create card:refine   created …  last used …  live
./run/host-ssh 218 'runuser -u maitre-d -- /opt/maitre-d/venv/bin/maitred token revoke <old-id> --config /etc/maitre-d/maitred.toml'
```

If a token may have leaked, revoke it first and mint second; the client is down until the new file is in place.

**Check it.** `/healthz` is unauthenticated. `memory_search` should be `hybrid`; anything else comes with `memory_search_reason` (maitre-d's README lists them):

```bash
curl -s https://maitre-d.homelab.matagoth.com/healthz
# {"status":"ok","version":"<pinned>","memory_search":"hybrid","memory_search_reason":null}

# The agent is refused the port outright, and the proxy is its only way in
./run/host-ssh 218 'runuser -u agent -- curl -s --max-time 5 http://10.20.1.218:8790/healthz; echo exit=$?'
# exit=7
```

## 8. Run a test job

`claude-job@` runs maitre-d's workflow runner, installed by the `maitre_d` role into `/opt/maitre-d-runner` from the pinned release. maitre-d starts jobs itself. This test starts one by hand, so that a failure points at the runner rather than the scheduler: write the job's directory as `maitre-d`, then start the unit. Do this after the first converge and after every maitre-d bump, since a bump can move the Claude Code that jobs run.

Check the install first. Nothing under the runner's directory may be the agent's to change, and the bundled CLI is the one the release notes name:

```bash
./run/host-ssh 218 'find /opt/maitre-d-runner ! -type l \( ! -user root -o -perm /022 \) -print | wc -l'
# 0
./run/host-ssh 218 'cd / && runuser -u agent -- /opt/maitre-d-runner/venv/lib/python3*/site-packages/claude_agent_sdk/_bundled/claude --version'
# <version in the release notes> (Claude Code)
```

Pick a forge-native checkout under `~agent/work` with a clean tree and an `origin`, then make a test card in it as the agent. The `default` workflow does the card, commits on a `card/<id>-<slug>` branch, pushes the branch (no PR) and completes the card:

```bash
./run/host-ssh 218
project=<project>
card=$(runuser -l agent -c "cd ~/work/$project && mc-tool-board add 'Job smoke: add GREETING.md' --project $project --json" | jq .id)
runuser -l agent -c "cd ~/work/$project && mc-tool-board refine $card --description 'Add a file named GREETING.md at the repository root that says hello.' --acceptance '- [ ] GREETING.md exists at the repository root and contains the word hello.'"
```

Write the job's directory as `maitre-d`. `input.json` is a `RunInput` from maitre-d's contract, built from the card as the board holds it:

```bash
job=smoke-$card
install -d -o maitre-d -g maitre-d -m 0700 /var/lib/maitre-d/jobs/$job
printf 'CLAUDE_JOB_PROJECT=%s\n' "$project" \
  | runuser -u maitre-d -- tee /var/lib/maitre-d/jobs/$job/job.env > /dev/null
runuser -l agent -c "cd ~/work/$project && mc-tool-board show $card --json" \
  | jq -c '{workflow: "default", on_limit: "fail",
            card: {id, project, title, description: (.description // ""), acceptance_criteria: (.acceptance_criteria // "")}}' \
  | runuser -u maitre-d -- tee /var/lib/maitre-d/jobs/$job/input.json > /dev/null

systemctl start claude-job@$job
journalctl -fu claude-job@$job
# INFO maitre_d_runner: card #<card>: default workflow
# …
# INFO maitre_d_runner: card #<card>: done
```

Read the outcome. It must parse as the contract, and say `done` with no denials. Each stage is a session of its own, and the telemetry mod records each one as `kind: job` against the unit:

```bash
/opt/maitre-d-runner/venv/bin/python -c 'import sys; from maitre_d_contract import parse_outcome; o = parse_outcome(open(sys.argv[1], "rb").read()); print(o.outcome, len(o.stages), "steps", len(o.denials), "denials")' \
  /var/lib/maitre-d/jobs/$job/result.json
# done <n> steps 0 denials
jq -r '.stages[] | [.name, .status, (.cost_usd // "")] | @tsv' /var/lib/maitre-d/jobs/$job/result.json

jq -r "select(.unit == \"claude-job@$job.service\") | [.kind, .claude_version, .updated_at] | @tsv" /var/lib/claude-telemetry/*.json
# job  <version>  …   (one line per model stage)

runuser -l agent -c "cd ~/work/$project && mc-tool-board show $card | head -2"
# #<card> (medium) Job smoke: add GREETING.md
#   project: <project>   status: Done
```

`parse_outcome` failing, or a `result.json` that is empty, means the runner wrote nothing usable: the journal has why. Exit status 2 with an empty result is an invalid `input.json`.

Clean up: delete the pushed branch, put the checkout back on its default branch, archive the card, and clear and remove the job:

```bash
runuser -l agent -c "cd ~/work/$project && b=\$(git branch --show-current) && git switch -q - && git push -q origin --delete \$b && git branch -q -D \$b"
runuser -l agent -c "mc-tool-board archive $card"
systemctl reset-failed claude-job@$job 2> /dev/null || true
rm -r /var/lib/maitre-d/jobs/$job
```

**Bumping maitre-d.** A release pins both maitred and the runner, and through `claude-agent-sdk` the Claude Code that jobs run. Set `maitre_d_version` and `maitre_d_commit` in `ansible/roles/maitre_d/defaults/main.yaml` to the new tag and its commit, check the release notes for a new mait-code pin (move `claude_workstation_mait_code_ref` in the same change) or a new bundled CLI, and converge 218: dispatch `_vm.yml` for `218 - workstation` with `tf_action=apply`, or `./run/execute_runner ansible_vm 218` from a runner shell. The converge reinstalls whichever of maitred and the runner reports another version. Then run the checks in [Check it](#7-maitre-d) and this test job again.

## 9. Reading the web through ariel

The agent reads pages only through ariel (LXC 219; see [ariel](ariel.md)). The role installs `/etc/claude-code/managed-mcp.json` with ariel as the only MCP server, allows its tools, and denies WebFetch. ariel is reached through squid, because Claude Code's MCP client honours the proxy variables, plain HTTP included.

Check the server connects, as the agent, through squid:

```bash
./run/host-ssh 218 'cd ~agent && runuser -u agent -- env HOME=/home/agent PATH=/home/agent/.local/bin:/usr/bin:/bin \
  HTTP_PROXY=http://127.0.0.1:3128 HTTPS_PROXY=http://127.0.0.1:3128 http_proxy=http://127.0.0.1:3128 https_proxy=http://127.0.0.1:3128 \
  NO_PROXY=localhost,127.0.0.1 no_proxy=localhost,127.0.0.1 claude mcp list'
# ariel: http://ariel.home.matagoth.com:8792/mcp (HTTP) - ✔ Connected

./run/host-ssh 218 'grep "ariel.home" /var/log/squid/access.log | tail -2'
# … TCP_MISS/200 … POST http://ariel.home.matagoth.com:8792/mcp - HIER_DIRECT/10.20.1.219 …
```

Check what a session has. Sessions get the proxy from the managed settings' `env`, so none is set here. This runs one short prompt on the subscription:

```bash
./run/host-ssh 218 'cd ~agent && runuser -u agent -- env HOME=/home/agent PATH=/home/agent/.local/bin:/usr/bin:/bin \
  claude -p "Reply with the single word ok." --output-format stream-json --verbose < /dev/null 2> /dev/null' \
| grep '"subtype":"init"' | jq -r '(.tools | map(select(test("Web|mcp"))) | join(", ")), (.mcp_servers | tostring)'
# WebSearch, mcp__ariel__budget, mcp__ariel__fetch, mcp__ariel__search
# [{"name":"ariel","status":"connected","source":"enterprise"}]
```

No `WebFetch` in the list, and ariel's `source` is `enterprise`. Jobs run the CLI bundled with the runner; run the same check with `$(ls /opt/maitre-d-runner/venv/lib/python3*/site-packages/claude_agent_sdk/_bundled/claude)` in place of `claude`, and expect the same two lines.

A session that reads a page shows `mcp__ariel__search` and `mcp__ariel__fetch` calls in its transcript, and ariel's own log on 219 records each one (`docker compose -f /opt/ariel/compose.yaml logs ariel`). Budgets are shared by every session for 24 hours; the `ariel (219)` dashboard shows what is left.
