# Builds the Adhara Engine image for Google Cloud Marketplace.
#
#   cd marketplace/gcp
#   packer init .
#   packer build -var project_id=MY-PARTNER-PROJECT -var version=1.0.0 \
#     -var 'licenses=["projects/MY-PARTNER-PROJECT/global/licenses/adhara-engine"]' .
#
# `licenses` is the license URI Producer Portal shows for the product
# (Technical integration → Images). Google Cloud Marketplace bills and tracks
# VM usage through this license, so every listed image must carry it. Leave it
# empty only for test builds.
#
# Needs gcloud application-default credentials (or a service account) with
# Compute Instance Admin + Service Account User on the project. The source is the
# committed tree at HEAD (git archive): commit before building.

packer {
  required_plugins {
    googlecompute = {
      source  = "github.com/hashicorp/googlecompute"
      version = ">= 1.1.0"
    }
  }
}

variable "project_id" {
  type        = string
  description = "Partner project that hosts the Marketplace images"
}

variable "version" {
  type        = string
  description = "Product version (e.g. 1.0.0); dots become dashes in the image name"
}

variable "licenses" {
  type        = list(string)
  default     = []
  description = "Marketplace license URI(s) to attach to the image"
}

variable "arch" {
  type    = string
  default = "x86_64"
  validation {
    condition     = contains(["x86_64", "arm64"], var.arch)
    error_message = "The arch must be x86_64 or arm64."
  }
}

variable "zone" {
  type    = string
  default = "us-central1-a"
}

variable "machine_type" {
  type        = string
  default     = ""
  description = "Build VM; default e2-standard-2 (x86_64) / t2a-standard-2 (arm64)"
}

variable "disk_size" {
  type    = number
  default = 30
}

variable "install_storage_plugin" {
  type    = bool
  default = true
}

locals {
  timestamp    = formatdate("YYYYMMDDhhmm", timestamp())
  ubuntu_arch  = var.arch == "arm64" ? "arm64" : "amd64"
  machine_type = var.machine_type != "" ? var.machine_type : (var.arch == "arm64" ? "t2a-standard-2" : "e2-standard-2")
  version_slug = replace(var.version, ".", "-")
  src_tarball  = "${path.root}/build/adhara-src.tar.gz"
}

source "googlecompute" "adhara" {
  project_id              = var.project_id
  zone                    = var.zone
  machine_type            = local.machine_type
  source_image_family     = "ubuntu-2404-lts-${local.ubuntu_arch}"
  source_image_project_id = ["ubuntu-os-cloud"]
  ssh_username            = "packer"
  disk_size               = var.disk_size
  disk_type               = "pd-balanced"

  image_name        = "adhara-engine-${local.version_slug}-${local.ubuntu_arch}-${local.timestamp}"
  image_family      = "adhara-engine-${local.ubuntu_arch}"
  image_description = "Adhara Engine ${var.version}: self-hosted app deployment platform (Ubuntu 24.04, Docker)"
  image_licenses    = var.licenses
  image_labels = {
    product = "adhara-engine"
    version = local.version_slug
    arch    = local.ubuntu_arch
  }
  image_guest_os_features = ["UEFI_COMPATIBLE", "VIRTIO_SCSI_MULTIQUEUE", "GVNIC"]
}

build {
  sources = ["source.googlecompute.adhara"]

  provisioner "shell-local" {
    inline = [
      "mkdir -p ${path.root}/build",
      "git -C ${path.root}/../.. archive --format=tar.gz -o ${abspath(local.src_tarball)} HEAD",
    ]
  }

  provisioner "file" {
    source      = local.src_tarball
    destination = "/tmp/adhara-src.tar.gz"
    generated   = true
  }

  provisioner "shell" {
    execute_command = "sudo -E bash '{{ .Path }}'"
    environment_vars = [
      "INSTALL_STORAGE_PLUGIN=${var.install_storage_plugin}",
      "ADHARA_SOURCE_VERSION=${var.version}",
    ]
    inline = [
      "set -e",
      "mkdir -p /tmp/adhara-src && tar -xzf /tmp/adhara-src.tar.gz -C /tmp/adhara-src",
      "bash /tmp/adhara-src/marketplace/common/install.sh",
    ]
  }

  provisioner "shell" {
    execute_command = "sudo -E bash '{{ .Path }}'"
    script          = "${path.root}/../common/smoke-test.sh"
  }

  provisioner "shell" {
    execute_command = "sudo -E bash '{{ .Path }}'"
    script          = "${path.root}/../common/cleanup.sh"
  }

  post-processor "manifest" {
    output     = "${path.root}/build/manifest.json"
    strip_path = true
  }
}
