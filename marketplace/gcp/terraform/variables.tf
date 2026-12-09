variable "project_id" {
  type        = string
  description = "Project to deploy into."
}

variable "goog_cm_deployment_name" {
  type        = string
  default     = "adhara-engine"
  description = "Deployment name; used as the prefix for every resource. Marketplace sets it."
}

variable "source_image" {
  type        = string
  description = "Adhara Engine image. Marketplace offers the published versions."
  # Replace with the image you publish (Producer Portal → Technical integration).
  default = "projects/REPLACE-PARTNER-PROJECT/global/images/REPLACE-IMAGE-NAME"
}

variable "zone" {
  type        = string
  default     = "us-central1-a"
  description = "Zone for the VM."
}

variable "machine_type" {
  type        = string
  default     = "e2-standard-2"
  description = "e2-standard-2 (2 vCPU, 8 GB) runs the engine plus a handful of small apps."
}

variable "boot_disk_type" {
  type    = string
  default = "pd-balanced"
  validation {
    condition     = contains(["pd-standard", "pd-balanced", "pd-ssd"], var.boot_disk_type)
    error_message = "The boot_disk_type must be pd-standard, pd-balanced or pd-ssd."
  }
}

variable "boot_disk_size" {
  type        = number
  default     = 50
  description = "Boot disk in GB. Holds app images, builds and data."
  validation {
    condition     = var.boot_disk_size >= 30
    error_message = "The boot disk must be at least 30 GB."
  }
}

variable "network" {
  type    = string
  default = "default"
}

variable "subnetwork" {
  type        = string
  default     = ""
  description = "Subnetwork (required for custom-mode networks)."
}

variable "external_ip" {
  type        = string
  default     = "STATIC"
  description = "STATIC reserves a fixed public IP (keeps DNS valid across restarts), EPHEMERAL uses a temporary one, NONE gives no public IP."
  validation {
    condition     = contains(["STATIC", "EPHEMERAL", "NONE"], var.external_ip)
    error_message = "The external_ip must be STATIC, EPHEMERAL or NONE."
  }
}

variable "enable_tcp_80" {
  type        = bool
  default     = true
  description = "Allow HTTP (engine UI and apps)."
}

variable "enable_tcp_443" {
  type        = bool
  default     = true
  description = "Allow HTTPS (engine UI and apps)."
}

variable "web_source_ranges" {
  type        = string
  default     = "0.0.0.0/0"
  description = "Comma-separated CIDRs allowed on ports 80/443."
}

variable "enable_tcp_22" {
  type        = bool
  default     = false
  description = "Open SSH (port 22) to ssh_source_ranges. You can also use IAP or the console's SSH button."
}

variable "ssh_source_ranges" {
  type        = string
  default     = "35.235.240.0/20"
  description = "Comma-separated CIDRs allowed on port 22 (default: Google IAP TCP forwarding)."
}

variable "platform_domain" {
  type        = string
  default     = ""
  description = "Domain apps are served under (needs a wildcard DNS record). Empty: <ip>.sslip.io, no DNS needed. Can be changed later in the UI."
}

variable "acme_email" {
  type        = string
  default     = ""
  description = "Contact email for Let's Encrypt HTTPS certificates (optional)."
}
