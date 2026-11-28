# jellyfin

Jellyfin media server role.

## Description

This role installs Jellyfin, a free media server for streaming movies, TV shows, and music, from pinned upstream `.deb` packages. Libraries and transcoding are configured in Jellyfin's dashboard, not by the role.

## Tasks

- Creates the `jellyfin` system user and group, and hands any file under `/var/lib/jellyfin` not owned by `jellyfin` back to `jellyfin:jellyfin`
- Installs `jellyfin-ffmpeg`, `jellyfin-server` and `jellyfin-web`
- Enables and starts the `jellyfin` service

## Upgrades

Before installing anything, the role hands any file under `/var/lib/jellyfin` not owned by `jellyfin` back to `jellyfin:jellyfin`, creating the user first if the data was restored before the package was installed. Bump the three package URLs in `vars/main.yml` together. The server package restarts the service itself on upgrade, so the role's handler only makes sure it is running and never restarts it mid-migration. For a major version, follow [the upgrade runbook](../../../docs/runbooks/upgrade-jellyfin.md).

## Requirements

- Debian-based OS
- Media storage mounted
- For hardware transcoding: the GPU device nodes passed through to the container, and userspace drivers that match the host's kernel module

## Variables

Refer to `vars/main.yml` for the package URLs.

## Dependencies

- `base`
- `gpu_drivers`, optionally, for hardware transcoding. It only works when the container's driver version matches the host's, which is why 204 leaves it out for now (see `config/lxc/204.yaml`).

## Example Usage

```yaml
terraform:
  vmid: 204
  hostname: jellyfin
  unprivileged: false  # Required for GPU access

pve_extra:
  - mp0: /zpool/share/movies,mp=/mnt/movies,backup=0
  - mp1: /zpool/share/shows,mp=/mnt/shows,backup=0
  # GPU passthrough entries
  - lxc.cgroup2.devices.allow: c 195:* rwm
  - lxc.mount.entry: /dev/nvidia0 dev/nvidia0 none bind,optional,create=file

ansible:
  roles:
    - base
    - jellyfin
```

## Ports

- `8096` - Jellyfin web UI (HTTP)

## Handlers

- `Start Jellyfin`: makes sure the service is running; never restarts it

## Notes

- Container must be privileged (`unprivileged: false`) for GPU access
- Media directories are mounted from the ZFS pool
