# Upgrade Jellyfin across a major version

A patch bump of Jellyfin is an ordinary converge: change the URLs, apply, done. A major version (10.x to 12.x, for example) can carry one-way database migrations that run on the first start, take several minutes, and must not be interrupted. Once they have run, the only way back is a restore. This runbook wraps the converge in the steps that make that safe.

Jellyfin runs on LXC 204. The role installs three packages from URLs pinned in `ansible/roles/jellyfin/vars/main.yml`: `jellyfin-ffmpeg<N>`, `jellyfin-server` and `jellyfin-web`.

## 1. Read the release notes

Read the notes for the target release and every major release in between, on [the Jellyfin releases page](https://github.com/jellyfin/jellyfin/releases). Look for:

- the supported direct upgrade path (some majors require an intermediate release first);
- the FFmpeg major the release needs, which decides the `jellyfin-ffmpeg<N>` package;
- plugin and username requirements;
- steps required after the upgrade, such as a full library scan.

## 2. Bump the pinned packages

Edit the three URLs in `ansible/roles/jellyfin/vars/main.yml` together. Check that each one resolves before committing; Jellyfin removes old builds, so a URL that worked once can 404 later:

```bash
for u in $(grep -o 'https://[^ ]*' ansible/roles/jellyfin/vars/main.yml); do
  curl -sIL -o /dev/null -w "%{http_code} $u\n" "$u"
done
```

Every line should start with `200`. Merge through a PR as usual.

## 3. Pre-flight on 204

Run these before the converge. Each one is read-only or reversible.

Check that no two usernames differ only by case (Jellyfin 12 rejects them):

```bash
./run/host-ssh 204 'python3 -c "import sqlite3; c = sqlite3.connect(\"file:/var/lib/jellyfin/data/jellyfin.db?mode=ro\", uri=True); print(c.execute(\"select lower(Username), count(*) from Users group by lower(Username) having count(*) > 1\").fetchall())"'
```

Expected output: `[]`. Anything else names a clash to rename in the dashboard first.

List the installed plugins, so you know what to reinstall afterwards:

```bash
./run/host-ssh 204 ls /var/lib/jellyfin/plugins
```

## 4. Back up and remove plugins

Stop the service, then take a full backup of the data and config directories. The backup stays on 204's root disk, which has plenty of room:

```bash
./run/host-ssh 204 systemctl stop jellyfin
./run/host-ssh 204 'tar -C / -czf /root/jellyfin-backup-$(date +%F).tar.gz var/lib/jellyfin etc/jellyfin && ls -lh /root/jellyfin-backup-*.tar.gz'
```

Move every installed plugin aside. `configurations/` stays where it is, so each plugin picks its settings back up when it is reinstalled:

```bash
./run/host-ssh 204 'd=/root/jellyfin-plugins-$(date +%F); mkdir -p "$d" && find /var/lib/jellyfin/plugins -mindepth 1 -maxdepth 1 -type d ! -name configurations -exec mv -t "$d" {} + && ls /var/lib/jellyfin/plugins "$d"'
```

Leave the service stopped. The server package's install script starts it.

## 5. Converge

Dispatch the LXC workflow for 204 from `main`:

```bash
last=$(gh run list --workflow=_lxc.yml --limit 1 --json databaseId -q '.[0].databaseId')
gh workflow run _lxc.yml --ref main -f vmid="204 - jellyfin" -f tf_action=apply
until run=$(gh run list --workflow=_lxc.yml --limit 1 --json databaseId -q '.[0].databaseId') && [ "$run" != "$last" ]; do sleep 2; done
gh run watch "$run" --exit-status
```

Before installing anything, the role hands any file under `/var/lib/jellyfin` or `/etc/jellyfin` not owned by `jellyfin` back to `jellyfin:jellyfin`, so the migrations can rewrite every file they need to. The role installs ffmpeg first, then the server, whose install script starts Jellyfin, and then the web client. Its handler only makes sure the service is running and never restarts it, so the converge cannot interrupt the migrations.

## 6. Let the migrations finish

Follow the log until the server reports it has started:

```bash
./run/host-ssh 204 journalctl -u jellyfin -f
# ... [INF] Startup complete 0:03:15.5245957
```

Do not restart the service while the migrations are running. When they are done, check the version:

```bash
./run/host-ssh 204 'dpkg-query -W jellyfin-server jellyfin-web "jellyfin-ffmpeg*"'
```

## 7. After the upgrade

- Sign in to https://jellyfin.homelab.matagoth.com with an existing account; users and settings should be intact.
- Run a full library scan: Dashboard -> Libraries -> Scan All Libraries. Some majors require it.
- Reinstall the plugins from step 3 through Dashboard -> Plugins -> Catalog, then restart Jellyfin from the dashboard once.
- Once you are happy, delete `/root/jellyfin-backup-*.tar.gz` and `/root/jellyfin-plugins-*` on 204.

## Rolling back

Migrations cannot be reversed in place. Restore the backup, then pin the previous release again:

```bash
./run/host-ssh 204 systemctl stop jellyfin
./run/host-ssh 204 'b=/root/jellyfin-backup-<date>.tar.gz; gzip -t "$b" && mv /var/lib/jellyfin /var/lib/jellyfin.failed && mv /etc/jellyfin /etc/jellyfin.failed && tar -C / -xzf "$b"'
```

The archive is tested first and the failed state is moved aside, so a mistyped date loses nothing. Delete the two `.failed` directories once the old version works.

Revert the URL bump in a PR, merge it and converge 204 again. If the old server version is lower than the one now installed, dpkg refuses the downgrade. Install the old packages by hand before the converge:

```bash
./run/host-ssh 204 'cd /tmp && curl -fLO <old-server-url> && curl -fLO <old-web-url> && apt-get install -y --allow-downgrades ./jellyfin-server_*.deb ./jellyfin-web_*.deb'
```

## Rebuilding 204 onto a new Debian release

204 has to run the same Debian release as the PVE host: the `gpu_drivers` role installs NVIDIA userspace libraries that must be the same upstream driver version as the host's kernel module, and in practice only the same release provides that. The host's DKMS build may be a newer Debian revision of that version; see the `gpu_drivers` README. Moving 204 to a new release means replacing the container from a new template and restoring Jellyfin's state onto it. Only `/var/lib/jellyfin` and `/etc/jellyfin` are carried over; the media are bind mounts from PVE and are untouched.

Changing `ostemplate` makes Terraform replace the container, and the LXC workflow applies without a pause. So the apply runs from the topic branch, only after the backups exist, and the PR merges straight after the checks below. While the PR is open, an apply of 204 from `main` would rebuild it on the old template.

### Prepare the branch

On a topic branch, set `ostemplate` in `config/lxc/204.yaml` to the new release's template (it must already be in PVE's `local:vztmpl`), and bump the three package URLs in `ansible/roles/jellyfin/vars/main.yml` to the builds for that release at the **same** Jellyfin version as 204 runs today. The restored database then needs no migration. Check the URLs as in step 2, and check the current version:

