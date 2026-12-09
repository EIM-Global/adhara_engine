provider "google" {
  project = var.project_id
}

locals {
  name   = var.goog_cm_deployment_name
  region = join("-", slice(split("-", var.zone), 0, 2))
  tag    = "${var.goog_cm_deployment_name}-adhara"

  metadata = merge(
    {
      # One-time code for the first admin; only its hash is stored on the VM.
      adhara-setup-code       = random_password.setup_code.result
      enable-guest-attributes = "TRUE"
    },
    var.platform_domain != "" ? { platform-domain = var.platform_domain } : {},
    var.acme_email != "" ? { acme-email = var.acme_email } : {},
  )
}

resource "random_password" "setup_code" {
  length  = 24
  special = false
}

resource "google_compute_address" "static" {
  count  = var.external_ip == "STATIC" ? 1 : 0
  name   = "${local.name}-ip"
  region = local.region
}

resource "google_compute_instance" "engine" {
  name         = "${local.name}-vm"
  zone         = var.zone
  machine_type = var.machine_type
  tags         = [local.tag]
  labels       = { product = "adhara-engine" }

  boot_disk {
    initialize_params {
      image = var.source_image
      size  = var.boot_disk_size
      type  = var.boot_disk_type
    }
  }

  network_interface {
    network    = var.network
    subnetwork = var.subnetwork != "" ? var.subnetwork : null

    dynamic "access_config" {
      for_each = var.external_ip == "NONE" ? [] : [1]
      content {
        nat_ip = var.external_ip == "STATIC" ? google_compute_address.static[0].address : null
      }
    }
  }

  metadata = local.metadata

  shielded_instance_config {
    enable_secure_boot          = true
    enable_vtpm                 = true
    enable_integrity_monitoring = true
  }

  # The VM calls no Google APIs, so it gets no service account.
}

resource "google_compute_firewall" "web" {
  count   = var.enable_tcp_80 || var.enable_tcp_443 ? 1 : 0
  name    = "${local.name}-web"
  network = var.network

  allow {
    protocol = "tcp"
    ports    = concat(var.enable_tcp_80 ? ["80"] : [], var.enable_tcp_443 ? ["443"] : [])
  }
  source_ranges = compact([for r in split(",", var.web_source_ranges) : trimspace(r)])
  target_tags   = [local.tag]
}

resource "google_compute_firewall" "ssh" {
  count   = var.enable_tcp_22 ? 1 : 0
  name    = "${local.name}-ssh"
  network = var.network

  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
  source_ranges = compact([for r in split(",", var.ssh_source_ranges) : trimspace(r)])
  target_tags   = [local.tag]
}
