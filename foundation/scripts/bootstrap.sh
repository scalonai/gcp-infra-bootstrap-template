#!/usr/bin/env bash
# Builds the platform from config.toml, or brings it back in line with config.toml: the foundation, then
# every cluster of config.toml. Every step finds out what is already done, so run it again after a failure or
# Ctrl-C, after adding a cluster, and after teardown.sh to build a cluster or the whole organization again.
# docs/runbooks/bootstrap.md lists what must exist first and what this leaves in place.
#
#   configure    checks config.toml and writes its values into the repository, then commits and pushes
#                them to main, where CI and Argo CD read them. Refuses to drop a cluster that still runs.
#   foundation   the FAST foundation, the clusters' projects and the platform's DNS zone: fast.sh all
#   dns          the first time, prints the NS records that delegate edge.domain to the zone
#   github       the repository variables of the deploy workflow, and Argo CD's deploy keys: setup-github.sh
#   delegation   waits until the registrar delegates edge.domain to the zone
#   deploy       layers 2 and 3 of each cluster: runs the terraform-deploy workflow on main and follows it
#   platform     waits until every Argo CD application of each cluster is Synced and Healthy, and its edge
#                serves HTTPS
#
# --cluster <key> limits the deploy and platform steps to that cluster of config.toml; the others are left
# alone.
#
# It stops for you to confirm the commit and the push, each foundation plan, and the deletion of FAST's
# temporary project. The first time, add the NS records it prints while the github step runs; it waits
# for them before the deploy. A production environment with required reviewers waits for your approval
# on GitHub.
#
# Sign in first, as a member of organization.admin_group in config.toml:
#   gcloud auth login <you>@<domain>
#   gcloud auth application-default login
#   gh auth login
#
# Usage: foundation/scripts/bootstrap.sh [--from configure|foundation|dns|github|delegation|deploy|platform]
#                                        [--cluster <key>]
set -euo pipefail
# shellcheck source=foundation/scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

readonly STEPS=(configure foundation dns github delegation deploy platform)
readonly SCRIPTS="${ROOT}/foundation/scripts"
readonly CONFIGURE="${SCRIPTS}/configure.py"
readonly CLUSTER_TFVARS_DIR="${ROOT}/infra/envs/prod/clusters"
readonly WORKFLOW="terraform-deploy.yml"
readonly ARGOCD_NAMESPACE="argocd"
readonly POLL_SECONDS="${BOOTSTRAP_POLL_SECONDS:-30}"
# How long the platform step waits for the applications and the edge certificate.
readonly PLATFORM_TIMEOUT_SECONDS="${BOOTSTRAP_PLATFORM_TIMEOUT_SECONDS:-3600}"

usage() {
  sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//p;}' "$0" >&2
  exit 2
}

step() {
  printf '\n==> %s\n' "$*"
}

confirm() {
  local answer=""
  read -r -p "$1 [y/N] " answer || true
  [[ "${answer}" == [yY] || "${answer}" == [yY][eE][sS] ]]
}

git_root() {
  git -C "${ROOT}" "$@"
}

# --- configure ------------------------------------------------------------------------------------------

