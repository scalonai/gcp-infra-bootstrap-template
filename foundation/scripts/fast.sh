#!/usr/bin/env bash
# Runs the FAST foundation (layer 1) of this repository, in this order:
#
#   1. bootstrap-project   creates the temporary project FAST's first apply needs for API quota, and points
#                          gcloud and Application Default Credentials (ADC) at it
#   2. apply 0-org-setup   first run: local state and your credentials, quota billed to the temporary
#                          project, adopting what the organization already has of the stage (org policies
#                          Google preset, and what an earlier foundation left: tags, custom roles and
#                          constraints, contacts, org policies); then points gcloud and ADC at FAST's IaC
#                          project, moves the state to the bucket FAST created and applies again as FAST's
#                          org service account
#   3. apply 2-networking
#   4. apply 2-project-factory
#   5. cleanup             deletes the temporary project
#
# `all` runs every step that is still needed, in order: the first two only for a new foundation, cleanup only
# while the temporary project exists. foundation/scripts/bootstrap.sh runs it.
#
# On a machine that has not applied stage 0 itself (a new clone, another operator), the steps first fetch
# the foundation's outputs from its bucket, so that an existing organization is never taken for a new one.
# Every step first checks that no project of config.toml was deleted: Google never gives a deleted project's
# id out again, so the foundation needs new ones (a new projects.prefix).
#
# Sign in first, both times as the same member of the admin group that grant-bootstrap-roles.sh gave its
# roles to (not as the super admin); every step checks this before changing anything:
#   gcloud auth login <you>@<domain>
#   gcloud auth application-default login
#
# Every Terraform apply shows its plan and asks before changing anything. With --dry-run, commands that
# change something are printed instead of run; read-only checks still run. TF picks the binary
# (default: terraform, else tofu).
#
# Usage:
#   foundation/scripts/fast.sh all [--dry-run]
#   foundation/scripts/fast.sh bootstrap-project [--dry-run]
#   foundation/scripts/fast.sh apply 0-org-setup|2-networking|2-project-factory [--dry-run]
#   foundation/scripts/fast.sh cleanup [--dry-run]
set -euo pipefail
# shellcheck source=foundation/scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

readonly STAGES_DIR="${FAST_STAGES_DIR:-${ROOT}/foundation/fabric/fast/stages}"
readonly TFVARS_DIR="${ROOT}/foundation/tfvars"
readonly STAGES=(0-org-setup 2-networking 2-project-factory)
readonly ADOPT="${ROOT}/foundation/scripts/adopt.py"
# Import blocks for one apply, in the stage folder where Terraform reads them.
readonly ADOPTED_IMPORTS="local-adopted-imports.tf"
readonly IAC_PROJECT_ADDRESS='module.factory.module.projects["iac-0"].google_project.project[0]'
# How long the first apply waits for Google to enforce the exceptions adopt.py sets (tests set it to 0).
readonly POLICY_WAIT_SECONDS="${FAST_POLICY_WAIT_SECONDS:-120}"
# How long a full billing account may take to count a project just unlinked (tests set it to 0).
readonly BILLING_WAIT_SECONDS="${FAST_BILLING_WAIT_SECONDS:-120}"
readonly BILLING_RETRY_SECONDS=15
# Google's per-minute limits: how long to wait for the next minute (tests set it to 0), and how often to try.
readonly RATE_LIMIT_WAIT_SECONDS="${FAST_RATE_LIMIT_WAIT_SECONDS:-60}"
readonly APPLY_ATTEMPTS=3
# "Default project" in foundation/fabric/fast/stages/0-org-setup/README.md, plus Storage: the first apply
# bills every request to this project, buckets included, and Storage is only on by default.
readonly BOOTSTRAP_SERVICES=(
  bigquery.googleapis.com
  cloudbilling.googleapis.com
  cloudresourcemanager.googleapis.com
  essentialcontacts.googleapis.com
  iam.googleapis.com
  logging.googleapis.com
  orgpolicy.googleapis.com
  serviceusage.googleapis.com
  storage.googleapis.com
)

usage() {
  sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//p;}' "$0" >&2
  exit "${1:-2}"
}

# --- configuration, all from config.toml -----------------------------------------------------------------

