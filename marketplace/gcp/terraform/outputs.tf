locals {
  public_ip = try(coalesce(google_compute_instance.engine.network_interface[0].access_config[0].nat_ip), "")
  host      = local.public_ip != "" ? local.public_ip : google_compute_instance.engine.network_interface[0].network_ip
}

output "site_url" {
  description = "Open this in a browser (allow 2-3 minutes after deployment)."
  value       = "http://${local.host}"
}

output "admin_url" {
  description = "Engine web UI; enter the setup code on first visit."
  value       = "http://${local.host}/login"
}

output "setup_code" {
  description = "One-time setup code. It returns your admin API token on first use: store that safely."
  value       = random_password.setup_code.result
  sensitive   = true
}

output "instance_name" {
  value = google_compute_instance.engine.name
}

output "instance_self_link" {
  value = google_compute_instance.engine.self_link
}

output "instance_zone" {
  value = var.zone
}

output "instance_machine_type" {
  value = var.machine_type
}

output "instance_nat_ip" {
  description = "Point DNS here (an A record for your domain and a wildcard for *.domain)."
  value       = local.public_ip
}

output "instance_network" {
  value = var.network
}
