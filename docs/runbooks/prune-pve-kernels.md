# Prune old PVE kernels

PVE keeps every kernel it has ever installed until someone removes it. Each kernel also has headers and an `nvidia-tesla-535` DKMS module, built by the `gpu_drivers` role, so a stale kernel costs disk in `/boot`, `/lib/modules` and `/usr/src`, one more GRUB entry, and one more module build on every DKMS upgrade.

This runbook removes old kernels by hand. Do it after a kernel update has been running for a while without trouble.

## Why apt does not prune them

Two things keep old kernels installed:

- **Proxmox's keep list.** `/etc/apt/apt.conf.d/76pveconf` lists the kernels `apt autoremove` must not remove. `kernel_keep_versions` in `/usr/share/proxmox-kernel-helper/scripts/functions` generates it, and the `proxmox-auto-removal` hooks in `/etc/kernel/postinst.d/` and `/etc/kernel/postrm.d/` rewrite it on every kernel install and removal. It keeps:
  - the running kernel;
  - the two newest kernels;
  - the two newest series metapackages (`proxmox-kernel-7.0`, ...);
  - the newest kernel of the older of those series;
  - anything pinned with `proxmox-boot-tool kernel pin`.

  The list is computed when a hook runs, so it can name a kernel that was running then but no longer is. Never edit it by hand: the next hook overwrites it.
- **Headers marked manual.** `gpu_drivers` installs `proxmox-headers-<series>` and the exact headers of each kernel in the running series as manually installed packages, so DKMS can build for whichever kernel boots next. apt never autoremoves a manual package. Old series metapackages (`proxmox-headers-6.17` after the move to 7.0) stay too.

So the prune is an explicit `apt-get purge` of the kernel, its headers, and any series metapackages left behind.

PVE boots through GRUB from `/boot`. `proxmox-boot-tool` manages no ESPs on this host (`proxmox-boot-tool status` fails with `/etc/kernel/proxmox-boot-uuids does not exist`), so it plays no part here.

## What to keep

- The running kernel.
- One fallback: normally the newest kernel before the running one.

Both must have a built module, or a boot into them brings up no GPU and no GPU containers.

## Survey

```bash
./run/pve-ssh 'uname -r; ls /boot/vmlinuz-*; dkms status'
./run/pve-ssh 'dpkg -l "proxmox-kernel-*" "proxmox-headers-*" | awk "/^[a-z][a-zA-Z] /{print \$1, \$2, \$3}"'
./run/pve-ssh 'apt-cache depends --installed proxmox-default-kernel | grep Depends'
```

The last line names the series metapackage `proxmox-default-kernel` depends on, for example `proxmox-kernel-7.0`.

Pick the kernels to remove. For each, the packages are:

- `proxmox-kernel-<version>-pve-signed`
- `proxmox-headers-<version>-pve`

Add `proxmox-kernel-<series>` and `proxmox-headers-<series>` for any **older** series that has no kernel left once the prune is done.

Lines in state `rc` are kernels already removed but with configuration left behind. Purge those too (below).

## Guards

- **Never purge the running kernel** (`uname -r`).
- **The running kernel must be the newest installed.** If a newer one is installed but not yet booted, reboot into it first and prune afterwards; otherwise "keep the running kernel and one fallback" picks the wrong pair.
- **Never purge the series metapackage `proxmox-default-kernel` depends on.** Purging it removes `proxmox-default-kernel`, and with it `proxmox-ve`.
- **Always dry-run first.** Abort if the dry run would remove anything beyond the packages you named, above all `proxmox-ve` or `proxmox-default-kernel`.

## Prune

Dry run, with the packages substituted:

```bash
./run/pve-ssh 'apt-get -s purge <packages> | grep -E "^(Purg|Remv)"'
```

Expect one `Purg` line per named package and nothing else.

> [!CAUTION]
> Stop if the dry run lists anything you did not name, above all `proxmox-ve` or `proxmox-default-kernel`. Never purge the kernel `uname -r` prints.

Then purge:

```bash
./run/pve-ssh 'DEBIAN_FRONTEND=noninteractive apt-get purge -y <packages>'
```

If something you needed went with it, put it back before rebooting:

```bash
./run/pve-ssh 'apt-get install -y proxmox-ve proxmox-kernel-<version>-pve-signed proxmox-headers-<version>-pve'
```

The kernel hooks remove each kernel's initramfs and DKMS module and regenerate the GRUB menu and `76pveconf`.

Then purge the configuration left by kernels removed earlier:

```bash
./run/pve-ssh 'dpkg -l "proxmox-kernel-*" "proxmox-headers-*" "pve-kernel-*" | awk "/^rc/{print \$2}"'
./run/pve-ssh 'dpkg -l "proxmox-kernel-*" "proxmox-headers-*" "pve-kernel-*" | awk "/^rc/{print \$2}" | xargs -r dpkg --purge'
```

## Check

```bash
./run/pve-ssh 'ls /boot/vmlinuz-*; ls /lib/modules; dkms status'
./run/pve-ssh 'grep -oE "with Linux [^ '"'"']+-pve" /boot/grub/grub.cfg | sort -u'
./run/pve-ssh gpu-drivers-module-check
./run/pve-ssh 'apt-get -s autoremove | grep -E "^Remv" || echo nothing to autoremove'
./run/pve-ssh 'dpkg-query -W -f "\${db:Status-Abbrev} \${Package} \${Version}\n" proxmox-ve proxmox-default-kernel'
# ii  proxmox-ve ...
# ii  proxmox-default-kernel ...
```

- `/boot`, `/lib/modules`, `dkms status` and the GRUB entries name only the kept kernels, each with the module `installed`.
- `gpu-drivers-module-check` prints nothing and sends no alert.
- autoremove has nothing to remove.
- `proxmox-ve` and `proxmox-default-kernel` are both still installed (`ii`).

Converge PVE (`gh workflow run _pve.yml --ref main`). `gpu_drivers` should report no changes: it only installs headers for kernels of the running series that are still installed.

The regenerated GRUB menu is only exercised at the next boot.
