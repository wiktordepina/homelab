variable "hostname" {
  type = string
}

variable "ip_address" {
  type = string
}

variable "cpu_core_count" {
  type    = number
  default = 4
}

variable "network_bridge" {
  type    = string
  default = "vmbr1"
}

variable "memory" {
  type    = number
  default = 2048
}

variable "swap" {
  type    = number
  default = 512
}

variable "nameserver" {
  type    = string
  default = "10.20.0.1"
}

variable "gateway" {
  type    = string
  default = "10.20.0.1"
}

variable "start_on_boot" {
  type    = bool
  default = false
}

variable "storage" {
  type    = string
  default = "local-zpool"
}

variable "rootfs_size" {
  type    = string
  default = "20G"
}

variable "enable_keyctl" {
  type    = bool
  default = true
}

variable "enable_nesting" {
  type    = bool
  default = true
}

variable "ssh_public_keys" {
  type    = string
  default = ""
}

variable "start_after_creation" {
  type    = bool
  default = false
}

variable "unprivileged" {
  type    = bool
  default = true
}

variable "vmid" {
  type = number

  validation {
    condition     = var.vmid > 0 && var.vmid < 1000000
    error_message = "vmid must be between 1 and 999999, the range the derived MAC can encode."
  }
}

# A rebuilt container must keep its MAC, or the router's stale ARP entry
# blackholes routed traffic to it. Upper case only: PVE stores MACs that way,
# so a lower-case value would plan a change on every run.
variable "hwaddr" {
  type    = string
  default = null

  validation {
    condition     = var.hwaddr == null || can(regex("^([0-9A-F]{2}:){5}[0-9A-F]{2}$", var.hwaddr))
    error_message = "hwaddr must be an upper-case MAC address, e.g. \"BC:24:11:DF:74:70\"."
  }
}

variable "ostemplate" {
  type    = string
  default = "local:vztmpl/debian-12-standard_12.2-1_amd64.tar.zst"
}

variable "mount_points" {
  type = list(object({
    key     = number
    storage = string
    mp      = string
    size    = string
  }))
  default = []
}

variable "extra_networks" {
  type = list(object({
    bridge = string
    tag    = optional(number)
    ip     = optional(string, "manual")
    gw     = optional(string)
    hwaddr = optional(string)
  }))
  default = []

  validation {
    condition = alltrue([
      for n in var.extra_networks : n.hwaddr == null || can(regex("^([0-9A-F]{2}:){5}[0-9A-F]{2}$", n.hwaddr))
    ])
    error_message = "Each extra_networks hwaddr must be an upper-case MAC address, e.g. \"BC:24:11:DF:74:70\"."
  }
}
