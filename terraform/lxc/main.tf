locals {
  # Locally administered, so it cannot collide with the BC:24:11 MACs PVE
  # generates; the VMID's decimal digits stay readable in the address.
  # Mirrored in bootstrap/apply-runner.
  vmid_padded    = format("%06d", var.vmid)
  derived_hwaddr = format("02:00:00:%s:%s:%s", substr(local.vmid_padded, 0, 2), substr(local.vmid_padded, 2, 2), substr(local.vmid_padded, 4, 2))
}

resource "proxmox_lxc" "container" {
  target_node     = "pve"
  ostemplate      = var.ostemplate
  hostname        = var.hostname
  cores           = var.cpu_core_count
  memory          = var.memory
  nameserver      = var.nameserver
  onboot          = var.start_on_boot
  ssh_public_keys = var.ssh_public_keys
  start           = var.start_after_creation
  swap            = var.swap
  unprivileged    = var.unprivileged
  vmid            = var.vmid

  rootfs {
    storage = var.storage
    size    = var.rootfs_size
  }

  features {
    keyctl  = var.enable_keyctl
    nesting = var.enable_nesting
  }

  network {
    name   = "eth0"
    bridge = var.network_bridge
    ip     = var.ip_address
    gw     = var.gateway
    hwaddr = coalesce(var.hwaddr, local.derived_hwaddr)
  }

  dynamic "network" {
    for_each = { for i, n in var.extra_networks : i => n }
    content {
      name   = "eth${network.key + 1}"
      bridge = network.value.bridge
      tag    = network.value.tag
      ip     = network.value.ip
      gw     = network.value.gw
      hwaddr = network.value.hwaddr
    }
  }

  dynamic "mountpoint" {
    for_each = { for mp in var.mount_points : mp.key => mp }
    content {
      key     = mountpoint.key
      slot    = mountpoint.key
      storage = mountpoint.value.storage
      volume  = mountpoint.value.storage
      mp      = mountpoint.value.mp
      size    = mountpoint.value.size
    }
  }

  # No root password is set: access is by the seeded SSH keys and `pct enter`.
  # Containers created before this had one, and the provider marks `password`
  # ForceNew, so without this every existing container would be replaced.
  #
  # The description is the Proxmox note, which Ansible writes.
  lifecycle {
    ignore_changes = [password, description]
  }
}
