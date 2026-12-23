# ariel: post-deploy setup

## What the service is

An LXC (219) running ariel and its SearXNG, configured by the `ariel` role: the workstation agents' way to read the web, by id rather than URL, with pages read by a quarantine model. The role README covers the fences and the release mechanism.

Four things the role cannot do, all before the first converge, which refuses to run without them: grant `forge-deploy` the repository, set up the quarantine model and its key in LiteLLM, make a Brave Search API key, and write `/zpool/secrets/ariel.sh`.

## 1. Grant `forge-deploy` the repository

The release is cloned on the apply runner with `forge-deploy`'s token, so `ariel` must be one of the `deploy` team's repositories (see [Forgejo](forgejo.md) for the team). Find the team's id, then add the repository:

```bash
./run/host-ssh 216 python3 - <<'EOF'
import sqlite3
c = sqlite3.connect('file:/mnt/forgejo/data/forgejo.db?mode=ro', uri=True)
print(c.execute("select id from team where lower_name = 'deploy'").fetchone())
EOF

curl -X PUT \
  -H "Authorization: token <matagoth-token>" \
  https://forge.homelab.matagoth.com/api/v1/teams/<deploy-team-id>/repos/matagoth-zaibatsu/ariel
```

Run the database query from the [Forgejo runbook](forgejo.md) again to confirm: `repos` should now list `ariel` beside `maitre-d`.

## 2. The quarantine model and its key in LiteLLM

ariel calls the model `ariel-quarantine`, and its key may call nothing else. LiteLLM keeps both in its database, so they are set up in its UI (`https://litellm.homelab.matagoth.com`):

- **Models -> Add Model:** provider OpenRouter; under the LiteLLM model name, the custom option, `openrouter/anthropic/claude-haiku-5.5`; public model name `ariel-quarantine`; the existing OpenRouter credential. The key editor only offers models listed in `/v1/models`, and a model reached only through the `openrouter/*` wildcard is not listed, hence the explicit entry.
- **Virtual Keys -> Create Key:** models `ariel-quarantine` only, a max budget of `15` with a monthly reset, and LLM API routes only. Copy the key once; it is not shown again.

Check the restriction with the key at hand (`read -s` keeps it out of the shell history and the screen):

```bash
read -rs -p 'LiteLLM key: ' k; echo
for m in ariel-quarantine openrouter/anthropic/claude-opus-5.5; do
  printf '%s: ' "$m"
  curl -sS -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $k" -H 'Content-Type: application/json' \
    https://litellm.homelab.matagoth.com/v1/chat/completions \
    -d "{\"model\":\"$m\",\"max_tokens\":5,\"messages\":[{\"role\":\"user\",\"content\":\"Say ok\"}]}"
done
# ariel-quarantine: 200
# openrouter/anthropic/claude-opus-5.5: 403
```

## 3. A Brave Search API key

SearXNG asks the Brave Search API, Yahoo and DuckDuckGo. Brave is the one that needs a key, and the only one that costs money, so the key gets a spending limit of its own on top of ariel's daily search budget.

- **Plan:** at `https://api-dashboard.search.brave.com`, subscribe to the Search plan. It comes with a monthly credit (about 1,000 queries at the time of writing) and charges per query beyond it.
- **Limit:** set the account's monthly usage limit to the credit, and check on the dashboard that reaching it stops requests rather than only warning. If it only warns, ariel's daily search budget is the only cap. Once Brave stops answering, Yahoo and DuckDuckGo still do.
- **Key:** API Keys -> Add API key, named `ariel`. Copy it for step 4.

## 4. Write the secrets

Four values in one file, none of them printed: `forge-deploy`'s token, minted straight from Forgejo; SearXNG's secret, generated on PVE; and the LiteLLM key from step 2 and the Brave key from step 3, typed at the prompt (in the same shell as step 2, `$k` still holds the LiteLLM key).

