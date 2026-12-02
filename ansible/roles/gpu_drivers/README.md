# gpu_drivers

NVIDIA proprietary driver installation via Debian's non-free repo, using the Tesla 535 LTSB packages.

## Description

Installs the NVIDIA driver in one of two modes, auto-selected by host type:

- **Bare metal (PVE host)** — kernel headers for every installed kernel of the running series, the `nvidia-tesla-535-driver` metapackage (pulls userspace + persistence daemon), and `nvidia-tesla-535-kernel-dkms` (the DKMS-built kernel module), a single sid build fetched from snapshot.debian.org (see below). The role fails before `modprobe` if DKMS has not built the module for every installed kernel of the running series. It then sets up the boot chain that creates the device nodes (see *Boot chain on the host*).
- **LXC** — userspace only: `nvidia-tesla-535-smi`, `libnvidia-tesla-535-encode1` (NVENC), `libnvidia-tesla-535-nvcuvid1` (NVDEC). The kernel module is supplied by the host; the container gets the `/dev/nvidia*` device nodes passed through via its `pve_extra` section.

Host module and LXC userspace must be the same upstream driver version (535.274.02 today); a mismatch breaks `nvidia-smi`, NVENC, and CUDA workloads. The Debian revision may differ, so the host's sid DKMS build works with trixie userspace in the container.

## Boot chain on the host

The NVIDIA module does not create its own device nodes, and `devN` passthrough refuses to start a container whose node is missing. On the host the role sets up this chain:

```
systemd-modules-load         /etc/modules-load.d/gpu_drivers.conf: nvidia, nvidia_uvm
        |
nvidia-device-nodes.service  oneshot: nvidia-smi -L (nvidia0, nvidiactl)
        |                             nvidia-modprobe -c0 -u (nvidia-uvm, nvidia-uvm-tools)
        |                    fails if nvidia0, nvidiactl or nvidia-uvm is missing
        +--> nvidia-persistenced.service  (drop-in: Wants/After the node unit)
        +--> pve-guests.service           (starts GPU containers)
```

`nvidia` also loads through the driver packages' `nvidia-drm` entry in `/etc/modules-load.d/nvidia.conf`, an alternative the packages own; `nvidia_uvm` has nothing else loading it at boot. Nodes are created with the driver's default mode, 0666; each container sets its own mode through its `devN` entries.

If the boot kernel has no built module, `nvidia-device-nodes` and `nvidia-persistenced` fail, nothing retries them, and GPU containers do not start. Each failure sends an alert to `homelab-alerts` on ntfy, through the `host_alerts` role (see *Alerts*). Recover by fixing the module and converging PVE: the role starts both units after its `modprobe` task. The converge does not restart the containers `pve-guests` failed to start; start each one again, for example `./run/pve-ssh pct start 204`. To check the chain:

```bash
./run/pve-ssh 'systemctl --no-pager status nvidia-device-nodes nvidia-persistenced; nvidia-smi -q | grep -E "Persistence Mode|Performance State"'
./run/pve-ssh 'journalctl -b --no-pager -o short-monotonic -u nvidia-device-nodes -u pve-guests | head'
```

A healthy idle GPU shows persistence mode Enabled and state P8. Without the persistence daemon it stays in P0 at about 20 W with the fan near full.

If the module is reloaded while the host runs, recreate the nodes with `./run/pve-ssh systemctl restart nvidia-device-nodes`; a converge does this when its `modprobe` task loads a module.

## Alerts

Two alerts cover a missing module. Both post through `host-alert`, from the `host_alerts` role, which must run before this role on the host.

- **At boot:** `config/pve/playbook.yaml` lists `nvidia-device-nodes.service` and `nvidia-persistenced.service` in `host_alerts_units`, so each sends an alert when it fails. A missing module fails both, giving two alerts.
- **Before the reboot:** `/etc/apt/apt.conf.d/80gpu-drivers-module-check` runs `/usr/local/sbin/gpu-drivers-module-check` after every dpkg transaction.
  - It alerts for each installed kernel (`/boot/vmlinuz-*-pve`) that DKMS has no installed module for. The newest kernel, which GRUB boots next, alerts at high priority and is named as such. Fallback kernels alert at default priority, so they don't drown it out.
  - The alert starts as a transient unit, so apt neither waits for ntfy nor fails because of the check.
  - It repeats on every apt run until the module is built.
  - The converge runs the same check once more, which covers kernels outside the running series.

This role's own apt tasks set `GPU_DRIVERS_SKIP_MODULE_CHECK=1`, which turns the hook off. Those tasks install headers before a later task builds the module for them, so without the flag a converge would report kernels that it is about to fix. The role's own DKMS check still fails the converge if a series kernel is left without a module.

To run the check by hand, for all installed kernels or for named ones:

```bash
./run/pve-ssh gpu-drivers-module-check
./run/pve-ssh gpu-drivers-module-check 7.0.14-31-pve
```

## Why Tesla 535 specifically

Tesla 535 is NVIDIA's **Long-Term Support Branch (LTSB)**. It is the only branch that:

- Still supports older GPU generations the homelab uses (Pascal P-series Quadro, GTX 10xx).
- Is packaged by Debian at all: NVIDIA's 580 branch, Pascal's last, is not.

The other available options were ruled out:
- Debian non-free's standard `nvidia-driver` (550.x in trixie) fails to build against kernel 6.17 — the DRM API changed.
- NVIDIA's CUDA apt repo for `debian13` only ships branches 590+, which dropped Pascal support.
- NVIDIA's CUDA apt repo for `debian12` ships 580 (which would work) but its signing key uses SHA1 self-certification, which Debian's apt rejects since policy tightened in early 2026.