load_config() {
  load_settings
  org_id="$(setting organization.id)"
  domain="$(setting organization.domain)"
  billing_account="$(setting organization.billing_account)"
  admin_group="$(setting organization.admin_group)"
  config_dir="$(fast_config_dir)"
  bootstrap_project="${FAST_BOOTSTRAP_PROJECT:-$(setting projects.prefix)-fast-bootstrap}"
  iac_project="$(setting projects.iac_id)"
  outputs_bucket="$(setting projects.outputs_bucket)"
}

# --- checks ---------------------------------------------------------------------------------------------

# Every step runs as one person: gcloud's active account, which runs the gcloud commands, must also be the
# principal behind ADC, which Terraform uses, and must hold its organization roles through the admin group.
check_identity() {
  local account token adc
  command -v curl >/dev/null || fail "curl is not installed"
  account="$(gcloud_account "${domain}")"
  token="$(gcloud auth application-default print-access-token 2>/dev/null)" ||
    fail "no Application Default Credentials (Terraform uses them): gcloud auth application-default login"
  adc="$(token_email "${token}")" ||
    fail "could not look up the account behind Application Default Credentials at ${TOKENINFO_URL}"
  [[ "${adc}" == "${account}" ]] ||
    fail "Terraform would run as ${adc:-an unknown principal} (Application Default Credentials) while gcloud \
runs as ${account}: gcloud auth application-default login, and sign in as ${account}"
  check_org_roles "${account}"
}

# The email of the principal an access token belongs to. The token reaches curl on stdin, never on a
# command line that other local users could read.
readonly TOKENINFO_URL="https://oauth2.googleapis.com/tokeninfo"
token_email() {
  printf 'access_token=%s' "$1" | curl --silent --fail --data @- "${TOKENINFO_URL}" |
    sed -n 's/.*"email": *"\([^"]*\)".*/\1/p'
}

# Reading the organization's IAM policy takes an organization role, which a plain user of the domain does
# not have, so a refusal means the account is not (yet) in the admin group. An account with organization
# roles of its own, like the super admin, is refused too: stage 0 makes the bindings of those roles
# authoritative, which would take its access away halfway through the first apply.
check_org_roles() {
  local account="$1" members
  members="$(gcloud organizations get-iam-policy "${org_id}" --flatten='bindings[].members' \
    --format='value(bindings.members)' 2>/dev/null)" ||
    fail "${account} cannot read organization ${org_id}'s IAM policy: add it to ${admin_group} (membership \
can take a few minutes to apply)"
  if grep -qFx "user:${account}" <<<"${members}"; then
    fail "${account} holds organization roles of its own, which stage 0 removes mid-apply: run every step as \
a member of ${admin_group} instead"
  fi
}

stage_dir() {
  local stage="$1" known
  for known in "${STAGES[@]}"; do
    if [[ "${stage}" == "${known}" ]]; then
      [[ -f "${STAGES_DIR}/${stage}/.fast-stage.env" ]] || fail "${STAGES_DIR}/${stage} is not a FAST stage"
      printf '%s\n' "${STAGES_DIR}/${stage}"
      return
    fi
  done
  fail "unknown stage '${stage}' (expected one of: ${STAGES[*]})"
}

# A variable of the stage's .fast-stage.env, the metadata FAST's own fast-links.sh reads.
stage_env() {
  (
    # shellcheck disable=SC1091
    source "$1/.fast-stage.env"
    eval "printf '%s\n' \"\${$2:-}\""
  )
}

# --- the foundation's state ------------------------------------------------------------------------------

stage0_providers() {
  printf '%s\n' "${STAGES_DIR}/0-org-setup/0-org-setup-providers.tf"
}

# The provider link is what marks stage 0's state as moved to its bucket. Test the link itself: a dangling
# one must not send an organization that already exists back to a first apply with empty local state.
stage0_moved() {
  [[ -L "$(stage0_providers)" || -e "$(stage0_providers)" ]]
}

