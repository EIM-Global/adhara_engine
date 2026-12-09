# Builds the Adhara Engine AMI for AWS Marketplace.
#
#   cd marketplace/aws
#   packer init .
#   packer build -var version=1.0.0 .                      # x86_64
#   packer build -var version=1.0.0 -var arch=arm64 .      # Graviton
#
# Needs AWS credentials allowed to run/stop EC2 instances and create AMIs in
# `region` (AWS Marketplace ingests AMIs from us-east-1). The source is the
# committed tree at HEAD (git archive): commit before building.

packer {
  required_plugins {
    amazon = {
      source  = "github.com/hashicorp/amazon"
      version = ">= 1.3.0"
    }
  }
}

variable "version" {
  type        = string
  description = "Product version, shown in the AMI name and tags (e.g. 1.0.0)"
}

variable "arch" {
  type        = string
  default     = "x86_64"
  description = "x86_64 or arm64"
  validation {
    condition     = contains(["x86_64", "arm64"], var.arch)
    error_message = "The arch must be x86_64 or arm64."
  }
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "instance_type" {
  type        = string
  default     = ""
  description = "Build instance; default t3.large (x86_64) / t4g.large (arm64)"
}

variable "volume_size" {
  type        = number
  default     = 30
  description = "Root volume (GiB). Buyers can launch with a larger one."
}

variable "install_storage_plugin" {
  type    = bool
  default = true
}

variable "subnet_id" {
  type        = string
  default     = ""
  description = "Optional subnet for the build instance (default VPC otherwise)"
}

locals {
  timestamp     = formatdate("YYYYMMDDhhmm", timestamp())
  ubuntu_arch   = var.arch == "arm64" ? "arm64" : "amd64"
  instance_type = var.instance_type != "" ? var.instance_type : (var.arch == "arm64" ? "t4g.large" : "t3.large")
  src_tarball   = "${path.root}/build/adhara-src.tar.gz"
}

source "amazon-ebs" "adhara" {
  region        = var.region
  instance_type = local.instance_type
  subnet_id     = var.subnet_id != "" ? var.subnet_id : null
  ssh_username  = "ubuntu"

  # Latest Ubuntu 24.04 LTS from Canonical
  source_ami_filter {
    filters = {
      name                = "ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-${local.ubuntu_arch}-server-*"
      virtualization-type = "hvm"
      root-device-type    = "ebs"
      architecture        = var.arch
    }
    owners      = ["099720108477"]
    most_recent = true
  }

  ami_name        = "adhara-engine-${var.version}-${local.ubuntu_arch}-${local.timestamp}"
  ami_description = "Adhara Engine ${var.version}: self-hosted app deployment platform (Ubuntu 24.04, Docker)"
  ena_support     = true
  sriov_support   = true
  imds_support    = "v2.0" # IMDSv2 only, as AWS Marketplace recommends

  # Build instance: IMDSv2 only too
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }

  launch_block_device_mappings {
    device_name           = "/dev/sda1"
    volume_size           = var.volume_size
    volume_type           = "gp3"
    delete_on_termination = true
    # Not encrypted: Marketplace re-shares the AMI with buyers; they can
    # encrypt their own volumes at launch.
  }

  tags = {
    Name    = "adhara-engine-${var.version}"
    Product = "adhara-engine"
    Version = var.version
    Arch    = var.arch
    BaseOS  = "ubuntu-24.04"
    BuiltBy = "packer"
  }
  run_tags = {
    Name = "packer-adhara-engine-build"
  }
}

build {
  sources = ["source.amazon-ebs.adhara"]

  # Package the committed source (no .env, no untracked files)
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

  # Prove the image works before capturing it: configure, start, check, then wipe.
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
