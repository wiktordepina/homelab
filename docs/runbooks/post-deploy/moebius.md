# moebius: post-deploy setup

## What the service is

An LXC (220) running moebius under systemd, configured by the `moebius` role: the receiver for the ffxiv repository's Dalamud exporter plugin. The plugin on the desktop writes snapshots with one token; readers on the laptop fetch them back with another. The role README covers the fence and the release mechanism; moebius's own README covers the API.

Six things the role cannot do. The first four come before the first converge, which refuses to run without them: create the data directory on PVE, give the `deploy` team the releases unit and the repository, pin a release, and write `/zpool/secrets/moebius.sh`. The last two come after it: confirm it, and point the plugin at it.

## Parked by default

220 is stopped and has `start_on_boot: false`, and it is not in the `homelab_iac.yml` matrix, because an apply starts the container. Its name, proxy entry and scrape jobs stay in place, so its Prometheus targets read as down while it is parked. The patch-drift report skips it.

To bring it back for a while, start it, then dispatch `_lxc.yml` with `apply` for `220 - moebius` to catch up on updates:

```bash
./run/pve-ssh 'pct start 220'
```

To park it again:

```bash
./run/pve-ssh 'pct shutdown 220 && pct status 220'
# status: stopped
```

To bring it back for good, also set `start_on_boot: true` and return 220 to the matrix.

## Pre-flight: the data directory

The snapshots live in `/zpool/moebius` on PVE, bind-mounted at `/var/lib/moebius`, so a rebuilt container keeps them. Create it as a dataset of its own, owned by the unprivileged container's root (uid `100000` on the host), before Terraform creates 220:

```bash
./run/pve-ssh 'zfs create zpool/moebius && chown 100000:100000 /zpool/moebius && ls -ldn /zpool/moebius'
# drwxr-xr-x 2 100000 100000 2 ... /zpool/moebius
```

The role sets the owner to the service user from inside the container.

## 1. Give `forge-deploy` the releases unit and the repository

The role downloads a release asset, which the code unit alone does not allow: Forgejo serves release attachments under the releases unit. On a forge whose `deploy` team was created with the code unit only, add releases in place. `permission` must be in the body, as for the `ci` team above:

```bash
curl -X PATCH \
  -H "Authorization: token <matagoth-token>" \
  -H 'Content-Type: application/json' \
  -d '{"name":"deploy","permission":"read","includes_all_repositories":false,"units":["repo.code","repo.releases"]}' \
  https://forge.homelab.matagoth.com/api/v1/teams/<deploy-team-id> \
  | jq '{permission, includes_all_repositories, units}'
# {"permission": "read", "includes_all_repositories": false, "units": ["repo.code", "repo.releases"]}

curl -X PUT \
  -H "Authorization: token <matagoth-token>" \
  https://forge.homelab.matagoth.com/api/v1/teams/<deploy-team-id>/repos/matagoth-zaibatsu/moebius
```

Run the database query from the [Forgejo runbook](forgejo.md) again: `units` should read `[(1, 1), (4, 1)]`, and `repos` should list `moebius`. The team's other repositories gain read access to their Releases too, which holds nothing they cannot already rebuild from the code.

## 2. Pin a release

A release is a `VERSION` bump merged to moebius's `main`; its release workflow tags it and attaches the binary and its `.sha256`. Take the three pins from the forge:

```bash
v=<new-version>
curl -s -H "Authorization: token <matagoth-token>" \
  "https://forge.homelab.matagoth.com/api/v1/repos/matagoth-zaibatsu/moebius/git/refs/tags/v$v" \
  | jq -r '.[0].object.sha'
curl -s -H "Authorization: token <matagoth-token>" -L \
  "https://forge.homelab.matagoth.com/matagoth-zaibatsu/moebius/releases/download/v$v/moebius-$v-linux-amd64.sha256"
```

Set `moebius_version`, `moebius_commit` and `moebius_sha256` in the role's defaults to those values.

## 3. Write the secrets

Three values, none of them printed: `forge-deploy`'s token, minted straight from Forgejo, and the two service tokens, generated on PVE. The write token goes to the plugin and the read token to readers, so they must differ; the role refuses them otherwise.