# FAST copies the files later stages link to into its outputs bucket. A machine without them, whose stage 0
# was applied elsewhere, fetches them there and links stage 0 to the bucket like the machine that applied
# it. These are local files only, so this also runs in a dry run.
fetch_outputs() {
  local providers="${config_dir}/providers/0-org-setup-providers.tf" bucket="gs://${outputs_bucket}"
  [[ ! -f "${providers}" ]] || return 0
  gcloud storage ls "${bucket}/providers/0-org-setup-providers.tf" >/dev/null 2>&1 || return 0
  echo "The foundation exists: fetching its outputs from ${bucket} into ${config_dir}."
  mkdir -p "${config_dir}"
  gcloud storage cp --recursive "${bucket}/providers" "${bucket}/tfvars" "${config_dir}/" ||
    fail "could not copy the foundation's outputs from ${bucket}"
  ln -sf "${providers}" "${STAGES_DIR}/0-org-setup/"
}

# The temporary project's lifecycle state: ACTIVE, DELETE_REQUESTED (deleted, but readable and keeping its id
# for 30 days), or nothing when it does not exist. Only ACTIVE counts as there.
bootstrap_project_state() {
  gcloud projects describe "${bootstrap_project}" --format='value(lifecycleState)' 2>/dev/null || true
}

# Whether another Google Cloud customer has a prefix's project ids only shows in stage 0's first apply. The
# prefix changes then, and the temporary project made under the earlier one still serves: go on with it, so
# that cleanup deletes it too. Looked up once per run.
bootstrap_project_looked_up=false
find_bootstrap_project() {
  ! ${bootstrap_project_looked_up} || return 0
  bootstrap_project_looked_up=true
  [[ -z "${FAST_BOOTSTRAP_PROJECT:-}" && "$(bootstrap_project_state)" != ACTIVE ]] || return 0
  local listed id configured="${bootstrap_project}"
  listed="$(bootstrap_projects "${org_id}")" || fail "cannot list the projects of organization ${org_id}"
  for id in ${listed}; do
    bootstrap_project="${id}"
    if [[ "$(bootstrap_project_state)" == ACTIVE ]]; then
      echo "Using temporary project ${id}, made under an earlier projects.prefix."
      return
    fi
  done
  bootstrap_project="${configured}"
}

# A deleted project keeps its id for 30 days, then Google never gives it out again: the foundation cannot
# create a project of config.toml whose id was deleted. Checked once per run.
projects_checked=false
check_project_ids() {
  ! ${projects_checked} || return 0
  local ids id each
  ids="$(setting projects.iac_id) $(setting projects.audit_logs_id) $(setting projects.billing_export_id)"
  ids+=" $(setting projects.network_id)"
  for each in $(cluster_keys); do
    select_cluster "${each}"
    ids+=" $(cluster_setting projects.cluster_id)"
  done
  for id in ${ids}; do
    if [[ "$(gcloud projects describe "${id}" --format='value(lifecycleState)' 2>/dev/null </dev/null)" == \
      DELETE_REQUESTED ]]; then
      fail "project ${id} was deleted, and Google never gives a deleted project's id out again: set a new \
projects.prefix in config.toml (or, for a cluster's project alone, a new project name in its [clusters.<key>] \
table), then run foundation/scripts/bootstrap.sh"
    fi
  done
  projects_checked=true
}

project_active() {
  [[ "$(gcloud projects describe "$1" --format='value(lifecycleState)' 2>/dev/null </dev/null)" == ACTIVE ]]
}

billing_full_hint() {
  printf '%s' "billing account ${billing_account} links as many projects as Google allows it. This platform needs \
4, and one per cluster. Projects deleted in the last 30 days seem to count too, though the account no longer lists \
them, and unlinking others may not help. This is not the limit on creating projects, which the Console shows. As the \
account's owner, ask for more: https://support.google.com/code/contact/billing_quota_increase. Then run \
foundation/scripts/bootstrap.sh, which goes on from here."
}

# Links the temporary project to the billing account, unless it is already: a full account refuses even that.
link_bootstrap_billing() {
  local linked
  linked="$(gcloud billing projects describe "${bootstrap_project}" --format='value(billingAccountName)' \
    2>/dev/null </dev/null || true)"
  [[ "${linked}" != "billingAccounts/${billing_account}" ]] || return 0
  run gcloud billing projects link "${bootstrap_project}" --billing-account="${billing_account}" ||
    fail "cannot link ${bootstrap_project} to its billing account. If its quota is exceeded: $(billing_full_hint)"
}