```bash
./run/host-ssh 216 "su - git -c '/usr/local/bin/forgejo --config /etc/forgejo/app.ini \
  admin user generate-access-token \
  --username forge-deploy \
  --token-name runner-ariel \
  --scopes read:repository \
  --raw'" \
| ./run/pve-ssh 'read -r t && printf "export ARIEL_FORGE_TOKEN=%s\n" "$t" > /zpool/secrets/ariel.sh && chmod 0644 /zpool/secrets/ariel.sh'

./run/pve-ssh 'printf "export ARIEL_SEARXNG_SECRET=%s\n" "$(openssl rand -hex 32)" >> /zpool/secrets/ariel.sh'

[ -n "$k" ] || read -rs -p 'LiteLLM key: ' k; echo
printf '%s\n' "$k" | ./run/pve-ssh 'read -r k && printf "export ARIEL_LITELLM_KEY=%s\n" "$k" >> /zpool/secrets/ariel.sh'
unset k

read -rs -p 'Brave key: ' b; echo
printf '%s\n' "$b" | ./run/pve-ssh 'read -r b && printf "export ARIEL_BRAVE_API_KEY=%s\n" "$b" >> /zpool/secrets/ariel.sh'
unset b

./run/pve-ssh 'cut -d= -f1 /zpool/secrets/ariel.sh; stat -c %a /zpool/secrets/ariel.sh'
# export ARIEL_FORGE_TOKEN
# export ARIEL_SEARXNG_SECRET
# export ARIEL_LITELLM_KEY
# export ARIEL_BRAVE_API_KEY
# 644
```

Mode `0644`, as for every secret here: the runner is unprivileged. The first command creates the file, so run it only the first time: running it again deletes the other three keys. To replace the forge token later, delete its line with `sed -i '/^export ARIEL_FORGE_TOKEN=/d' /zpool/secrets/ariel.sh` and append the new one with `>>`. To replace the LiteLLM key alone, rewrite that line with `sed -i '/^export ARIEL_LITELLM_KEY=/d'` first, then append as above.

To rotate the Brave key: add a new key on Brave's dashboard, swap the line, converge 219 (the changed settings restart SearXNG), check that Brave answers (step 6), then delete the old key on the dashboard:

```bash
read -rs -p 'New Brave key: ' b; echo
printf '%s\n' "$b" | ./run/pve-ssh 'read -r b && sed -i "/^export ARIEL_BRAVE_API_KEY=/d" /zpool/secrets/ariel.sh && printf "export ARIEL_BRAVE_API_KEY=%s\n" "$b" >> /zpool/secrets/ariel.sh'
unset b
gh workflow run _lxc.yml --ref main -f vmid="219 - ariel" -f tf_action=apply
```

## 5. Apply

One at a time, waiting for each to finish. `tf_action` matters: the default is `plan`, which goes green and changes nothing.

```bash
gh workflow run _lxc.yml --ref main -f vmid="219 - ariel" -f tf_action=apply
gh workflow run _dns.yml --ref main -f tf_action=apply
gh workflow run _lxc.yml --ref main -f vmid="210 - prometheus" -f tf_action=apply   # scrape jobs and dashboard
```

From a runner shell:

```bash
./run/execute_runner terraform_lxc 219 apply
./run/execute_runner ansible_lxc 219
./run/execute_runner terraform_dns apply
./run/execute_runner ansible_lxc 210
```

The first converge builds the image, which takes a few minutes. It ends by waiting for `/healthz` to report the pinned version.

## 6. Confirm it

219 has no `curl`. The checks run with Python: on the host for health, and inside the ariel container for everything else, because that is the path real traffic takes.

ariel answers on the host. From anywhere but the workstation and Prometheus, its ports time out:

```bash
./run/host-ssh 219 'python3 -c "import urllib.request; print(urllib.request.urlopen(\"http://127.0.0.1:8792/healthz\").read().decode())"'
# {"status":"ok","version":"0.3.0"}

curl -sS --max-time 5 http://10.20.1.219:8792/healthz ; echo exit=$?
# curl: (28) Connection timed out after 5005 milliseconds
# exit=28
```

Both containers run, SearXNG as its own user:

```bash
./run/host-ssh 219 'docker compose -f /opt/ariel/compose.yaml ps --format "{{.Service}} {{.State}}"; docker exec ariel-searxng-1 id'
# ariel running
# searxng running
# uid=977(searxng) gid=977(searxng) groups=977(searxng)
```

SearXNG has the Brave key and every engine answers. Asked directly, as ariel asks it, SearXNG names the engines behind each result and the ones that failed. A missing or rejected key does not fail the search: Brave is then simply absent from the first line, or listed on the second.

