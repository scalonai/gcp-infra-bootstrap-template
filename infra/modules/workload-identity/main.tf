# Workload Identity Federation for GKE with direct principal bindings: IAM roles are granted to the
# Kubernetes service account itself. No Google service accounts, no keys, no impersonation.

data "google_project" "this" {
  project_id = var.project_id
}

locals {
  principals = {
    for k, b in var.bindings :
    k => "principal://iam.googleapis.com/projects/${data.google_project.this.number}/locations/global/workloadIdentityPools/${var.workload_pool}/subject/ns/${b.namespace}/sa/${b.service_account}"
  }

  # Flatten to one IAM member per (binding, role).
  members = merge([
    for k, b in var.bindings : {
      for role in b.roles : "${k}/${role}" => {
        binding   = k
        role      = role
        condition = b.condition
      }
    }
  ]...)
}

resource "google_project_iam_member" "this" {
  for_each = local.members

  project = var.project_id
  role    = each.value.role
  member  = local.principals[each.value.binding]

  dynamic "condition" {
    for_each = each.value.condition == null ? [] : [each.value.condition]
    content {
      title       = condition.value.title
      description = condition.value.description
      # $${project_number} in a condition expression is replaced with the project number.
      expression = replace(condition.value.expression, "$${project_number}", data.google_project.this.number)
    }
  }
}
