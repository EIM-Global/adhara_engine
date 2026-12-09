terraform {
  required_version = ">= 1.3"

  # Google Cloud Marketplace allows only approved providers in a VM product
  # module (google, google-beta, random, ...). Keep it that way.
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 5.0, < 8.0"
    }
    random = {
      source  = "hashicorp/random"
      version = ">= 3.4"
    }
  }

  provider_meta "google" {
    module_name = "cloud-marketplace/adhara-engine/v1.0.0"
  }
}