```bash
./run/host-ssh 216 "su - git -c '/usr/local/bin/forgejo --config /etc/forgejo/app.ini \
  admin user generate-access-token \
  --username forge-deploy \
  --token-name runner-moebius \
  --scopes read:repository \
  --raw'" \
| ./run/pve-ssh 'read -r t && printf "export MOEBIUS_FORGE_TOKEN=%s\n" "$t" > /zpool/secrets/moebius.sh && chmod 0644 /zpool/secrets/moebius.sh'

./run/pve-ssh 'for n in WRITE READ; do printf "export MOEBIUS_%s_TOKEN=%s\n" "$n" "$(openssl rand -hex 32)"; done >> /zpool/secrets/moebius.sh'

./run/pve-ssh 'cut -d= -f1 /zpool/secrets/moebius.sh; stat -c %a /zpool/secrets/moebius.sh'
# export MOEBIUS_FORGE_TOKEN
# export MOEBIUS_WRITE_TOKEN
# export MOEBIUS_READ_TOKEN
# 644
```

Mode `0644`, as for every secret here: the runner is unprivileged. The first command creates the file, so run it only the first time: running it again deletes both service tokens. To replace the forge token later, delete its line with `sed -i '/^export MOEBIUS_FORGE_TOKEN=/d' /zpool/secrets/moebius.sh` and append the new one with `>>`. To rotate a service token, replace its line the same way (`sed -i '/^export MOEBIUS_WRITE_TOKEN=/d'` first), converge 220, and update its holder (step 6 for the write token).

## 4. Apply

One at a time, waiting for each to finish. `tf_action` matters: the default is `plan`, which goes green and changes nothing.

```bash
gh workflow run _lxc.yml --ref main -f vmid="220 - moebius" -f tf_action=apply
gh workflow run _dns.yml --ref main -f tf_action=apply
gh workflow run _lxc.yml --ref main -f vmid="110 - nginx" -f tf_action=apply        # the proxy's server block
gh workflow run _lxc.yml --ref main -f vmid="210 - prometheus" -f tf_action=apply   # scrape jobs
```

From a runner shell:

```bash
./run/execute_runner terraform_lxc 220 apply
./run/execute_runner ansible_lxc 220
./run/execute_runner terraform_dns apply
./run/execute_runner ansible_lxc 110
./run/execute_runner ansible_lxc 210
```

The converge ends by waiting for `/healthz` to report the pinned version.

## 5. Confirm it

From the laptop, through the proxy, with the tokens read from the secrets file and the plugin's example snapshot from a checkout of ffxiv:

```bash
W=$(./run/pve-ssh 'sed -n "s/^export MOEBIUS_WRITE_TOKEN=//p" /zpool/secrets/moebius.sh')
R=$(./run/pve-ssh 'sed -n "s/^export MOEBIUS_READ_TOKEN=//p" /zpool/secrets/moebius.sh')
u=https://moebius.homelab.matagoth.com
gzip -c ../ffxiv/plugin/schema/examples/snapshot.json > /tmp/snapshot.json.gz
post() { curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $1" -H 'Content-Encoding: gzip' --data-binary @"$2" "$u/v1/snapshots"; }

post "$W" /tmp/snapshot.json.gz                 # 201 (200 if it was posted before)
post "$W" /tmp/snapshot.json.gz                 # 200, a duplicate
echo '{"snapshot_id":"x"}' | gzip > /tmp/bad.gz
post "$W" /tmp/bad.gz                           # 400
post "$R" /tmp/snapshot.json.gz                 # 401, the read token cannot write
curl -s -H "Authorization: Bearer $R" "$u/v1/characters/$(jq -r .character.content_id ../ffxiv/plugin/schema/examples/snapshot.json)/latest" | jq -r .snapshot_id
# the example's snapshot_id
curl -s "$u/healthz"                            # {"status":"ok","version":"<pinned>"}
curl -s -m 5 -o /dev/null -w '%{http_code}\n' http://10.20.1.220:8080/healthz   # 000: fenced
curl -s -m 5 -o /dev/null -w '%{http_code}\n' http://10.20.1.220:9102/metrics   # 000: fenced
unset W R
```

The example snapshot stays stored: retention keeps it as its day's newest. Prometheus's targets page should show `moebius` and `moebius_node` up.

## 6. Point the plugin at it

On the desktop, in the game: `/xlplugins`, the exporter's settings. Set the URL to `https://moebius.homelab.matagoth.com` (the plugin appends `/v1/snapshots`) and the token to the write token, then press **Send now**: the settings window's last send result should read 201. The token is stored in plain text in the plugin's configuration, which is why it is the write token alone.

Readers take the URL and the read token from their own environment; see the reader's documentation in ffxiv.
