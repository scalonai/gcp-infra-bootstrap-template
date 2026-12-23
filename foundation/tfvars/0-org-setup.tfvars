# Applied by foundation/scripts/fast.sh apply 0-org-setup, from the stage folder.
# Dataset paths are relative to the stage directory.
factories_config = {
  dataset = "../../../../data/0-org-setup"
  paths = {
    cicd_workflows = "cicd.yaml"
  }
}

# org_policies_imports stays unset here: fast.sh's first apply sets it to the org policies Google preset on
# the new organization (TF_VAR_org_policies_imports, which a value in this file would override).
