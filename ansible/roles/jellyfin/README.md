# jellyfin

Jellyfin media server role.

## Description

This role installs Jellyfin, a free media server for streaming movies, TV shows, and music, from pinned upstream `.deb` packages. Libraries and transcoding are configured in Jellyfin's dashboard, not by the role.

## Tasks

- Creates the `jellyfin` system user and group, hands any file under `/var/lib/jellyfin` or `/etc/jellyfin` not owned by `jellyfin` back to `jellyfin:jellyfin`, and keeps both directories at `0750`. This runs before the packages install, so data restored as root is fixed before an upgrade's first start
- Installs `jellyfin-ffmpeg`, `jellyfin-server` and `jellyfin-web`
- Enables and starts the `jellyfin` service

## Upgrades

Bump the three package URLs in `vars/main.yml` together. The server package restarts the service itself on upgrade, so the role's handler only makes sure it is running and never restarts it mid-migration. For a major version, follow [the upgrade runbook](../../../docs/runbooks/upgrade-jellyfin.md).

## Requirements

- Debian-based OS
- Media storage mounted
- For hardware transcoding: the GPU device nodes passed through to the container, and userspace drivers that match the host's kernel module

## Variables

Refer to `vars/main.yml` for the package URLs.

## Dependencies

- `base`
- `gpu_drivers`, optionally, for hardware transcoding. It only works when the host's NVIDIA module is loaded and the container's userspace drivers are the same upstream driver version, which in practice means the same Debian release as the host. The host's DKMS build may be a newer Debian revision of that version; see the `gpu_drivers` README.

## Example Usage

```yaml
terraform:
  vmid: 204
  hostname: jellyfin
  unprivileged: false  # Required for GPU access

pve_extra:
  - mp0: /zpool/share/movies,mp=/mnt/movies,backup=0
  - mp1: /zpool/share/shows,mp=/mnt/shows,backup=0
  # GPU device passthrough: see the gpu_drivers README

ansible:
  roles:
    - base
    - gpu_drivers
    - jellyfin
```

For hardware transcoding, pass the GPU nodes through as the `gpu_drivers` README describes, then select NVIDIA NVENC under Dashboard -> Playback -> Transcoding. The `jellyfin` user reaches the nodes through the `video` group, which the package adds it to.

## Ports

- `8096` - Jellyfin web UI (HTTP)

## Handlers

- `Start Jellyfin`: makes sure the service is running; never restarts it

## Notes

- Container must be privileged (`unprivileged: false`) for GPU access
- Media directories are mounted from the ZFS pool
