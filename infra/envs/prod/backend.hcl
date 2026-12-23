# Partial GCS backend configuration shared by this environment's root modules.
# Use FAST's stage-state bucket, whose gke-platform/ managed folder belongs to the CI identities
# (foundation/data/0-org-setup/projects/core/iac-0.yaml), or any versioned, access-controlled bucket
# in standalone mode.
# The Makefile adds each layer's prefix, gke-platform/<cluster key>/<layer>:
#   terraform init -backend-config=../backend.hcl -backend-config=prefix=gke-platform/prod/2-cluster
# config: projects.state_bucket
bucket = "example-prod-iac-core-0-iac-stage-state"
