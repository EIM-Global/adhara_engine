# Verification example: Marketplace deploys the module with defaults this way.
variable "project_id" {
  type = string
}

module "adhara_engine" {
  source     = "../.."
  project_id = var.project_id
}

output "site_url" {
  value = module.adhara_engine.site_url
}

output "setup_code" {
  value     = module.adhara_engine.setup_code
  sensitive = true
}
