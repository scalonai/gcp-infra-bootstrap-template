# tflint for this repository's Terraform (infra/). The Fabric submodule (foundation/fabric) is
# upstream's and is not linted here. CI runs `tflint --init` to fetch the Google ruleset.
config {
  call_module_type = "local"
}

plugin "terraform" {
  enabled = true
  preset  = "recommended"
}

plugin "google" {
  enabled = true
  # renovate: datasource=github-releases depName=terraform-linters/tflint-ruleset-google extractVersion=^v(?<version>.+)$
  version = "0.41.0"
  source  = "github.com/terraform-linters/tflint-ruleset-google"
}