# Stops before a stage creates a project the billing account has no room for. Terraform would create it, fail to
# link it, and delete it on the next run to start over, and Google never gives a deleted project's id out again.
# Google tells neither the limit nor what counts, but a full account refuses to link a project it already links,
# which changes nothing: that is the test. It shows room for one project, not how much.
#   check_billing_room <linked project> <project the stage creates>...
check_billing_room() {
  local linked="$1" id missing="" output deadline=$((SECONDS + BILLING_WAIT_SECONDS))
  shift
  for id in "$@"; do
    project_active "${id}" || missing+="${missing:+, }${id}"
  done
  [[ -n "${missing}" ]] && ! ${dry_run} || return 0
  until output="$(gcloud billing projects link "${linked}" --billing-account="${billing_account}" 2>&1 </dev/null)"; do
    [[ "${output}" == *"quota exceeded"* ]] || fail "cannot tell whether the billing account has room: ${output}"
    ((SECONDS < deadline)) || fail "no room for ${missing}: $(billing_full_hint)"
    echo "The billing account is full; checking again in ${BILLING_RETRY_SECONDS} seconds."
    sleep "${BILLING_RETRY_SECONDS}"
  done
}

# The projects a stage creates.
stage_projects() {
  local each
  case "$1" in
    0-org-setup) printf '%s\n' "${iac_project}" "$(setting projects.audit_logs_id)" "$(setting projects.billing_export_id)" ;;
    2-networking) setting projects.network_id ;;
    2-project-factory)
      for each in $(cluster_keys); do
        select_cluster "${each}"
        cluster_setting projects.cluster_id
      done
      ;;
  esac
}

# A new organization comes with org policies Google preset, and teardown.sh --all leaves what stage 0 made
# at the organization's level for the next foundation (a deleted custom role keeps its id for weeks). The
# first apply would fail to create those with 409 Conflict, so it adopts them: a plan says what the apply
# creates, and adopt.py writes import blocks into the stage for those the organization already has. The
# apply then imports them; ${ADOPTED_IMPORTS} goes once it has run. Once the IaC project exists, adopt.py also
# sets its org policies, exceptions the apply needs before it creates them. Further arguments: VAR=value settings.
adopt_existing() {
  local dir="$1" tfvars="$2" work status=0
  shift 2
  local imports="${dir}/${ADOPTED_IMPORTS}" project=()
  rm -f "${imports}"
  if ${dry_run}; then
    echo "+ (a plan, then import blocks into ${imports} for what the organization already has of it)"
    return 0
  fi
  if project_active "${iac_project}"; then
    project=(--project "${iac_project}" --wait-seconds "${POLICY_WAIT_SECONDS}")
  fi
  echo "Planning, to find what the organization already has of this stage."
  work="$(mktemp -d)"
  env "$@" "${TF}" -chdir="${dir}" plan -input=false -var-file="${tfvars}" -out="${work}/plan" \
    >"${work}/plan.log" 2>&1 || status=$?
  if [[ ${status} -eq 0 ]]; then
    "${TF}" -chdir="${dir}" show -json "${work}/plan" >"${work}/plan.json" &&
      python3 "${ADOPT}" --plan "${work}/plan.json" --organization "${org_id}" \
        --billing-project "${bootstrap_project}" --out "${imports}" ${project[@]+"${project[@]}"} || status=$?
  else
    tail -n 30 "${work}/plan.log" >&2
  fi
  rm -rf "${work:?}" # the plan holds the stage's values, secrets included
  [[ ${status} -eq 0 ]] || fail "could not work out what the organization already has; run this step again"
}

