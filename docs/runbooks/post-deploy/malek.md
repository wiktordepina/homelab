# malek: post-deploy setup

## What the service is

An LXC (221) that runs malek once a day, configured by the `malek` role: it matches PVE's inventory of the homelab against public vulnerability data. It has no web page. The role README covers the daily run, the fences and how to read the results.

Three things the role cannot do. The dataset comes before the change is merged, and the other two before the first converge, which refuses to run without the secrets: create the dataset on PVE, give `forge-deploy` the repository, and write the secrets.

## 1. Create the dataset

The database lives in `/zpool/malek` on PVE, so a rebuilt container keeps it. It must exist before the merge: a change to `config/pve/playbook.yaml` converges PVE straight away, and its snapshot list names the dataset. The converge of 221 needs it too, to mount it:

```bash
./run/pve-ssh 'zfs create zpool/malek && chown 100000:100000 /zpool/malek && ls -ldn /zpool/malek'
# drwxr-xr-x 2 100000 100000 2 ... /zpool/malek
```

## 2. Give `forge-deploy` the repository

The role downloads a release asset with `forge-deploy`'s token. The `deploy` team already has the releases unit (see [Forgejo](forgejo.md)); add the repository:

```bash
curl -X PUT \
  -H "Authorization: token <matagoth-token>" \
  https://forge.homelab.matagoth.com/api/v1/teams/<deploy-team-id>/repos/matagoth-zaibatsu/malek
```

Run the database query from the Forgejo runbook again: `repos` should list `malek`.

## 3. Write the secrets

None of the values is printed. First `forge-deploy`'s token, minted straight from Forgejo:

```bash
./run/host-ssh 216 "su - git -c '/usr/local/bin/forgejo --config /etc/forgejo/app.ini \
  admin user generate-access-token \
  --username forge-deploy \
  --token-name runner-malek \
  --scopes read:repository \
  --raw'" \
| ./run/pve-ssh 'read -r t && printf "export MALEK_FORGE_TOKEN=%s\n" "$t" > /zpool/secrets/malek.sh && chmod 0644 /zpool/secrets/malek.sh'
```

Then the ntfy user. ntfy wants a password hash for every user, but only the token is used, so the password is random and thrown away. `script` is there because `ntfy user hash` reads only from a terminal:

```bash
./run/host-ssh 202 'p=$(openssl rand -hex 24)
  printf "%s\n%s\n" "$p" "$p" | script -qec "ntfy user hash" /dev/null | tr -d "\r" | grep -o "\$2a\$.*"
  ntfy token generate' \
| ./run/pve-ssh 'read -r h && read -r t && printf "\n# malek (221): write-only on homelab-alerts\nexport NTFY_MALEK_PASSWORD_HASH=%q\nexport NTFY_MALEK_TOKEN=%q\n" "$h" "$t" >> /zpool/secrets/ntfy.sh'

./run/pve-ssh 'grep -ho "^export [A-Z_]*MALEK[A-Z_]*" /zpool/secrets/malek.sh /zpool/secrets/ntfy.sh; stat -c "%a %n" /zpool/secrets/malek.sh /zpool/secrets/ntfy.sh'
# export MALEK_FORGE_TOKEN
# export NTFY_MALEK_PASSWORD_HASH
# export NTFY_MALEK_TOKEN
# 644 /zpool/secrets/malek.sh
# 644 /zpool/secrets/ntfy.sh
```

Run each command once: a second run of the first replaces the token, and of the second adds the ntfy pair again. To rotate the ntfy token, delete both lines with `sed -i '/^export NTFY_MALEK_/d' /zpool/secrets/ntfy.sh`, run the command again, and converge 202 and then 221.

## 4. Apply

One at a time, waiting for each to finish. `tf_action` matters: the default is `plan`, which goes green and changes nothing. ntfy comes before 221, so that the first failure can alert.

```bash
gh workflow run _lxc.yml --ref main -f vmid="202 - ntfy" -f tf_action=apply
gh workflow run _lxc.yml --ref main -f vmid="221 - malek" -f tf_action=apply
gh workflow run _lxc.yml --ref main -f vmid="210 - prometheus" -f tf_action=apply   # scrape job
gh run list --workflow _dns.yml --limit 1                                           # applied by the merge
gh run list --workflow _pve.yml --limit 1                                           # applied by the merge: the daily snapshots
```

## 5. Confirm it

Start the first run by hand. It downloads Grype's data and every container image, so it can take a long time:

```bash
./run/host-ssh 221 'systemctl start --no-block malek.service'
./run/host-ssh 221 'systemctl status malek.service --no-pager; journalctl -u malek -n 20 --no-pager'
./run/host-ssh 221 'malek-report counts; malek-report | head -40'
```

The guest reads the inventory and cannot write to it:

```bash
./run/host-ssh 221 'ls /mnt/inventory | tail -1; touch /mnt/inventory/x'
# inventory-<today>T073048Z.json
# touch: cannot touch '/mnt/inventory/x': Read-only file system
```

An alert arrives, and the token can do nothing else:

```bash
./run/host-ssh 221 "host-alert 'Test' 'malek can alert'"
./run/host-ssh 221 '. /etc/malek/ntfy.sh
  for t in homelab-alerts mc-notify; do
    printf "read %s: " $t; printf "user = \"%s\"\n" "$NTFY_CREDS" | curl -s -K - -o /dev/null -w "%{http_code}\n" "http://10.20.1.202/$t/json?poll=1"
  done
  printf "write mc-notify: "; printf "user = \"%s\"\n" "$NTFY_CREDS" | curl -s -K - -o /dev/null -w "%{http_code}\n" -d x http://10.20.1.202/mc-notify'
# read homelab-alerts: 403
# read mc-notify: 403
# write mc-notify: 403
```

## Going back to an older release

A new malek upgrades the database when it first opens it, and an older one refuses the result. So going back needs the database from before the upgrade as well as the old pins. The snapshots are taken after midnight UTC, before the day's run. Stop the timer, keep the current file, copy the old one back, then converge with the old pins:

```bash
./run/host-ssh 221 'systemctl stop malek.timer malek.service'
./run/pve-ssh 'zfs list -t snapshot -o name,creation -s creation -r zpool/malek'
./run/pve-ssh 'cd /zpool/malek && mv malek.db malek.db.newer && rm -f malek.db-journal && cp -p .zfs/snapshot/<snapshot>/malek.db .'
gh workflow run _lxc.yml --ref main -f vmid="221 - malek" -f tf_action=apply        # also starts the timer again
```

If the snapshot also holds a `malek.db-journal`, copy it as well: it was taken during a write, and SQLite needs the journal to undo it. Days matched since the snapshot are lost.