config_path() {
  local config
  config="$(python3 "${CONFIGURE}" --paths | head -n 1)" || exit 1
  [[ "${config}" == /* ]] || config="${ROOT}/${config}"
  printf '%s\n' "${config}"
}

# The settings of config.toml that still have the template's example values, one per line: they are valid, but
# nobody's.
example_settings() {
  python3 - "$(config_path)" <<'PYTHON'
import sys, tomllib

EXAMPLES = {
    "organization": {"domain": "example.com", "id": 123456789012, "customer_id": "C0000000",
                     "billing_account": "000000-000000-000000", "admin_group": "gcp-organization-admins@example.com"},
    "projects": {"prefix": "example"},
    "github": {"repository": "your-org/your-repo"},
    "edge": {"domain": "infra.example.com"},
}
config = tomllib.load(open(sys.argv[1], "rb"))
for section, settings in EXAMPLES.items():
    for name, example in settings.items():
        if config[section][name] == example:
            print(f"{section}.{name}")
PYTHON
}

# organization.domain, read before configure.py has written config.toml's values: setting needs them written.
config_domain() {
  local config
  config="$(config_path)" || exit 1
  python3 -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["organization"]["domain"])' \
    "${config}" || fail "cannot read organization.domain from ${config}"
}

# The quoted value of a top-level `name = "value"` line of a tfvars file.
tfvars_string() {
  sed -n "s/^$2 *= *\"\(.*\)\"\$/\1/p" "$1" | head -n 1
}

# configure.py deletes the files of a cluster whose table left config.toml, and the next foundation apply
# deletes its project: never while the cluster still runs, which would leave its state and load balancer behind.
check_removed_clusters() {
  local keys tfvars key project cluster found
  keys="$(python3 "${CONFIGURE}" --clusters)" || exit 1
  for tfvars in "${CLUSTER_TFVARS_DIR}"/*.tfvars; do
    [[ -f "${tfvars}" ]] || continue
    found=""
    key="$(basename "${tfvars}" .tfvars)"
    ! grep -qxF -- "${key}" <<<"${keys}" || continue
    project="$(tfvars_string "${tfvars}" project_id)"
    cluster="$(tfvars_string "${tfvars}" cluster_name)"
    [[ -n "${project}" && -n "${cluster}" ]] || fail "cannot read project_id and cluster_name from ${tfvars}"
    # A project that is gone, or not ours to see, holds no cluster; an active one must answer.
    if [[ "$(gcloud projects describe "${project}" --format='value(lifecycleState)' 2>/dev/null </dev/null)" == \
      ACTIVE ]]; then
      found="$(gcloud container clusters list --project="${project}" --filter="name=${cluster}" \
        --format='value(name)' </dev/null)" || fail "cannot tell whether cluster ${cluster} still runs in ${project}"
    fi
    [[ -z "${found}" ]] || fail "config.toml no longer has [clusters.${key}], but cluster ${cluster} still runs \
in ${project}: put the table back, take the cluster down with foundation/scripts/teardown.sh ${key}, then remove it"
    echo "Cluster ${key} is gone: its files and project go too."
  done
}

# Checks main against GitHub, then writes config.toml's values into the repository.
write_configuration() {
  step "configure: config.toml"
  local branch
  branch="$(git_root branch --show-current)"
  [[ "${branch}" == main ]] ||
    fail "check out main (this is ${branch:-a detached HEAD}): the deploy workflow and Argo CD read main"
  git_root fetch --quiet origin main || fail "cannot fetch main from origin"
  [[ "$(git_root rev-list --count HEAD..origin/main)" == 0 ]] || fail "main is behind origin/main: git pull --rebase"

  managed=()
  local path
  while IFS= read -r path; do
    managed+=("${path}")
  done < <(python3 "${CONFIGURE}" --paths)
  # Whatever else changed in these folders would go out in the same commit.
  local others
  others="$(git_root status --porcelain -- "${managed[@]:1}")"
  [[ -z "${others}" ]] ||
    fail "commit or stash these changes first; configure.py writes into the same folders:"$'\n'"${others}"
  python3 "${CONFIGURE}" --clusters >/dev/null || exit 1 # checks config.toml, writes nothing
  local examples
  examples="$(example_settings)" || fail "cannot read config.toml"
  [[ -z "${examples}" ]] || fail "config.toml still has the template's example values: ${examples//$'\n'/, }"
  check_sign_ins "$(config_domain)"
  check_removed_clusters
  python3 "${CONFIGURE}" >/dev/null || exit 1
  load_settings
  echo "config.toml is valid."
}

# The commit of config.toml's values, and every local commit GitHub does not have yet.
publish_configuration() {
  local repository origin
  repository="$(setting github.repository)"
  origin="$(git_root remote get-url origin)"
  case "${origin%.git}" in
    *"github.com:${repository}" | *"github.com/${repository}") ;;
    *) fail "origin is ${origin}, but github.repository in config.toml is ${repository}" ;;
  esac
  if [[ -n "$(git_root status --porcelain -- "${managed[@]}")" ]]; then
    git_root status --short -- "${managed[@]}"
    confirm "Commit config.toml and the values it wrote?" || fail "stopped before the commit"
    # A new cluster's files are untracked, which a commit of paths alone leaves out.
    git_root add --all -- "${managed[@]}" || fail "cannot stage config.toml and the values it wrote"
    git_root commit --quiet -m "chore: apply config.toml" -- "${managed[@]}" || fail "the commit failed"
  fi
  if [[ "$(git_root rev-list --count origin/main..HEAD)" != 0 ]]; then
    git_root --no-pager log --oneline origin/main..HEAD
    confirm "Push these commits to main on GitHub? CI and Argo CD only see what is pushed." ||
      fail "stopped before the push"
    git_root push --quiet origin HEAD:main || fail "the push failed"
  fi
  echo "main on GitHub has the configuration."
}

# --- sign-ins --------------------------------------------------------------------------------------------

check_sign_ins() {
  gcloud_account "$1" >/dev/null
  gh auth status --hostname github.com >/dev/null 2>&1 || fail "gh is not signed in: gh auth login"
}

# --- foundation, dns, github, delegation -----------------------------------------------------------------

foundation_step() {
  step "foundation: FAST"
  "${SCRIPTS}/fast.sh" all
}

dns_step() {
  step "dns: the delegation of $(setting edge.domain)"
  local status=0
  "${SCRIPTS}/setup-dns.sh" || status=$?
  case "${status}" in
    0) ;;
    3) echo "Carrying on meanwhile: the delegation step waits for these records." ;;
    *) exit "${status}" ;;
  esac
}

github_step() {
  step "github: $(setting github.repository)"
  "${SCRIPTS}/setup-github.sh"
}

delegation_step() {
  step "delegation: $(setting edge.domain)"
  "${SCRIPTS}/setup-dns.sh" --wait
}

# --- deploy ---------------------------------------------------------------------------------------------

# The quota the selected cluster needs at its largest, upgrades included (the node pool surges one node per
# zone): a node the autoscaler cannot create leaves pods pending with no error in sight. Only warns: what else
# the project uses is not counted.
check_quota() {
  local project region zones nodes machine vcpus family disk_gb quotas zone
  project="$(cluster_setting projects.cluster_id)"
  region="$(cluster_setting location.region)"
  zones=1
  [[ "$(cluster_setting location.cluster_type)" == zonal ]] || zones=3 # GKE's default for a regional cluster
  nodes=$((zones * ($(cluster_setting cluster.max_nodes_per_zone) + 1)))
  machine="$(cluster_setting cluster.machine_type)"
  disk_gb="$(cluster_setting cluster.node_disk_gb)"
  zone="$(cluster_setting location.zone)"
  [[ "${zone}" == "${region}-"* ]] || zone="${region}-a" # a multi-zone cluster's zone setting is unused
  vcpus="$(gcloud compute machine-types describe "${machine}" --project="${project}" \
    --zone="${zone}" --format='value(guestCpus)' 2>/dev/null)" || return 0
  quotas="$(gcloud compute regions describe "${region}" --project="${project}" --format=json 2>/dev/null)" ||
    return 0
  family="$(tr '[:lower:]' '[:upper:]' <<<"${machine%%-*}")_CPUS"
  python3 -c '
import json, sys
quotas = {q["metric"]: q["limit"] for q in json.load(sys.stdin)["quotas"]}
project, nodes, vcpus, disk_gb, family = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), sys.argv[5]
needs = {"CPUS": nodes * vcpus, family: nodes * vcpus, "SSD_TOTAL_GB": nodes * disk_gb}
short = [f"{m} {needs[m]:g} > {quotas[m]:g}" for m in dict.fromkeys(needs) if m in quotas and needs[m] > quotas[m]]
if short:
    print(f"warning: at {nodes} nodes, upgrades included, the cluster needs more than the quota of {project}: "
          + ", ".join(short) + ". Lower cluster.max_nodes_per_zone in config.toml, or ask for more at "
          + f"https://console.cloud.google.com/iam-admin/quotas?project={project}")
' "${project}" "${nodes}" "${vcpus}" "${disk_gb}" "${family}" <<<"${quotas}"
}

deploy_step() {
  local key
  step "deploy: layers 2 and 3 of ${selected//$'\n'/, }"
  for key in ${selected}; do
    select_cluster "${key}"
    check_quota
  done
  if [[ -n "${only}" ]]; then
    run_workflow "$(setting github.repository)" "${WORKFLOW}" -f "cluster=${only}"
  else
    run_workflow "$(setting github.repository)" "${WORKFLOW}" # every cluster
  fi
}

# --- platform -------------------------------------------------------------------------------------------

# One line on the Argo CD applications; succeeds once every one is Synced and Healthy. Status 2: give up.
applications_ready() {
  local endpoint="$1" response status
  response="$(api_request GET \
    "https://${endpoint}/apis/argoproj.io/v1alpha1/namespaces/${ARGOCD_NAMESPACE}/applications")" || return 1
  status="$(response_status "${response}")"
  case "${status}" in
    200) ;;
    401 | 403) echo "error: your account may not read Argo CD applications (HTTP ${status})" >&2; return 2 ;;
    *) echo "the cluster answered HTTP ${status} for the Argo CD applications"; return 1 ;;
  esac
  response_body "${response}" | python3 -c '
import json, sys
apps = json.load(sys.stdin).get("items", [])

def state(app):
    status = app.get("status", {})
    return status.get("sync", {}).get("status", "Unknown"), status.get("health", {}).get("status", "Unknown")

waiting = sorted(app["metadata"]["name"] + " (" + "/".join(state(app)) + ")"
                 for app in apps if state(app) != ("Synced", "Healthy"))
if not apps:
    print("no Argo CD applications yet")
elif waiting:
    print(f"{len(apps) - len(waiting)} of {len(apps)} applications Synced and Healthy; waiting for", ", ".join(waiting))
else:
    print(f"All {len(apps)} Argo CD applications are Synced and Healthy.")
sys.exit(0 if apps and not waiting else 1)'
}

# Succeeds once https://<the cluster's domain> answers with a valid certificate: the load balancer, DNS
# records and certificate are in place. The platform itself serves nothing there, so 404 is the expected answer.
edge_ready() {
  local status
  status="$(curl --silent --output /dev/null --max-time "${REQUEST_TIMEOUT_SECONDS}" --write-out '%{http_code}' \
    "https://$(cluster_setting edge.domain)/")" || return 1
  [[ "${status}" =~ ^[1-4][0-9][0-9]$ ]]
}

# Succeeds once the cluster's Argo CD UI sends visitors to Google sign-in, as Identity-Aware Proxy does.
ui_behind_sign_in() {
  local answer
  answer="$(curl --silent --output /dev/null --max-time "${REQUEST_TIMEOUT_SECONDS}" \
    --write-out '%{http_code} %{redirect_url}' "https://argocd.$(cluster_setting edge.domain)/")" || return 1
  [[ "${answer}" == "302 https://accounts.google.com/"* ]]
}

# Runs a check until it succeeds twice in a row, so that a passing moment mid-rollout does not count, and
# prints its report whenever that changes. A check that exits with status 2 or more stops everything.
wait_for() {
  local what="$1" deadline="$2" passes=0 report last="" status
  shift 2
  while :; do
    status=0
    report="$("$@")" || status=$?
    ((status < 2)) || exit "${status}"
    if [[ -n "${report}" && "${report}" != "${last}" ]]; then
      echo "${report}"
      last="${report}"
    fi
    if ((status == 0)); then
      passes=$((passes + 1))
      ((passes < 2)) || return 0
    else
      passes=0
    fi
    ((SECONDS < deadline)) || fail "${what} not ready after ${PLATFORM_TIMEOUT_SECONDS} seconds: run this \
script again with --from platform to keep waiting"
    sleep "${POLL_SECONDS}"
  done
}

platform_step() {
  local key endpoint domain deadline
  for key in ${selected}; do
    select_cluster "${key}"
    step "platform: Argo CD applications and the edge of cluster ${key}"
    deadline=$((SECONDS + PLATFORM_TIMEOUT_SECONDS))
    domain="$(cluster_setting edge.domain)"
    endpoint="$(cluster_endpoint)" || exit 1
    wait_for "the Argo CD applications are" "${deadline}" applications_ready "${endpoint}"
    echo "Waiting for https://${domain} to serve its certificate."
    wait_for "https://${domain} is" "${deadline}" edge_ready
    if [[ "$(cluster_setting access.ui)" == iap ]]; then
      wait_for "Google sign-in in front of the UIs is" "${deadline}" ui_behind_sign_in
    fi
  done
}

# --- summary --------------------------------------------------------------------------------------------

summary() {
  local key domain project password
  step "The platform is up."
  for key in ${selected}; do
    select_cluster "${key}"
    domain="$(cluster_setting edge.domain)"
    project="$(cluster_setting projects.cluster_id)"
    password="foundation/scripts/argocd-password.sh"
    [[ -z "${only}" && "${selected}" != *$'\n'* ]] || password+=" --cluster ${key}"
    echo "Cluster ${key} ($(cluster_setting cluster.name)):"
    if [[ "$(cluster_setting access.ui)" == iap ]]; then
      echo "  Argo CD  https://argocd.${domain}   admin password: ${password}"
      echo "  Grafana  https://grafana.${domain}  admin password: Secret Manager, project ${project}, secret platform-grafana-admin"
      [[ "$(cluster_setting monitoring.kiali)" != true ]] || echo "  Kiali    https://kiali.${domain}"
    else
      echo "  The UIs are internal (access.ui = \"$(cluster_setting access.ui)\" in config.toml)."
    fi
  done
  echo
  echo "Once per organization, if not done yet: turn on the billing export (docs/runbooks/bootstrap.md, \"Billing export\")."
}

# --- main -----------------------------------------------------------------------------------------------

from="${STEPS[0]}"
only="" # --cluster
while [[ $# -gt 0 ]]; do
  case "$1" in
    --from) [[ $# -ge 2 ]] || usage; from="$2"; shift 2 ;;
    --cluster) [[ $# -ge 2 && -n "$2" ]] || usage; only="$2"; shift 2 ;;
    *) usage ;;
  esac
done
known=false
for name in "${STEPS[@]}"; do
  [[ "${name}" != "${from}" ]] || known=true
done
${known} || { echo "unknown step: ${from}" >&2; usage; }

for tool in git gh gcloud python3 curl dig; do
  command -v "${tool}" >/dev/null || fail "${tool} is not installed"
done
# Before anything is written: config.toml as it stands has the cluster --cluster names.
if [[ -n "${only}" ]]; then
  keys="$(python3 "${CONFIGURE}" --clusters)" || exit 1
  grep -qxF -- "${only}" <<<"${keys}" ||
    fail "config.toml has no cluster '${only}'; its clusters are: ${keys//$'\n'/, }"
fi

# The clusters the deploy and platform steps work on, one key per line.
select_clusters() {
  if [[ -n "${only}" ]]; then
    select_cluster "${only}"
    selected="${only}"
  else
    selected="$(cluster_keys)"
  fi
}

started=false
for name in "${STEPS[@]}"; do
  [[ "${name}" != "${from}" ]] || started=true
  ${started} || continue
  case "${name}" in
    configure)
      write_configuration
      select_clusters
      publish_configuration
      ;;
    *)
      if [[ -z "${settings:-}" ]]; then
        load_settings
        select_clusters
        check_sign_ins "$(setting organization.domain)"
      fi
      "${name}_step"
      ;;
  esac
done
summary