# The organization's policy denies identity providers. FAST allows GitHub's on the IaC project, but only after
# creating the provider that needs it, so where the policy is already enforced (teardown.sh --all keeps it) that
# apply can never pass. So the project comes first, alone but for the folders, tags and roles it depends on;
# adopt_existing then sets its exception, and the full apply follows. VAR=value settings after the tfvars file.
create_iac_project() {
  local dir="$1" tfvars="$2" status=0
  shift 2
  ! project_active "${iac_project}" || return 0
  adopt_existing "${dir}" "${tfvars}" "$@"
  echo "First the IaC project alone, with the folders, tags and roles it needs (Terraform warns that the plan is"
  echo "partial). The rest of the stage follows."
  run_apply env "$@" "${TF}" -chdir="${dir}" apply -var-file="${tfvars}" -target="${IAC_PROJECT_ADDRESS}" || status=$?
  rm -f "${dir:?}/${ADOPTED_IMPORTS}"
  [[ ${status} -eq 0 ]] || fail "the IaC project was not created. $(taken_id_hint 0-org-setup) After \
any other error, run this step again."
  ${dry_run} || project_active "${iac_project}" || fail "project ${iac_project} was not created: run this step again"
}

# --- steps ----------------------------------------------------------------------------------------------

bootstrap_project_step() {
  check_identity
  find_bootstrap_project
  local parent
  if parent="$(gcloud projects describe "${bootstrap_project}" --format='value(parent.id)' 2>/dev/null)"; then
    [[ "${parent}" == "${org_id}" ]] ||
      fail "project ${bootstrap_project} exists outside organization ${org_id}; set FAST_BOOTSTRAP_PROJECT to another id"
    if [[ "$(bootstrap_project_state)" == DELETE_REQUESTED ]]; then
      echo "Project ${bootstrap_project} was deleted after an earlier run: restoring it."
      run gcloud projects undelete "${bootstrap_project}"
    else
      echo "Project ${bootstrap_project} already exists in organization ${org_id}."
    fi
  else
    run gcloud projects create "${bootstrap_project}" --organization="${org_id}" --name="${BOOTSTRAP_PROJECT_NAME}"
  fi
  link_bootstrap_billing
  run gcloud services enable "${BOOTSTRAP_SERVICES[@]}" --project="${bootstrap_project}"
  use_quota_project "${bootstrap_project}"
  next "apply 0-org-setup"
}

readonly PROPAGATION_HINT="If Terraform could not impersonate a FAST service account or reach its bucket, the \
first apply's IAM grants may still be propagating: wait a few minutes and run this step again."

# What to do when a stage cannot create a project because its id is taken. Google answers the same for an id
# someone else has as for a free one until the project is created, so nothing can check this beforehand.
taken_id_hint() {
  local change
  case "$1" in
    0-org-setup) change="set a more distinctive projects.prefix" ;;
    2-networking) change="set another name in projects.network" ;;
    *) change="set another project in the cluster's [clusters.<key>] table" ;;
  esac
  printf '%s' "If a project \"already exists\", someone else on Google Cloud has its id: ${change} in \
config.toml, then run foundation/scripts/bootstrap.sh, which goes on from here."
}

# gcloud's default project and the quota project of ADC. gcloud, client libraries and Terraform's gcs
# backend bill requests to it; the Google provider ignores it.
use_quota_project() {
  run gcloud config set project "$1"
  run gcloud auth application-default set-quota-project "$1"
}

# init flag: -input=false, or -migrate-state where the state may still have to move to its bucket (a no-op
# once it has).
terraform_init() {
  run "${TF}" -chdir="$1" init "$2"
}

# Runs a terraform apply, and again when it failed on one of Google's per-minute limits, such as the 5 service
# accounts a project may create: the provider's own retries count against the limit, so some time out. What was
# created is in the state. Terraform's errors go through a pipe to be read; its questions stay on the terminal. tee
# ignores Ctrl-C: without a reader, Terraform would die writing an error while it still saves its state.
run_apply() {
  local errors attempt status
  if ${dry_run}; then
    run "$@"
    return
  fi
  errors="$(mktemp)"
  for ((attempt = 1; attempt <= APPLY_ATTEMPTS; attempt++)); do
    status=0
    { "$@" 2>&1 >&3 3>&- | tee -i "${errors}" >&2; } 3>&1 || status=$?
    if [[ ${status} -eq 0 || ${attempt} -eq ${APPLY_ATTEMPTS} ]] || ! grep -q 'Error 429' "${errors}"; then
      break
    fi
    echo "Google's limit per minute was reached. What was created is kept; applying the rest in \
${RATE_LIMIT_WAIT_SECONDS} seconds: confirm the plan again."
    sleep "${RATE_LIMIT_WAIT_SECONDS}"
  done
  rm -f "${errors:?}"
  return "${status}"
}

