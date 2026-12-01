# gpu_drivers

NVIDIA proprietary driver installation via Debian's non-free repo, using the Tesla 535 LTSB packages.

## Description

Installs the NVIDIA driver in one of two modes, auto-selected by host type:

- **Bare metal (PVE host)** — kernel headers for every installed kernel of the running series, the `nvidia-tesla-535-driver` metapackage (pulls userspace + persistence daemon), and `nvidia-tesla-535-kernel-dkms` (the DKMS-built kernel module), a single sid build fetched from snapshot.debian.org (see below). The role fails before `modprobe` if DKMS has not built the module for every installed kernel of the running series.
- **LXC** — userspace only: `nvidia-tesla-535-smi`, `libnvidia-tesla-535-encode1` (NVENC), `libnvidia-tesla-535-nvcuvid1` (NVDEC). The kernel module is supplied by the host; the container gets the `/dev/nvidia*` device nodes passed through via its `pve_extra` section.

Host module and LXC userspace must be the same upstream driver version (535.274.02 today); a mismatch breaks `nvidia-smi`, NVENC, and CUDA workloads. The Debian revision may differ, so the host's sid DKMS build works with trixie userspace in the container.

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

## Variables

- `gpu_drivers_install_kernel_module` — whether to install the kernel module and headers. Defaults to `true` on bare metal, `false` inside an LXC. Override only when you need to force one mode.

## Dependencies

- `base`

## Example usage

On the PVE host (`config/pve/playbook.yaml`):

```yaml
- name: PVE Extras
  hosts: 192.168.200.100
  roles:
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
- A node missing on the host makes the container fail to start, rather than starting with an empty placeholder file as an `optional` bind mount does. The host must have created the nodes before PVE starts the container at boot. On PVE that relies on `nvidia` and `nvidia_uvm` in `/etc/modules` and a udev rule in `/etc/udev/rules.d/70-nvidia.rules` that runs `nvidia-modprobe -c0 -u` to create `/dev/nvidia-uvm`; this role manages neither.

`nvidia-caps` is only needed for MIG, which these GPUs do not support, and `nvidia-uvm-tools` only for profiling; NVENC and NVDEC need neither.

Check inside the container:

```bash
./run/host-ssh <vmid> 'ls -l /dev/nvidia*; nvidia-smi -L'
```

Expect `crw-rw---- 1 root video` for each node and the GPU listed.

## Notes

- The role tracks the running kernel by *series* (`7.0`): it installs the series headers metapackage and the exact headers for each installed kernel of that series, so DKMS builds for whichever one boots next. Series jumps (e.g. 7.0 → 7.2) are not pulled; when PVE boots a new series, converge again and check the module builds against it.
- Exact-version headers are installed explicitly, so apt never autoremoves them; prune them along with old kernels.
- `nvidia-container-toolkit` (separate role) is only needed inside LXCs that run Docker workloads with GPU access. It is not used by Jellyfin (native install).
