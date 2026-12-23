# 0007 — CI tests modules with Terraform and OpenTofu

**Status:** Accepted (2026-12-20)

## Context

The design asks for Terraform ≥ 1.12.2 and notes that Fabric supports OpenTofu. The repository was built
and tested locally with OpenTofu 1.13. Lock files written by OpenTofu record `registry.opentofu.org`
addresses, which Terraform does not accept.

## Decision

- CI runs `fmt`, `validate` and the module tests (`tofu/terraform test` with mocked providers) under both
  Terraform and OpenTofu. Plans and applies use Terraform, as the design specifies.
- Provider lock files are not committed. Versions are constrained in `versions.tf` (`~>` on the minor),
  and Renovate moves them.

## Consequences

- Neither tool can drift unnoticed, and operators may use either locally (`make … TF=tofu`).
- Without lock files, a provider patch release can change a plan between two runs. Commit lock files
  generated with Terraform (`terraform providers lock -platform=linux_amd64 -platform=darwin_arm64`) if that
  becomes a problem.