# Any arguments after the tfvars file are VAR=value settings for the apply alone.
terraform_apply() {
  local dir="$1" tfvars="$2"
  shift 2
  # ${1:+env} adds env only when there are settings to pass.
  run_apply ${1:+env} "$@" "${TF}" -chdir="${dir}" apply -var-file="${tfvars}"
}

# Links an output file of an earlier stage into the stage folder, as fast-links.sh suggests.
link_output() {
  local file="$1" dir="$2"
  [[ -f "${file}" ]] || return 1
  run ln -sf "${file}" "${dir}/"
}

apply_step() {
  local stage="$1" dir tfvars providers name
  dir="$(stage_dir "${stage}")"
  tfvars="${TFVARS_DIR}/${stage}.tfvars"
  [[ -f "${tfvars}" ]] || fail "${tfvars} not found"
  providers="$(stage_env "${dir}" FAST_STAGE_LEVEL)-$(stage_env "${dir}" FAST_STAGE_NAME)-providers.tf"
  check_identity
  find_bootstrap_project
  check_project_ids

  if [[ "${stage}" == 0-org-setup ]]; then
    fetch_outputs
    if ! stage0_moved; then
      # Only a first apply that failed leaves local state behind; without it, an existing IaC project means
      # the foundation was applied elsewhere and its outputs could not be read.
      if [[ ! -s "${dir}/terraform.tfstate" ]] && gcloud projects describe "${iac_project}" >/dev/null 2>&1; then
        fail "project ${iac_project} exists, so the foundation was applied before, but its outputs are neither \
in ${config_dir} nor readable in gs://${outputs_bucket}: check that you can read that bucket"
      fi
      [[ "$(bootstrap_project_state)" == ACTIVE ]] ||
        fail "project ${bootstrap_project} not found, or deleted: run $0 bootstrap-project first"
      echo "First run of ${stage}: local state, your own credentials, quota billed to ${bootstrap_project}."
      # The provider ignores the ADC quota project, and APIs such as Org Policy refuse user credentials
      # without one, so this apply names the project in every request (X-Goog-User-Project).
      local quota=(USER_PROJECT_OVERRIDE=true GOOGLE_BILLING_PROJECT="${bootstrap_project}") status=0
      # shellcheck disable=SC2046 # one project id per word
      check_billing_room "${bootstrap_project}" $(stage_projects "${stage}")
      terraform_init "${dir}" -input=false || fail "terraform init failed in ${dir}"
      create_iac_project "${dir}" "${tfvars}" "${quota[@]}"
      adopt_existing "${dir}" "${tfvars}" "${quota[@]}"
      terraform_apply "${dir}" "${tfvars}" "${quota[@]}" || status=$?
      rm -f "${dir:?}/${ADOPTED_IMPORTS}"
      [[ ${status} -eq 0 ]] || fail "the first apply failed. $(taken_id_hint "${stage}") If it failed creating \
the GitHub workload identity provider, Google was not enforcing the project's exception yet: run this step again."
      if ${dry_run}; then
        run ln -sf "${config_dir}/providers/${providers}" "${dir}/"
      else
        link_output "${config_dir}/providers/${providers}" "${dir}" ||
          fail "the apply did not write ${config_dir}/providers/${providers}; run this step again"
      fi
      echo "Moving the state to the bucket FAST created (answer yes to copy it), then applying again as"
      echo "FAST's org service account."
    else
      link_output "${config_dir}/providers/${providers}" "${dir}" ||
        fail "${dir}/${providers} links to a missing file, and gs://${outputs_bucket} has no copy to fetch: \
restore ${config_dir}"
    fi
    # From here on Terraform runs as FAST's org service account, which cannot use the temporary project
    # for quota: FAST's README has the backend fail with 403 serviceusage.services.use if ADC still names it.
    use_quota_project "${iac_project}"
    terraform_init "${dir}" -migrate-state || fail "${PROPAGATION_HINT}"
    terraform_apply "${dir}" "${tfvars}" || fail "${PROPAGATION_HINT}"
    next "apply 2-networking"
    return
  fi

  fetch_outputs
  link_output "${config_dir}/providers/${providers}" "${dir}" ||
    fail "${config_dir}/providers/${providers} not found: run $0 apply 0-org-setup first"
  local producer
  for name in $(stage_env "${dir}" FAST_STAGE_DEPS); do
    producer="${name}"
    [[ "${name}" != 0-* ]] || producer=0-org-setup # 0-globals and 0-org-setup are both written by stage 0
    link_output "${config_dir}/tfvars/${name}.auto.tfvars.json" "${dir}" ||
      fail "${config_dir}/tfvars/${name}.auto.tfvars.json not found: run $0 apply ${producer} first"
  done
  for name in $(stage_env "${dir}" FAST_STAGE_OPTIONAL); do
    link_output "${config_dir}/tfvars/${name}.auto.tfvars.json" "${dir}" || true
  done
  # The cluster project attaches to the Shared VPC host 2-networking creates ($project_ids:net-prod-0).
  if [[ "${stage}" == 2-project-factory && ! -f "${config_dir}/tfvars/2-networking.auto.tfvars.json" ]]; then
    fail "2-networking outputs not found: run $0 apply 2-networking first"
  fi
  # shellcheck disable=SC2046 # one project id per word
  check_billing_room "${iac_project}" $(stage_projects "${stage}")
  terraform_init "${dir}" -input=false || fail "${PROPAGATION_HINT}"
  terraform_apply "${dir}" "${tfvars}" || fail "$(taken_id_hint "${stage}") ${PROPAGATION_HINT}"
}

