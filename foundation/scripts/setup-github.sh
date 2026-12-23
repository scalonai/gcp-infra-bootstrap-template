#!/usr/bin/env bash
# Connects this GitHub repository to Google Cloud, once the FAST foundation is in place:
#
#   - for a private repository, gives each cluster's Argo CD read access: a read-only deploy key on the
#     repository per cluster, its private half in Secret Manager in the cluster's project (never on disk after
#     the script ends), where layer 3 reads it (github.repository_credentials_secret);
#   - sets the repository variables .github/workflows/terraform-deploy.yml needs.
#
# It deploys nothing. Pull requests that touch layer 2 get a plan from then on; applies only run when someone
# starts the workflow, unless github.apply_on_merge is true in config.toml.
#
# Safe to run again, and again after adding a cluster. To replace a deploy key, delete it from the repository
# and run this again.
#
# Sign in first: gcloud auth login <you>@<domain>, and gh auth login as an admin of the repository.
#
# Usage: foundation/scripts/setup-github.sh [--dry-run]
set -euo pipefail
# shellcheck source=foundation/scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

# What earlier versions set; layer 3 now reads each cluster's secret from layer 2.
readonly OBSOLETE_VARIABLES=(ARGOCD_REPOSITORY_CREDENTIALS_SECRET)

case "${1:-}" in
  "") ;;
  --dry-run) dry_run=true ;;
  *) sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//p;}' "$0" >&2; exit 2 ;;
esac

for tool in gh ssh-keygen; do
  command -v "${tool}" >/dev/null || fail "${tool} is not installed"
done
load_settings
org_domain="$(setting organization.domain)"
iac_project="$(setting projects.iac_id)"
repository="$(setting github.repository)" # the only one FAST lets in
apply_on_merge="$(setting github.apply_on_merge)"

gcloud_account "${org_domain}" >/dev/null
private="$(gh repo view "${repository}" --json isPrivate,viewerCanAdminister \
  --jq 'if .viewerCanAdminister then .isPrivate else "no-admin" end' 2>/dev/null)" ||
  fail "gh cannot see ${repository}: gh auth login"
[[ "${private}" != no-admin ]] || fail "gh is signed in as an account that does not administer ${repository}"
[[ "${private}" == "$(setting github.private)" ]] ||
  fail "config.toml has github.private = $(setting github.private), but on GitHub it is ${private}"

# --- what FAST created ----------------------------------------------------------------------------------

provider="$(gcloud iam workload-identity-pools providers describe github-default --location=global \
  --workload-identity-pool=default --project="${iac_project}" --format='value(name)' 2>/dev/null)" ||
  fail "no GitHub identity provider in ${iac_project}: run foundation/scripts/fast.sh apply 0-org-setup first"
service_account() {
  local email="$1@${iac_project}.iam.gserviceaccount.com"
  gcloud iam service-accounts describe "${email}" --project="${iac_project}" >/dev/null 2>&1 ||
    fail "service account ${email} not found"
  printf '%s\n' "${email}"
}
plan_account="$(service_account iac-gke-cicd-ro)"
apply_account="$(service_account iac-gke-cicd-rw)"
for key in $(cluster_keys); do
  select_cluster "${key}"
  project="$(cluster_setting projects.cluster_id)"
  gcloud projects describe "${project}" >/dev/null 2>&1 ||
    fail "project ${project} of cluster ${key} not found: run foundation/scripts/fast.sh apply 2-project-factory first"
done

# --- Argo CD's access to a private repository ----------------------------------------------------------

# A new key pair for one cluster: the private key goes to Secret Manager first, so a failure never leaves a
# key on the repository that nothing holds.
#   create_deploy_key <folder> <title> <secret: projects/<project>/secrets/<name>>
create_deploy_key() {
  local dir="$1" title="$2" project secret
  project="$(cut -d/ -f2 <<<"$3")"
  secret="$(cut -d/ -f4 <<<"$3")"
  ssh-keygen -q -t ed25519 -N "" -C "${title}" -f "${dir}/key"
  gcloud secrets describe "${secret}" --project="${project}" >/dev/null 2>&1 ||
    gcloud secrets create "${secret}" --project="${project}" --replication-policy=automatic
  # The JSON object of Argo CD repository fields layer 3 reads. The key has no characters JSON escapes
  # other than its line breaks.
  { printf '{"sshPrivateKey":"'; awk '{ printf "%s\\n", $0 }' "${dir}/key"; printf '"}'; } |
    gcloud secrets versions add "${secret}" --project="${project}" --data-file=-
  # The next cluster's key pair goes in the same folder, and ssh-keygen overwrites nothing.
  rm -f "${dir}/key"
  gh repo deploy-key add "${dir}/key.pub" --repo "${repository}" --title "${title}"
  rm -f "${dir}/key.pub"
}

# One read-only deploy key per cluster, titled after its project.
deploy_key() {
  local key="$1" project credentials title versions
  select_cluster "${key}"
  project="$(cluster_setting projects.cluster_id)"
  credentials="$(cluster_setting github.repository_credentials_secret)"
  [[ "${credentials}" == "projects/${project}/secrets/"* ]] ||
    fail "cluster ${key}: unexpected github.repository_credentials_secret ${credentials}"
  title="argocd (${project})"
  versions="$(gcloud secrets versions list "$(cut -d/ -f4 <<<"${credentials}")" --project="${project}" \
    --filter=state=enabled --format='value(name)' 2>/dev/null || true)"
  if grep -qFx "${title}" <<<"${deploy_keys}"; then
    [[ -n "${versions}" ]] ||
      fail "deploy key '${title}' exists but ${credentials} has no value: delete the key from the repository and run this again"
    echo "Argo CD of cluster ${key} already has a deploy key."
  elif ${dry_run}; then
    echo "+ (create a read-only deploy key '${title}' and store it in ${credentials})"
  else
    create_deploy_key "${key_dir}" "${title}" "${credentials}"
    echo "Argo CD of cluster ${key} has a new deploy key."
  fi
}

if [[ "${private}" == true ]]; then
  deploy_keys="$(gh repo deploy-key list --repo "${repository}" --json title --jq '.[].title')" ||
    fail "could not list the deploy keys of ${repository}"
  key_dir="$(mktemp -d "${TMPDIR:-/tmp}/argocd-key.XXXXXX")" # macOS ignores TMPDIR without a template
  trap 'rm -rf "${key_dir}"' EXIT
  for key in $(cluster_keys); do
    deploy_key "${key}"
  done
fi

# --- repository variables ------------------------------------------------------------------------------

existing="$(gh variable list --repo "${repository}" --json name --jq '.[].name')" ||
  fail "could not list the variables of ${repository}"
for name in "${OBSOLETE_VARIABLES[@]}"; do
  if grep -qFx "${name}" <<<"${existing}"; then
    run gh variable delete "${name}" --repo "${repository}"
  fi
done
# The provider comes last: the workflow stays off until it is set.
run gh variable set GCP_PLAN_SERVICE_ACCOUNT --repo "${repository}" --body "${plan_account}"
run gh variable set GCP_APPLY_SERVICE_ACCOUNT --repo "${repository}" --body "${apply_account}"
run gh variable set GCP_APPLY_ON_MERGE --repo "${repository}" --body "${apply_on_merge}"
run gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER --repo "${repository}" --body "${provider}"
if [[ "${apply_on_merge}" == true ]]; then
  echo "${repository} is connected to Google Cloud. Every merge to main that touches infra/ deploys."
else
  echo "${repository} is connected to Google Cloud. Nothing is deployed until terraform-deploy is started."
fi
