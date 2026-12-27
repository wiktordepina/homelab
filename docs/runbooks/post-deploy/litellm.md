# LiteLLM: post-deploy setup

## What the service is

LiteLLM runs as a stack on LXC 207 at `10.20.1.207:4000`, from `config/docker/litellm/`, and gives the homelab one API in front of several model providers. The compose file sets `STORE_MODEL_IN_DB`, so the provider credentials, models and virtual keys are created in its UI and exist only in its Postgres volume.

Losing that volume breaks every client at once: the routes are gone, and so are the keys the clients hold.

## Before the first converge

`/zpool/secrets/litellm.sh` has to export five values: `LITELLM_MASTER_KEY`, `LITELLM_SALT_KEY`, `LITELLM_DB_PWD`, `LITELLM_REPORTING_PWD` and `UI_PASSWORD`. See [Adding a secret](../add-service.md#adding-a-secret).

> [!WARNING]
> Never change `LITELLM_SALT_KEY` once the service is in use. It encrypts the provider credentials in the database, and with a different value they cannot be read and have to be entered again.

Sign in at `https://litellm.homelab.matagoth.com` as `matagoth`, with `UI_PASSWORD`.

## 1. Provider credentials

Create an API key with each provider, with a spending limit where the provider offers one, and add it under **Models -> LLM Credentials** as `OpenAI`, `DeepSeek` and `OpenRouter`.

## 2. Models

| Public model name | Provider and model | Used by |
|---|---|---|
| `openai/*` | OpenAI, any model | Open WebUI and other general clients |
| `deepseek/*` | DeepSeek, any model | The same |
| `openrouter/*` | OpenRouter, any model | The same |
| `ha-voice` | OpenAI, `gpt-5-mini` with minimal reasoning effort | Home Assistant's voice assistant |
| `ariel-quarantine` | OpenRouter, see [ariel](ariel.md#2-the-quarantine-model-and-its-key-in-litellm) | ariel |

The last two are fixed names for one model each. A key can then be limited to that model, and the model can be changed here without touching the client.

## 3. Virtual keys

Give each client a key of its own, so that its spend shows separately and it can be revoked alone. The two that run unattended also have a budget:

| Key | Models | Budget | Its value goes in |
|---|---|---|---|
| `ha-voice` | `ha-voice` only | 10 USD, monthly reset | Home Assistant's UI |
| `ariel` | `ariel-quarantine` only | 15 USD, monthly reset | `/zpool/secrets/ariel.sh` |

Limit both to LLM API routes. A key is shown once, when it is created.

## 4. Clients set up by hand

- **Open WebUI** on the same host: under **Admin Settings -> Connections**, an OpenAI-compatible connection to `http://10.20.1.207:4000/v1` with its own key (named `LocalAI`).
- **ariel:** write the new key to the secrets store and converge 219, as in [its page](ariel.md#4-write-the-secrets).

## 5. Confirm it

List what the database holds. It prints names and limits, never a key:

```bash
./run/host-ssh 207 'docker exec -i litellm_db psql -U llmproxy -d litellm -At' <<'EOF'
select 'model', model_name from "LiteLLM_ProxyModelTable" order by 2;
select 'key', key_alias, models, max_budget, budget_duration from "LiteLLM_VerificationToken" where key_alias is not null order by 2;
EOF
# model|ariel-quarantine
# model|deepseek/*
# model|ha-voice
# model|openai/*
# model|openrouter/*
# key|ariel|{ariel-quarantine}|15|30d
# key|ha-voice|{ha-voice}|10|30d
# ...
```

Keys with no name are LiteLLM's own login sessions.

Then send one request with each restricted key. The [ariel page](ariel.md#2-the-quarantine-model-and-its-key-in-litellm) has a command that also checks the key is refused other models.

## Who can connect to the database

Postgres is published on `10.20.1.207:5432`, but `config/docker/litellm/pg_hba.conf` accepts only:

- `llmproxy` from the stack's own network, `10.6.0.0/24`
- `reporting` from Home Assistant, `10.20.1.206`
- anyone inside the container, without a password, which is what the `docker exec` commands on this page use

The network's gateway, `10.6.0.1`, is refused although it is in that range. Docker shows it as the client for connections from 207 itself, from other stacks and over IPv6.

A new client needs its own line in that file and a converge of 207. To see refused connections:

```bash
./run/host-ssh 207 'docker logs --since 1h litellm_db 2>&1 | grep "pg_hba.conf rejects"'
```

## Rotating the database password

`LITELLM_DB_PWD` belongs to `llmproxy`, a superuser in the stack's Postgres. Postgres reads it from the environment only when its volume is empty, so the password has to be changed in the database as well as in the secrets store. A converge on its own would lock LiteLLM out.

Home Assistant reads spend as `reporting`, with `LITELLM_REPORTING_PWD`, and is not affected. To rotate that one, replace its line and converge 207, which sets it in the database, then update Home Assistant.

A converge also pulls new images, so snapshot first:

```bash
./run/pve-ssh 'zfs snapshot zpool/subvol-207-disk-0@pre-rotate-<yyyy-mm-dd>'
```

Set the new password in both places, then converge straight away: until the converge finishes, LiteLLM cannot open new database connections. The value goes into a URL unescaped, so keep it to hex. Run this in one shell; it never prints the value:

```bash
new=$(openssl rand -hex 32)

printf '%s\n' "$new" | ./run/pve-ssh 'read -r v && sed -i "/^export LITELLM_DB_PWD=/d" /zpool/secrets/litellm.sh && printf "export LITELLM_DB_PWD=%s\n" "$v" >> /zpool/secrets/litellm.sh'

printf "ALTER USER llmproxy WITH PASSWORD '%s';\n" "$new" | ./run/host-ssh 207 'docker exec -i litellm_db psql -v ON_ERROR_STOP=1 -U llmproxy -d litellm'
# ALTER ROLE

gh workflow run _lxc.yml --ref main -f "vmid=207 - localai" -f tf_action=apply
```

Check that the database accepts it. `-h db` matters: Postgres trusts connections from localhost without a password, so a check without it always passes.

```bash
printf '%s\n' "$new" | ./run/host-ssh 207 'docker exec -i litellm_db sh -c "read -r p; PGPASSWORD=\$p psql -w -h db -U llmproxy -d litellm -Atc \"select 1\""'
# 1
unset new
```

The rotation is not finished until the converge succeeds. If it fails, LiteLLM looks healthy but still holds the old password and works only through connections it already has open, so fix the cause and dispatch it again.

After the converge, the stack is healthy and `reporting` has exited cleanly:

```bash
./run/host-ssh 207 'docker ps -a --filter label=com.docker.compose.project=litellm --format "{{.Names}} {{.Status}}"'
# litellm-reporting-1 Exited (0) 1 minute ago
# litellm-litellm-1 Up 1 minute (healthy)
# litellm_db Up 1 minute (healthy)
```

Then send one chat through Open WebUI and check that its spend reaches Home Assistant's `llm-costs` dashboard. Destroy the snapshot once everything works.

## Backing it up

Nothing copies this database anywhere. Take a dump before rebuilding 207 or upgrading LiteLLM across a major version:

```bash
./run/host-ssh 207 'docker exec litellm_db pg_dump -U llmproxy -Fc litellm' > litellm.dump
```

The dump is useless without the same `LITELLM_SALT_KEY`. It contains key hashes, which LiteLLM accepts in place of the keys, so treat it as a secret and keep it out of the repository.

Declaring the models in a mounted `config.yaml` is an *automation candidate*.
