# Project-wide Binary Authorization policy (the cluster runs PROJECT_SINGLETON_POLICY_ENFORCE).
# Only allowlisted registries (the Artifact Registry remote repositories plus any extras) and
# Google-maintained GKE system images are admitted. DRYRUN only audits; ENFORCE blocks.

locals {
  binauthz_enforcement_mode = {
    DRYRUN  = "DRYRUN_AUDIT_LOG_ONLY"
    ENFORCE = "ENFORCED_BLOCK_AND_AUDIT_LOG"
  }
}

resource "google_binary_authorization_policy" "this" {
  project = var.project_id

  # Admit Google-maintained system images (GKE add-ons, Gateway controller, ...).
  global_policy_evaluation_mode = "ENABLE"

  dynamic "admission_whitelist_patterns" {
    for_each = toset(var.binary_authorization.allowlist_patterns)
    content {
      name_pattern = admission_whitelist_patterns.value
    }
  }

  default_admission_rule {
    evaluation_mode  = "ALWAYS_DENY"
    enforcement_mode = local.binauthz_enforcement_mode[var.binary_authorization.mode]
  }
}
