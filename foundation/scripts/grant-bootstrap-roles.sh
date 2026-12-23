#!/usr/bin/env bash
# Grants the organization roles FAST's first apply needs to the admin group, once, before that apply
# ("Initial user permissions" in foundation/fabric/fast/stages/0-org-setup/README.md).
#
# Run it as the Cloud Identity super admin: until it runs, that is the only identity allowed to change the
# organization's IAM policy. Then run FAST as a member of the group. FAST's first apply takes these roles
# over (organization/.config.yaml is authoritative per role), so this script is not needed again.
#
# The organization id, its domain and the group come from foundation/data/0-org-setup/defaults.yaml.
#
# Usage:
#   foundation/scripts/grant-bootstrap-roles.sh --account gcp-superadmin@example.com
#   foundation/scripts/grant-bootstrap-roles.sh --account gcp-superadmin@example.com --dry-run
set -euo pipefail
# shellcheck source=foundation/scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

# FAST's list without roles/billing.admin, which only acts on billing accounts the organization owns. This
# dataset uses one managed outside it: Billing Account Administrator is granted on the account itself.
readonly ROLES=(
  roles/logging.admin
  roles/iam.organizationRoleAdmin
  roles/orgpolicy.policyAdmin
  roles/resourcemanager.folderAdmin
  roles/resourcemanager.organizationAdmin
  roles/resourcemanager.projectCreator
  roles/resourcemanager.tagAdmin
  roles/owner
)

usage() {
  sed -n 's/^#   //p' "$0" >&2
  exit "${1:-2}"
}

account=""
dry_run=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --account)
      [[ $# -ge 2 ]] || usage
      account="$2"
      shift 2
      ;;
    --dry-run) dry_run=true; shift ;;
    -h | --help) usage 0 ;;
    *) echo "unknown argument: $1" >&2; usage ;;
  esac
done

[[ -n "${account}" ]] || fail "--account is required: the Cloud Identity super admin (see the header of $0)"
load_settings
org_id="$(setting organization.id)"
domain="$(setting organization.domain)"
principal="$(setting organization.admin_group_principal)"

if ${dry_run}; then
  for role in "${ROLES[@]}"; do
    printf 'gcloud organizations add-iam-policy-binding %s --member=%s --role=%s --condition=None --account=%s\n' \
      "${org_id}" "${principal}" "${role}" "${account}"
  done
  exit 0
fi

command -v gcloud >/dev/null || fail "gcloud is not installed"

# Fails for an account outside the organization (a Gmail account, or a user with no role yet).
display_name="$(gcloud organizations describe "${org_id}" --account="${account}" --format='value(displayName)' 2>/dev/null)" ||
  fail "${account} cannot see organization ${org_id}: run this as the Cloud Identity super admin"
[[ "${display_name}" == "${domain}" ]] ||
  fail "organization ${org_id} is '${display_name}', but config.toml says '${domain}'"

echo "Granting ${#ROLES[@]} roles on organization ${org_id} (${domain}) to ${principal}, as ${account}."
for role in "${ROLES[@]}"; do
  echo "  ${role}"
  gcloud organizations add-iam-policy-binding "${org_id}" --member="${principal}" --role="${role}" \
    --condition=None --account="${account}" --format=none --quiet
done

granted="$(gcloud organizations get-iam-policy "${org_id}" --account="${account}" --flatten=bindings \
  --filter="bindings.members:${principal}" --format='value(bindings.role)')"
missing=""
for role in "${ROLES[@]}"; do
  grep -qxF "${role}" <<<"${granted}" || missing+=" ${role}"
done
[[ -z "${missing}" ]] || fail "not granted after the run:${missing}"

echo "Done. Group membership can take a few minutes to apply; then run FAST as a member of the group."
