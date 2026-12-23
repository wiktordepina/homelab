# Arr stack: post-deploy setup

## What the service is

Prowlarr, Sonarr, Radarr, SABnzbd and qBittorrent run as the `arrs` stack on LXC 205, from `config/docker/arrs/`. The compose file declares the containers, volumes and network. The settings that make them download anything are set in each app's UI and kept in its Docker volume, so a 205 rebuilt with fresh volumes starts seven healthy containers that do nothing.

| App | URL | Address the other apps use |
|---|---|---|
| Prowlarr | `https://prowlarr.homelab.matagoth.com` | `localhost:9696` |
| Sonarr | `https://sonarr.homelab.matagoth.com` | `localhost:8989` |
| Radarr | `https://radarr.homelab.matagoth.com` | `localhost:7878` |
| qBittorrent | `https://qbittorrent.homelab.matagoth.com` | `localhost:8888` |
| SABnzbd | `https://sabnzbd.homelab.matagoth.com` | `10.5.0.5:8080` |
| FlareSolverr | none | `localhost:8191` |

All but SABnzbd share gluetun's network, so they reach each other on `localhost` and leave through the VPN. SABnzbd is outside it, on the stack's own network, and connects to the usenet server directly over TLS.

```mermaid
flowchart LR
    P["Prowlarr"] -- "pushes indexers" --> S["Sonarr"]
    P -- "pushes indexers" --> R["Radarr"]
    P -. "tagged indexers" .-> F["FlareSolverr"]
    S -- "category tv" --> SAB["SABnzbd"]
    R -- "category movies" --> SAB
    S -- "category tv-sonarr" --> Q["qBittorrent"]
    R -- "category radarr" --> Q
```

## Before you start

- **Restore instead, if you can.** Prowlarr, Sonarr and Radarr write a weekly backup to `Backups/scheduled/` in their own volume, and restore it under **System -> Backup**. A restore replaces steps 3 to 5. The backups sit on 205's own disk, so copy them off before destroying the container:

  ```bash
  ./run/host-ssh 205 'cd /var/lib/docker/volumes && tar -cf - arrs_*_data/_data/Backups/scheduled' > arrs-backups.tar
  ```

  They hold API keys and passwords. Keep the file out of the repository.

- **Accounts.** The usenet provider and the usenet indexers are paid subscriptions, each with its own renewal date. When one lapses, usenet downloads stop without an error anywhere in the homelab. The logins are not recorded here.
- **The VPN credentials** are the `VPN_ENDPOINT_*` and `WIREGUARD_*` values in the secrets store. gluetun has to be healthy first, because every app but SABnzbd uses its network.
- **Folder permissions.** The apps run as user `1000` in an unprivileged container, which owns nothing on the host. The folders under `/zpool/share` that they write to (`downloads`, `incomplete`, `movies`, `shows`) must be mode `0777`.

## 1. SABnzbd

- **Server:** the usenet provider's address, port `563`, SSL on, 8 connections.
- **Folders:** temporary `/incomplete-downloads`, completed `/downloads`.
- **Categories:** `tv`, `movies` and `prowlarr`. The names have to match what the other apps send (steps 3 and 4).
- **Unwanted extensions:** `exe, scr, lnk, bat, cmd, com, msi, pif, vbs, js, jse, wsf, hta, cpl, ps1, jar, apk`, with the action set to fail the job. Sonarr and Radarr then block that release and look for another. Without it, fake releases that carry malware count as finished downloads.

Copy the API key from **Config -> General** for steps 3 and 4.

## 2. qBittorrent

- **Login:** the first start prints a temporary password for `admin`. Set a permanent one straight away, since the other apps log in with it:

  ```bash
  ./run/host-ssh 205 'docker logs qbittorrent 2>&1 | grep -i "temporary password"'
  ```

- **Default save path:** `/downloads`. The seeding ratio limit is `1.5`.
- **Categories:** `tv-sonarr`, `radarr` and `prowlarr`, each with an empty save path.

## 3. Sonarr and Radarr

| Setting | Sonarr | Radarr |
|---|---|---|
| Root folder | `/tv/` | `/movies/` |
| SABnzbd (`10.5.0.5`, port `8080`) category | `tv` | `movies` |
| qBittorrent (`localhost`, port `8888`) category | `tv-sonarr` | `radarr` |
| Delay profile | Prefer usenet, no delay | Prefer usenet, no delay |
| Authentication | Required, except for local addresses | Required, except for local addresses |

Do not add indexers here. Prowlarr pushes them in step 4. Copy each app's API key from **Settings -> General**.

## 4. Prowlarr

- **Settings -> Indexers:** add FlareSolverr as a proxy at `http://localhost:8191/` with the tag `flaresolverr`. Only indexers with the same tag use it.
- **Indexers:** add the indexers. Give the tag to those behind a browser check.
- **Settings -> Download Clients:** SABnzbd and qBittorrent as in step 3, both with the category `prowlarr`. They are used for downloads started from Prowlarr's own search.
- **Settings -> Apps:** add both, with full sync:

  | App | Prowlarr server | App server |
  |---|---|---|
  | Sonarr | `http://localhost:9696` | `http://localhost:8989` |
  | Radarr | `http://localhost:9696` | `http://localhost:7878` |

## 5. Confirm it

Ask each app for its own health report. It tests the download clients and the indexers, and the API key never leaves the container:

```bash
./run/host-ssh 205 'bash -s' <<'EOF'
for a in "prowlarr 9696 v1" "sonarr 8989 v3" "radarr 7878 v3"; do
  set -- $a
  echo "== $1"
  docker exec "$1" sh -c 'curl -s -H "X-Api-Key: $(sed -n "s/.*<ApiKey>\(.*\)<\/ApiKey>.*/\1/p" /config/config.xml)" "localhost:$0/api/$1/health"' "$2" "$3" \
    | grep -oE '"message": ?"[^"]*"'
done
EOF
```

`Allowed Hosts is not configured` is expected. A download client that cannot be reached, or `No indexers available`, is not.

Check that the apps leave through the VPN and not the home connection:

```bash
./run/host-ssh 205 'a=$(docker exec gluetun wget -qO- https://ipinfo.io/ip); b=$(wget -qO- https://ipinfo.io/ip); [ -n "$a" ] && [ -n "$b" ] && [ "$a" != "$b" ] && echo "VPN in use" || echo "NOT on the VPN"'
# VPN in use
```

Then search for something in Sonarr or Radarr and follow it through to an import. That is the only test of the category names, which fail silently: the download finishes, and the app that asked for it never picks it up.

The settings here are an *automation candidate*: every app has an API that a role could drive.
