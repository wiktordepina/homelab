# unattended_upgrades

Installs Debian security updates between converges, and nothing else.

## Description

Guests get this role through `base`. The PVE host takes it on its own, because the rest of `base` (a full `apt upgrade` and autoremove) must not run unattended against Proxmox's kernels and packages.

## Tasks

- Installs `unattended-upgrades`.
- Writes `/etc/apt/apt.conf.d/51homelab-unattended-upgrades`, which clears the packaged origins list and allows only the Debian `-security` suite. The packaged list also allows the main archive's point releases; those arrive on a converge instead. On PVE the pattern also excludes every package from the Proxmox repositories, so kernels, QEMU and `pve-*` packages are never upgraded unattended.
- Sets `Unattended-Upgrade::Automatic-Reboot "false"`. A host that needs a reboot after a kernel or libc update waits for one.
- Writes `/etc/apt/apt.conf.d/20auto-upgrades` to run the daily list refresh and upgrade, and clean the archive cache weekly.
- Enables `apt-daily.timer` and `apt-daily-upgrade.timer`.

A package that takes a security update restarts its own service, so daemons such as sshd can restart between converges. A fix in a shared library such as OpenSSL or glibc lands on disk, but processes already running keep the old copy until something restarts them. The weekly patch-drift report lists those processes.

## Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `unattended_upgrades_apt_lock_timeout` | `900` | Seconds the install waits for the dpkg lock |

## Dependencies

None

## Example Usage

```yaml
- hosts: 192.168.200.100
  roles:
    - unattended_upgrades
```