cleanup_step() {
  check_identity
  find_bootstrap_project
  fetch_outputs
  stage0_moved ||
    fail "0-org-setup still uses local state, which needs the temporary project: run $0 apply 0-org-setup first"
  use_quota_project "${iac_project}" # done by apply 0-org-setup already; kept so cleanup stands alone
  if [[ "$(bootstrap_project_state)" == ACTIVE ]]; then
    echo "Deleting ${bootstrap_project}; gcloud asks for confirmation."
    run gcloud billing projects unlink "${bootstrap_project}" # its place on the billing account is needed next
    run gcloud projects delete "${bootstrap_project}"
  else
    echo "Project ${bootstrap_project} is already gone."
  fi
}

# Every step still needed, in order.
all_steps() {
  check_identity
  find_bootstrap_project
  check_project_ids
  fetch_outputs
  stage0_moved || bootstrap_project_step
  local stage
  for stage in "${STAGES[@]}"; do
    apply_step "${stage}"
    # Right after stage 0, its last user: the billing account may have no room for it and the next stages' projects.
    if [[ "${stage}" == 0-org-setup && "$(bootstrap_project_state)" == ACTIVE ]]; then
      cleanup_step
    fi
  done
}

# The step to run next, when steps run one at a time.
running_all=false
next() {
  ${running_all} || echo "Next: $0 $*"
}

# --- main -----------------------------------------------------------------------------------------------

args=()
for arg in "$@"; do
  case "${arg}" in
    --dry-run) dry_run=true ;;
    -h | --help) usage 0 ;;
    -*) echo "unknown option: ${arg}" >&2; usage ;;
    *) args+=("${arg}") ;;
  esac
done
[[ ${#args[@]} -gt 0 ]] || usage

TF="${TF:-$(command -v terraform >/dev/null && echo terraform || echo tofu)}"
[[ -n "${FAST_STAGES_DIR:-}" ]] || fetch_fabric # a new clone lacks the stages, and a pull leaves the former ones
load_config

case "${args[0]}" in
  all) [[ ${#args[@]} -eq 1 ]] || usage; running_all=true; all_steps ;;
  bootstrap-project) [[ ${#args[@]} -eq 1 ]] || usage; bootstrap_project_step ;;
  apply) [[ ${#args[@]} -eq 2 ]] || usage; apply_step "${args[1]}" ;;
  cleanup) [[ ${#args[@]} -eq 1 ]] || usage; cleanup_step ;;
  *) echo "unknown step: ${args[0]}" >&2; usage ;;
esac
