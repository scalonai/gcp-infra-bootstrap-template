# Plan-only tests with mocked providers: no GCP credentials needed.
# Run: tofu init -backend=false && tofu test   (or terraform)

mock_provider "google" {
  # Mocks generate random strings; IAM members must look real to pass provider validation.
  mock_resource "google_service_account" {
    defaults = {
      email  = "gke-nodes@test-project-01.iam.gserviceaccount.com"
      member = "serviceAccount:gke-nodes@test-project-01.iam.gserviceaccount.com"
    }
  }
}
mock_provider "google-beta" {}
mock_provider "kubernetes" {}
mock_provider "random" {
  # CFT shuffles the region's zones to pick node locations; give it a realistic result.
  mock_resource "random_shuffle" {
    defaults = {
      result = ["us-central1-a", "us-central1-b", "us-central1-c"]
    }
  }
}

variables {
  project_id        = "test-project-01"
  name              = "gke-test"
  region            = "us-central1"
  network           = "prod-0"
  subnetwork        = "prod-gke"
  ip_range_pods     = "pods"
  ip_range_services = "services"
}

run "hardened_defaults" {
  command = plan

  assert {
    condition = alltrue([
      output.hardened_settings.enable_private_nodes,
      output.hardened_settings.enable_private_endpoint,
      output.hardened_settings.dns_allow_external_traffic,
      output.hardened_settings.enable_shielded_nodes,
      output.hardened_settings.enable_binary_authorization,
      output.hardened_settings.remove_default_node_pool,
    ])
    error_message = "Private nodes/endpoint, DNS endpoint, shielded nodes, Binary Authorization and default-pool removal must all be on."
  }

  assert {
    condition     = output.hardened_settings.datapath_provider == "ADVANCED_DATAPATH" && output.hardened_settings.network_policy == false
    error_message = "Dataplane V2 must be enabled and the legacy Calico network_policy add-on disabled."
  }

  assert {
    condition     = output.hardened_settings.issue_client_certificate == false && output.hardened_settings.monitoring_enable_managed_prometheus == false
    error_message = "Client certificates and Managed Prometheus must stay off."
  }

  assert {
    condition     = output.binary_authorization_enforcement_mode == "DRYRUN_AUDIT_LOG_ONLY"
    error_message = "Binary Authorization must start in dry-run."
  }

  assert {
    condition     = length(local.maintenance_exclusions) == 1 && local.maintenance_exclusions[0].exclusion_scope == "NO_MINOR_UPGRADES"
    error_message = "A NO_MINOR_UPGRADES maintenance exclusion must be present by default (risk R4)."
  }
}

run "binauthz_enforce" {
  command = plan

  variables {
    binary_authorization = {
      mode               = "ENFORCE"
      allowlist_patterns = ["us-central1-docker.pkg.dev/test-project-01/**"]
    }
  }

  assert {
    condition     = output.binary_authorization_enforcement_mode == "ENFORCED_BLOCK_AND_AUDIT_LOG"
    error_message = "ENFORCE must map to ENFORCED_BLOCK_AND_AUDIT_LOG."
  }

  assert {
    condition     = length(google_binary_authorization_policy.this.admission_whitelist_patterns) == 1
    error_message = "Allowlist patterns must be rendered."
  }
}

run "minor_upgrade_exclusion_can_be_lifted" {
  command = plan

  variables {
    maintenance = { block_minor_upgrades = { enabled = false } }
  }

  assert {
    condition     = length(local.maintenance_exclusions) == 0
    error_message = "Disabling block_minor_upgrades must remove the exclusion."
  }
}

run "rejects_invalid_location_type" {
  command = plan

  variables {
    location_type = "multi-region"
  }

  expect_failures = [var.location_type]
}

run "rejects_invalid_node_pool_bounds" {
  command = plan

  variables {
    node_pool = { min_per_zone = 3, max_per_zone = 2 }
  }

  expect_failures = [var.node_pool]
}

run "rejects_invalid_binauthz_mode" {
  command = plan

  variables {
    binary_authorization = { mode = "AUDIT" }
  }

  expect_failures = [var.binary_authorization]
}

run "rejects_non_28_master_range" {
  command = plan

  variables {
    master_ipv4_cidr_block = "172.16.0.0/24"
  }

  expect_failures = [var.master_ipv4_cidr_block]
}

# New projects may use 500 GB of SSD-backed disk per region (quota SSD_TOTAL_GB), pd-balanced included.
run "default_node_disks_fit_a_new_project_at_full_size" {
  command = plan

  assert {
    # Every node of a three-zone pool, the extra node of a surge upgrade, and 100 GB for persistent volumes.
    condition     = (var.node_pool.max_per_zone * 3 + 1) * var.node_pool.disk_size_gb + 100 <= 500
    error_message = "The default node disks must leave room to scale out within a new project's disk quota."
  }
}

run "posture_findings_stay_on" {
  command = plan

  assert {
    condition     = output.hardened_settings.security_posture_mode == "BASIC" && output.hardened_settings.workload_config_audit_mode == "BASIC"
    error_message = "Posture findings (design 6.2) need both settings: the CFT module's default turns the workload audit off."
  }
}