```bash
./run/host-ssh 219 'docker exec -i ariel-ariel-1 python -' <<'EOF'
import json, urllib.request
op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
r = json.load(op.open("http://searxng:8080/search?q=python+3.13+release+notes&format=json", timeout=20))
print("answered:", sorted({e for x in r["results"] for e in x.get("engines", [])}))
print("unresponsive:", r["unresponsive_engines"])
EOF
# answered: ['braveapi', 'duckduckgo web', 'yahoo']
# unresponsive: []
```

DuckDuckGo and Yahoo sometimes ask for a captcha and show up as unresponsive for a while; that is them, not the deployment. Over time, the *Search engines* panel on the `ariel (219)` dashboard shows the same per engine.

SearXNG logs a timeout fetching the ClearURLs rule lists at start. That download ignores its proxy setting and the fence drops it; the only loss is tracking parameters left in result URLs.

squid serves the open web and refuses the LAN, LiteLLM aside. The LAN probes use 443, because squid refuses any other port before it looks at the destination, which would make a 403 prove nothing. The reverse proxy's names must be refused too, LiteLLM's public name included: a tunnel to nginx could ask for any site it fronts.

```bash
./run/host-ssh 219 'docker exec -i ariel-ariel-1 python -' <<'EOF'
import urllib.request, urllib.error
P = "http://10.20.1.219:3128"
op = urllib.request.build_opener(urllib.request.ProxyHandler({"http": P, "https": P}))
for u in ["https://example.com/", "https://forge.homelab.matagoth.com/", "https://litellm.homelab.matagoth.com/",
          "http://localai.home.matagoth.com:4000/health/liveliness", "http://localai.home.matagoth.com/"]:
    try:
        print(u, op.open(u, timeout=15).status)
    except urllib.error.HTTPError as e: print(u, "HTTP", e.code)
    except Exception as e: print(u, type(e).__name__, str(e)[:70])
try:
    urllib.request.build_opener(urllib.request.ProxyHandler({})).open("https://example.com/", timeout=5)
    print("direct: open")
except Exception as e: print("direct:", type(e).__name__, str(e)[:60])
EOF
# https://example.com/ 200
# https://forge.homelab.matagoth.com/ URLError <urlopen error Tunnel connection failed: 403 Forbidden>
# https://litellm.homelab.matagoth.com/ URLError <urlopen error Tunnel connection failed: 403 Forbidden>
# http://localai.home.matagoth.com:4000/health/liveliness 200
# http://localai.home.matagoth.com/ TimeoutError timed out
# direct: URLError <urlopen error [Errno 101] Network is unreachable>
```

The `localai` name is allowed, but the firewall opens only port 4000 on it to squid, so port 80 hangs until squid gives up. Any `direct: open` means the containers can go round squid, and the fence is broken.

End to end: one search, then a fetch of its first result. This spends one search and one quarantine call of the day's budgets, at a fraction of a cent, and one fetch unless the page is still in ariel's cache from an earlier run.

```bash
./run/host-ssh 219 'docker exec -i ariel-ariel-1 python -' <<'EOF'
import asyncio, json
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
def out(res):
    return res.structured_content if res.structured_content is not None else {"text": res.content[0].text}
async def main():
    async with streamable_http_client("http://127.0.0.1:8792/mcp") as streams:
        async with ClientSession(streams[0], streams[1]) as s:
            await s.initialize()
            found = out(await s.call_tool("search", {"query": "python 3.13 release notes", "max_results": 3}))
            first = found["results"][0]
            print("search:", first["id"], first["site"])
            page = out(await s.call_tool("fetch", {"id": first["id"], "question": "What are two headline features of this release?"}))
            print("fetch:", page["found"], page["answer"][:120])
            print("budget:", out(await s.call_tool("budget", {})))
asyncio.run(main())
EOF
# search: r_izdkfu42xmwqg python.org
# fetch: yes Two headline features of Python 3.13.0 listed on the page are a new and improved interactive interpreter ...
# budget: {'fetches': ..., 'searches': ..., 'domains': ..., 'quarantine_calls': ..., 'session_fetches': ..., 'session_searches': ...}
```

Search results come back as ids, never URLs, and the fetch returns an answer, not the page.

What was refused inbound, by source:

```bash
./run/host-ssh 219 'nft list set inet ingress observed_input'
```

Prometheus shows both targets up (`up{job=~"ariel|ariel_node"}`), and the `ariel (219)` dashboard is in Grafana. How the workstation reaches ariel, and how to check it, is step 9 of the workstation's runbook ([Reading the web through ariel](claude-code-workstation.md#9-reading-the-web-through-ariel)).