535 LTSB has had no security support from NVIDIA since June 2026. Exposure is limited to what can open `/dev/nvidia*`: root on PVE and privileged GPU containers. Revisit this choice when the GPU is replaced.

## Why the DKMS package comes from sid

Trixie's `nvidia-tesla-535-kernel-dkms` (535.274.02-1~deb13u1) does not build against PVE's 7.0 kernel series. Sid's 535.274.02-3 backports the upstream fixes for Linux 7.0 and 7.2 (Debian bug #1136778), keeps the same upstream version, and depends only on packages trixie already provides. It also `Provides: nvidia-tesla-535-kernel-535.274.02`, which trixie's `nvidia-tesla-535-driver` accepts.

The role downloads that one `.deb` from a fixed `snapshot.debian.org` timestamp, checks it against the SHA-256 in `vars/main.yaml` (taken from that snapshot's signed package index), and installs it before `nvidia-tesla-535-driver`. There is no sid apt source, so nothing else can come from sid, and the snapshot keeps the exact build downloadable after sid moves on. A later trixie build with a higher version replaces it through normal upgrades. To see which build is installed:

```bash
./run/pve-ssh dpkg-query -W nvidia-tesla-535-kernel-dkms
```

Drop the download and install tasks and their variables once trixie ships a build that compiles against the running kernel series:

```bash
curl -s "https://api.ftp-master.debian.org/madison?package=nvidia-graphics-drivers-tesla-535&text=on"
```

Installing a different DKMS build rebuilds the `nvidia-tesla-535/535.274.02` module for **every** kernel with headers, so a failed build leaves no working module on any kernel. To roll back, comment `gpu_drivers` out of `config/pve/playbook.yaml` and reinstall trixie's build:

```bash
./run/pve-ssh apt-get install -y --allow-downgrades nvidia-tesla-535-kernel-dkms=535.274.02-1~deb13u1
```

## Helper packages on other versions

On the host, several `nvidia-*` packages carry versions from other driver branches: `nvidia-persistenced`, `nvidia-modprobe`, `nvidia-egl-common`, `nvidia-vulkan-common`, `nvidia-suspend-common`, `nvidia-support`, `nvidia-kernel-common` and `nvidia-installer-cleanup`. They are not leftovers. Debian builds them from their own source packages, versioned independently of the driver branch, and the `tesla-535` packages depend on or recommend each of them at whatever version trixie ships. `nvidia-persistenced` shows as manually installed because this role installs it.

Leftovers from older stacks show as `rc` or `ic` in `dpkg -l '*nvidia*'` (configuration only), or as files in `/etc/modprobe.d/` that `dpkg -S` cannot attribute. Purge the former; check the latter against the package-owned files before removing them, and run `update-initramfs -u -k all` afterwards, since the initramfs carries a copy of `/etc/modprobe.d/`.

## Variables

- `gpu_drivers_install_kernel_module` — whether to install the kernel module and headers. Defaults to `true` on bare metal, `false` inside an LXC. Override only when you need to force one mode.

## Dependencies

- `base`
- `host_alerts`, on the host only: it provides `host-alert`, which the module check uses. List it before this role; the converge fails if `host-alert` is missing.

## Example usage

On the PVE host (`config/pve/playbook.yaml`):

```yaml
- name: PVE Extras
  hosts: 192.168.200.100
  roles:
    - role: host_alerts
      vars:
        host_alerts_units:
          - nvidia-device-nodes.service
          - nvidia-persistenced.service
    - gpu_drivers
```

In an LXC that needs GPU access (`config/lxc/<vmid>.yaml`):

```yaml
terraform:
  unprivileged: false  # required for device passthrough

pve_extra:
  - dev0: /dev/nvidia0,gid=44,mode=0660
  - dev1: /dev/nvidiactl,gid=44,mode=0660
  - dev2: /dev/nvidia-uvm,gid=44,mode=0660

ansible:
  roles:
    - base
    - gpu_drivers
    - jellyfin
```

### Device passthrough

Use PVE's `devN` entries, not raw `lxc.cgroup2.devices.allow` + `lxc.mount.entry` lines:

- PVE grants the cgroup permission from the node's actual major:minor when the container starts. `nvidia-uvm` and `nvidia-caps` get dynamic majors, which change between driver and kernel versions, so hard-coded allow lines go stale silently.
- PVE creates the nodes `0660 root:root` unless the entry says otherwise; the host node's mode does not carry over. `gid=44` (`video`) lets a service user in that group, such as `jellyfin`, open them.
- A node missing on the host makes the container fail to start, rather than starting with an empty placeholder file as an `optional` bind mount does. The host must have created the nodes before PVE starts the container at boot; see *Boot chain on the host*.

`nvidia-caps` is only needed for MIG, which these GPUs do not support, and `nvidia-uvm-tools` only for profiling; NVENC and NVDEC need neither.

Check inside the container:

```bash
./run/host-ssh <vmid> 'ls -l /dev/nvidia*; nvidia-smi -L'
```

Expect `crw-rw---- 1 root video` for each node and the GPU listed.

## Notes

- The role tracks the running kernel by *series* (`7.0`): it installs the series headers metapackage and the exact headers for each installed kernel of that series, so DKMS builds for whichever one boots next. Series jumps (e.g. 7.0 → 7.2) are not pulled; when PVE boots a new series, converge again and check the module builds against it.
- Exact-version headers are installed explicitly, so apt never autoremoves them; prune them along with old kernels, following the [prune runbook](../../../docs/runbooks/prune-pve-kernels.md).
- `nvidia-container-toolkit` (separate role) is only needed inside LXCs that run Docker workloads with GPU access. It is not used by Jellyfin (native install).