```bash
./run/host-ssh 204 dpkg-query -W jellyfin-server
```

204 passes the GPU through, and it will not start if PVE has no device nodes. Check the host first:

```bash
./run/pve-ssh 'nvidia-smi -L; ls /dev/nvidia0 /dev/nvidiactl /dev/nvidia-uvm'
```

Record a baseline to compare against after the restore:

```bash
./run/host-ssh 204 'python3 -c "import sqlite3; c = sqlite3.connect(\"file:/var/lib/jellyfin/data/jellyfin.db?mode=ro\", uri=True); print(c.execute(\"select count(*) from BaseItems\").fetchone(), c.execute(\"select Username from Users order by 1\").fetchall(), c.execute(\"select count(*) from UserData\").fetchone())"'
```

### Back up

Take a stop-mode dump of the whole container, and keep a copy of its Terraform state beside it. The dump restarts the container when it finishes, so it comes before the state tarball:

```bash
./run/pve-ssh 'mkdir -p /zpool/migrations/204 && vzdump 204 --mode stop --compress zstd --dumpdir /zpool/migrations/204 && cp /zpool/terraform/lxc-204.tfstate /zpool/migrations/204/ && ls -lh /zpool/migrations/204'
```

Stop Jellyfin and keep it stopped, then stream the state to PVE and compare checksums at both ends:

```bash
./run/host-ssh 204 'systemctl disable --now jellyfin'
./run/host-ssh 204 'tar -C / -czf /root/jellyfin-state.tar.gz --exclude=var/lib/jellyfin/transcodes var/lib/jellyfin etc/jellyfin && sha256sum /root/jellyfin-state.tar.gz'
./run/host-ssh 204 'cat /root/jellyfin-state.tar.gz' | ./run/pve-ssh 'cat > /zpool/migrations/204/jellyfin-state.tar.gz && sha256sum /zpool/migrations/204/jellyfin-state.tar.gz'
```

The two hashes must match.

### Replace the container

Push the branch and plan from it. `gh workflow run` returns before the run is registered, so wait for a run ID newer than the last one rather than watching whichever run is listed first:

```bash
last=$(gh run list --workflow=_lxc.yml --limit 1 --json databaseId -q '.[0].databaseId')
gh workflow run _lxc.yml --ref <branch> -f vmid="204 - jellyfin" -f tf_action=plan
until run=$(gh run list --workflow=_lxc.yml --limit 1 --json databaseId -q '.[0].databaseId') && [ "$run" != "$last" ]; do sleep 2; done
gh run watch "$run"
```

The plan must show `1 to add, 0 to change, 1 to destroy`, all on `proxmox_lxc.container`. Stop if it shows anything else. Then apply from the same branch:

```bash
last=$(gh run list --workflow=_lxc.yml --limit 1 --json databaseId -q '.[0].databaseId')
gh workflow run _lxc.yml --ref <branch> -f vmid="204 - jellyfin" -f tf_action=apply
until run=$(gh run list --workflow=_lxc.yml --limit 1 --json databaseId -q '.[0].databaseId') && [ "$run" != "$last" ]; do sleep 2; done
gh run watch "$run"
```

The new container keeps 204's MAC address, because `config/lxc/204.yaml` pins `hwaddr`. If the apply fails at `Wait until LXC 204 is back up` anyway, see *Reachable from the same subnet only* in [troubleshooting](troubleshooting.md).

The new container has a new SSH host key and does not trust the laptop yet:

```bash
ssh-keygen -R 10.20.1.204
./run/pve-ssh ssh-keygen -R 10.20.1.204
./run/host-key-push 204
```

### Restore

The converge installed and started a fresh Jellyfin, which has created an empty database and is showing its setup wizard. Replace its state with the backup:

```bash
./run/host-ssh 204 systemctl stop jellyfin
./run/host-ssh 204 'rm -rf /var/lib/jellyfin /etc/jellyfin'
./run/pve-ssh 'cat /zpool/migrations/204/jellyfin-state.tar.gz' | ./run/host-ssh 204 'tar -C / -xzf -'
```

Apply from the branch once more. Terraform has nothing to change; the role hands the restored files to `jellyfin`, sets the directory modes and starts the service.

### Check

- The baseline query above returns the same numbers.
- `./run/host-ssh 204 'grep VERSION= /etc/os-release; dpkg-query -W jellyfin-server'` shows the new release and the expected version.
- Signing in as an existing user works, and the plugins listed under Dashboard -> Plugins are loaded.
- A transcode (lower the bitrate on a client to force one) runs, and its `FFmpeg.Transcode-*.log` under `/var/log/jellyfin` shows `speed=` above `1x`. Use the hardware acceleration setting 204 had before the rebuild.
- `./run/host-ssh 204 nvidia-smi -L` lists the GPU, and the transcode above runs with NVIDIA NVENC selected under Dashboard -> Playback -> Transcoding.

Then merge the PR, and plan 204 from `main`; it must show no changes. Once you are happy, remove `/zpool/migrations/204` on PVE and `/root/jellyfin-state.tar.gz` on 204.

### Rolling back the rebuild

At any point after the apply, put the old container and its Terraform state back, then close the PR without merging:

```bash
./run/pve-ssh 'pct stop 204; pct restore 204 /zpool/migrations/204/vzdump-lxc-204-<timestamp>.tar.zst --force --storage local-zpool && cp /zpool/migrations/204/lxc-204.tfstate /zpool/terraform/lxc-204.tfstate && pct start 204'
```

`--storage` matters: without it the root disk is restored onto PVE's `local` storage. Clear the host keys and push the laptop key again, as above, and plan 204 from `main`; it must show no changes.
