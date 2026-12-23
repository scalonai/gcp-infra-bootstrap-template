#!/usr/bin/env bash
# Takes one cluster down, or, with --all, everything the platform built in the organization.
#
# teardown.sh [<key>] deletes the cluster of config.toml's [clusters.<key>] table (optional while there is
# only one) and everything layers 2 and 3 built with it: the edge (load balancer, address, certificate, Cloud
# Armor policy, DNS records), the registry caches, Backup for GKE with its backups, the platform's secrets in
# Secret Manager, and the volumes of the platform's data. It keeps the foundation (projects, network, DNS zone,
# CI identities), the other clusters, the GitHub settings and Argo CD's deploy key:
# foundation/scripts/bootstrap.sh --cluster <key> builds the cluster again, and nothing changes at the
# registrar. To remove the cluster for good, delete its table from config.toml afterwards and run
# foundation/scripts/bootstrap.sh, which deletes its project.
#
#   1. stops Argo CD, so that it puts nothing back;
#   2. deletes the Gateway of the edge, and waits until GKE has deleted the load balancer it made for it;
#   3. deletes the Services behind network endpoint groups, and waits until those groups are gone;
#   4. deletes the Backup for GKE backups, without which the backup plan cannot be deleted;
#   5. runs the terraform-destroy workflow on main: it destroys layer 2 and forgets layer 3, whose
#      resources lived in the cluster;
#   6. deletes the disks the cluster's volumes leave behind (the platform's storage class retains them).
#
# teardown.sh --all deletes every project of config.toml, and with them everything in them: the clusters,
# the network and its DNS zone, the audit logs (with their retention), the billing export's dataset, the
# Terraform state and the CI identities. Also FAST's folders and the organization's log sinks into those
# projects, the GitHub variables and deploy keys, and the foundation's files on this machine. It keeps the
# organization's IAM policy, org policies, custom roles, custom constraints, tags and essential contacts:
# the next bootstrap.sh adopts them. That one needs a new projects.prefix in config.toml (a deleted project
# keeps its id), the NS records at the registrar again, and the billing export again.
#
#   1. takes GitHub's deploy workflows offline, and gives the admin group back the organization roles FAST
#      moves to its service accounts, which the next first apply needs;
#   2. takes each cluster down: steps 1 to 3 above, then deletes it;
#   3. detaches the clusters' projects from the shared network, and deletes the projects, the network's
#      before the foundation's;
#   4. deletes the organization's log sinks into the deleted projects, then FAST's folders;
#   5. deletes the foundation's files on this machine;
#   6. checks that no active project remains in the organization.
#
# Each step skips what is gone already, so after a failure, run it again.
#
# Sign in first, as a member of organization.admin_group in config.toml:
#   gcloud auth login <you>@<domain>
#   gh auth login
#
# Usage: foundation/scripts/teardown.sh [<key>]
#        foundation/scripts/teardown.sh --all
set -euo pipefail
# shellcheck source=foundation/scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

readonly WORKFLOW="terraform-destroy.yml"
readonly ARGOCD_NAMESPACE="argocd"
readonly POLL_SECONDS="${TEARDOWN_POLL_SECONDS:-15}"
# How long each wait lasts: for Argo CD to stop, the load balancer to go, the groups, the backups.
readonly WAIT_SECONDS="${TEARDOWN_WAIT_SECONDS:-1200}"
# GKE's network endpoint group controller usually deletes a Service's groups within a minute or two.
readonly NEG_WAIT_SECONDS="${TEARDOWN_NEG_WAIT_SECONDS:-300}"
readonly GKEBACKUP_API="https://gkebackup.googleapis.com/v1"
readonly FAST_STAGES_DIR="${FAST_STAGES_DIR:-${ROOT}/foundation/fabric/fast/stages}"
# Where FAST's folders are defined: a folder is a directory with a .config.yaml that names it.
readonly FOLDER_DATA=("${ROOT}/foundation/data/0-org-setup/folders" "${ROOT}/foundation/data/2-project-factory/folders")
# The organization roles stage 0 takes from the admin group and gives its own service account; the next first
# apply runs as the group and needs them back (foundation/scripts/grant-bootstrap-roles.sh granted them first).
readonly REGRANTED_ROLES=(roles/logging.admin roles/iam.organizationRoleAdmin)
# The repository variables foundation/scripts/setup-github.sh sets, the one that switches workflows on first.
readonly GITHUB_VARIABLES=(GCP_WORKLOAD_IDENTITY_PROVIDER GCP_PLAN_SERVICE_ACCOUNT GCP_APPLY_SERVICE_ACCOUNT
  GCP_APPLY_ON_MERGE ARGOCD_REPOSITORY_CREDENTIALS_SECRET)

usage() {
  sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//p;}' "$0" >&2
  exit 2
}

mode=cluster
key=""
case "${1:-}" in
  "") [[ $# -eq 0 ]] || usage ;;
  --all) [[ $# -eq 1 ]] || usage; mode=all ;;
  -*) usage ;;
  *) [[ $# -eq 1 ]] || usage; key="$1" ;;
esac

step() {
  printf '\n==> %s\n' "$*"
}

# Runs a check until it succeeds; fails after the given number of seconds. Checks run with errexit off, as
# conditions do, so each exits the script itself when it cannot tell.
wait_until() {
  local what="$1" seconds="$2" deadline
  shift 2
  deadline=$((SECONDS + seconds))
  until "$@"; do
    ((SECONDS < deadline)) || fail "${what} after ${seconds} seconds: run this script again to keep waiting"
    sleep "${POLL_SECONDS}"
  done
}

# Sends a request to the cluster's API: kube <method> <path> [<body> [<content type>]]. Prints the response
# body, then the HTTP status on a line of its own.
kube() {
  local method="$1" path="$2"
  shift 2
  api_request "${method}" "https://${endpoint}${path}" "$@" || fail "cannot reach cluster ${cluster} at ${endpoint}"
}

# Fails on an HTTP status other than the ones listed: expect_status <response> <what> <status>...
expect_status() {
  local response="$1" what="$2" status
  shift 2
  status="$(response_status "${response}")"
  for allowed in "$@"; do
    [[ "${status}" != "${allowed}" ]] || return 0
  done
  fail "${what}: HTTP ${status}: $(response_body "${response}" | head -c 500)"
}

# Prints the items of a list a Python expression of this script makes from the JSON body of a response,
# bound to `doc`, one per line: json_lines <response> <expression>
json_lines() {
  response_body "$1" | python3 -c '
import json, sys
for line in eval(sys.argv[1], {"__builtins__": {}, "doc": json.load(sys.stdin)}):
    print(line)' "$2"
}

cluster_exists() {
  local found
  found="$(gcloud container clusters list --project="${project}" --filter="name=${cluster}" \
    --format='value(name)')" || fail "cannot list the clusters of ${project}"
  [[ -n "${found}" ]]
}

# --- 1. Argo CD -----------------------------------------------------------------------------------------

# Argo CD's application controller syncs and heals, its ApplicationSet controller makes applications: with
# both at zero replicas, nothing deleted below comes back.
readonly ARGOCD_CONTROLLERS=(
  "statefulsets/argocd-application-controller"
  "deployments/argocd-applicationset-controller"
)

controllers_stopped() {
  local controller response replicas
  for controller in "${ARGOCD_CONTROLLERS[@]}"; do
    response="$(kube GET "/apis/apps/v1/namespaces/${ARGOCD_NAMESPACE}/${controller}")" || exit 1
    [[ "$(response_status "${response}")" != 404 ]] || continue
    expect_status "${response}" "reading ${controller}" 200
    replicas="$(json_lines "${response}" '[doc.get("status", {}).get("replicas", 0)]')" || exit 1
    [[ "${replicas}" == 0 ]] || return 1
  done
}

stop_argocd() {
  step "Stopping Argo CD"
  local controller response
  for controller in "${ARGOCD_CONTROLLERS[@]}"; do
    response="$(kube PATCH "/apis/apps/v1/namespaces/${ARGOCD_NAMESPACE}/${controller}/scale" \
      '{"spec":{"replicas":0}}' application/merge-patch+json)" || exit 1
    expect_status "${response}" "scaling ${controller} to zero" 200 404
  done
  wait_until "Argo CD's controllers still run" "${WAIT_SECONDS}" controllers_stopped
  echo "Argo CD's controllers are stopped."
}

# --- 2. the edge's load balancer ------------------------------------------------------------------------

# Gateways of GKE's classes, as <namespace>/<name>: GKE builds a Google Cloud load balancer for each, and
# deletes it only while the cluster runs.
gke_gateways() {
  local response
  response="$(kube GET /apis/gateway.networking.k8s.io/v1/gateways)" || exit 1
  [[ "$(response_status "${response}")" != 404 ]] || return 0
  expect_status "${response}" "listing the Gateways" 200
  json_lines "${response}" \
    '[g["metadata"]["namespace"] + "/" + g["metadata"]["name"] for g in doc["items"] if g["spec"]["gatewayClassName"].startswith("gke-")]'
}

no_gke_gateways() {
  local found
  found="$(gke_gateways)" || exit 1
  [[ -z "${found}" ]]
}

delete_gateways() {
  step "Deleting the edge's load balancer"
  local gateway gateways response
  gateways="$(gke_gateways)" || exit 1
  for gateway in ${gateways}; do
    echo "Deleting Gateway ${gateway}; GKE then deletes its load balancer."
    response="$(kube DELETE "/apis/gateway.networking.k8s.io/v1/namespaces/${gateway%/*}/gateways/${gateway#*/}")" ||
      exit 1
    expect_status "${response}" "deleting Gateway ${gateway}" 200 202 404
  done
  wait_until "GKE has not deleted the load balancer" "${WAIT_SECONDS}" no_gke_gateways
  echo "The load balancer is gone."
}

# --- 3. network endpoint groups -------------------------------------------------------------------------

# GKE names this cluster in the description of its groups by the uid of the kube-system namespace.
cluster_uid() {
  local response
  response="$(kube GET /api/v1/namespaces/kube-system)" || exit 1
  expect_status "${response}" "reading the kube-system namespace" 200
  json_lines "${response}" '[doc["metadata"]["uid"]]'
}

# This cluster's network endpoint groups, as <name> <zone> lines.
endpoint_groups() {
  gcloud compute network-endpoint-groups list --project="${project}" --filter="description~${uid}" \
    --format='value(name,zone.basename())' || fail "cannot list the network endpoint groups of ${project}"
}

no_endpoint_groups() {
  local found
  found="$(endpoint_groups)" || exit 1
  [[ -z "${found}" ]]
}

delete_endpoint_groups() {
  step "Deleting the network endpoint groups"
  local service services response name zone groups
  uid="$(cluster_uid)" || exit 1
  response="$(kube GET /api/v1/services)" || exit 1
  expect_status "${response}" "listing the Services" 200
  services="$(json_lines "${response}" \
    '[s["metadata"]["namespace"] + "/" + s["metadata"]["name"] for s in doc["items"] if "cloud.google.com/neg" in s["metadata"].get("annotations", {})]')" ||
    exit 1
  for service in ${services}; do
    echo "Deleting Service ${service}; GKE then deletes its network endpoint groups."
    response="$(kube DELETE "/api/v1/namespaces/${service%/*}/services/${service#*/}")" || exit 1
    expect_status "${response}" "deleting Service ${service}" 200 202 404
  done
  if ! (wait_until "the groups remain" "${NEG_WAIT_SECONDS}" no_endpoint_groups 2>/dev/null); then
    echo "GKE left some groups behind; deleting them."
    groups="$(endpoint_groups)" || exit 1
    while read -r name zone; do
      [[ -z "${name}" ]] || gcloud compute network-endpoint-groups delete "${name}" --zone="${zone}" \
        --project="${project}" --quiet || fail "cannot delete network endpoint group ${name} in ${zone}"
    done <<<"${groups}"
  fi
  no_endpoint_groups || fail "network endpoint groups of the cluster remain in ${project}"
  echo "The network endpoint groups are gone."
}

# --- 4. Backup for GKE ----------------------------------------------------------------------------------

# The backups of the cluster's plan, as <name> <state> lines; nothing if there is no plan.
backups() {
  local response
  response="$(api_request GET "${GKEBACKUP_API}/projects/${project}/locations/${region}/backupPlans/${cluster}-stateful/backups?pageSize=1000")" ||
    fail "cannot reach the Backup for GKE API"
  [[ "$(response_status "${response}")" != 404 ]] || return 0
  expect_status "${response}" "listing the backups" 200
  json_lines "${response}" '[b["name"] + " " + b.get("state", "") for b in doc.get("backups", [])]'
}

no_backups() {
  local found
  found="$(backups)" || exit 1
  [[ -z "${found}" ]]
}

delete_backups() {
  step "Deleting the Backup for GKE backups"
  local name state response found
  found="$(backups)" || exit 1
  while read -r name state; do
    [[ -n "${name}" && "${state}" != DELETING ]] || continue
    echo "Deleting backup ${name##*/}."
    # force: with the backups of its volumes.
    response="$(api_request DELETE "${GKEBACKUP_API}/${name}?force=true")" || fail "cannot reach the Backup for GKE API"
    expect_status "${response}" "deleting backup ${name##*/}" 200 404
  done <<<"${found}"
  wait_until "backups remain" "${WAIT_SECONDS}" no_backups
  echo "No backups remain."
}

# --- 6. retained volumes --------------------------------------------------------------------------------

# The disks of the cluster's persistent volumes, as <name> <zone> <region> lines. The CSI driver names the
# volume in their description; the node's boot disks carry the cluster's labels too, but not that.
volume_disks() {
  local location
  location="$(cluster_location_flag)"
  gcloud compute disks list --project="${project}" --format='value(name,zone.basename(),region.basename())' \
    --filter="labels.goog-k8s-cluster-name=${cluster} AND labels.goog-k8s-cluster-location=${location#*=} \
AND description~'kubernetes.io/created-for/pv/name'" || fail "cannot list the disks of ${project}"
}

delete_volumes() {
  step "Deleting the volumes the cluster left"
  local disks name zone region_name
  disks="$(volume_disks)" || exit 1
  while read -r name zone region_name; do
    [[ -n "${name}" ]] || continue
    echo "Deleting disk ${name}."
    if [[ -n "${zone}" ]]; then
      gcloud compute disks delete "${name}" --zone="${zone}" --project="${project}" --quiet
    else
      gcloud compute disks delete "${name}" --region="${region_name}" --project="${project}" --quiet
    fi || fail "cannot delete disk ${name}"
  done <<<"${disks}"
  echo "No volumes of the cluster remain."
}

# --- the whole organization (--all) ---------------------------------------------------------------------

# A project's lifecycle state: ACTIVE, DELETE_REQUESTED, or nothing when it does not exist (or is not ours to
# see).
project_state() {
  gcloud projects describe "$1" --format='value(lifecycleState)' 2>/dev/null </dev/null || true
}

# Whether a project belongs to the organization, wherever it sits in its folders.
in_organization() {
  local root
  root="$(gcloud projects get-ancestors "$1" --format='value(id)' 2>/dev/null </dev/null | tail -n 1)" || return 1
  [[ "${root}" == "${org_id}" ]]
}

# The active projects a filter matches, one id per line. `gcloud projects list` lags behind changes and still
# lists a project deleted moments ago as active; `gcloud projects describe` does not lag, so it has the last word.
# A project it cannot describe counts as active.
active_projects() {
  local listed id
  listed="$(gcloud projects list --filter="$1" --format='value(projectId)' </dev/null)" || return 1
  for id in ${listed}; do
    [[ "$(project_state "${id}")" == DELETE_REQUESTED ]] || printf '%s\n' "${id}"
  done
}

# The platform's projects, in the order they go: the clusters', then the network's, then the foundation's,
# the IaC project last as it holds the Terraform state.
platform_projects() {
  local each temporary earlier
  for each in $(cluster_keys); do
    select_cluster "${each}"
    cluster_setting projects.cluster_id
  done
  setting projects.network_id
  setting projects.audit_logs_id
  setting projects.billing_export_id
  temporary="$(setting projects.prefix)-fast-bootstrap" # fast.sh's temporary project
  printf '%s\n' "${temporary}"
  earlier="$(bootstrap_projects "${org_id}")" || fail "cannot list the projects of organization ${org_id}"
  for each in ${earlier}; do
    [[ "${each}" == "${temporary}" ]] || printf '%s\n' "${each}" # made under an earlier projects.prefix
  done
  setting projects.iac_id
}

delete_project() {
  local id="$1" state
  state="$(project_state "${id}")"
  case "${state}" in
    "") echo "Project ${id} does not exist." ;;
    DELETE_REQUESTED) echo "Project ${id} is deleted already." ;;
    ACTIVE)
      in_organization "${id}" || fail "project ${id} is not in organization ${org_id}: it was not deleted"
      echo "Deleting project ${id}."
      gcloud projects delete "${id}" --quiet </dev/null || fail "cannot delete project ${id}"
      ;;
    *) fail "project ${id} is ${state}" ;;
  esac
}

offline_github() {
  step "Taking GitHub's deploy workflows offline"
  local existing name keys id title project each
  existing="$(gh variable list --repo "${repository}" --json name --jq '.[].name')" ||
    fail "cannot list the variables of ${repository}"
  for name in "${GITHUB_VARIABLES[@]}"; do
    if grep -qFx "${name}" <<<"${existing}"; then
      gh variable delete "${name}" --repo "${repository}" || fail "cannot delete variable ${name}"
    fi
  done
  keys="$(gh repo deploy-key list --repo "${repository}" --json id,title --jq '.[] | "\(.id) \(.title)"')" ||
    fail "cannot list the deploy keys of ${repository}"
  for each in $(cluster_keys); do
    select_cluster "${each}"
    project="$(cluster_setting projects.cluster_id)"
    while read -r id title; do
      if [[ "${title}" == "argocd (${project})" ]]; then
        gh repo deploy-key delete "${id}" --repo "${repository}" || fail "cannot delete deploy key ${title}"
      fi
    done <<<"${keys}"
  done
  echo "The deploy workflows are offline, and Argo CD's deploy keys are gone."
}

regrant_roles() {
  local role
  for role in "${REGRANTED_ROLES[@]}"; do
    gcloud organizations add-iam-policy-binding "${org_id}" --member="group:${admin_group}" --role="${role}" \
      --condition=None --quiet >/dev/null </dev/null || fail "cannot grant ${role} to ${admin_group}"
  done
  echo "${admin_group} has ${REGRANTED_ROLES[*]} on the organization again."
}

# Steps 1 to 3 of a single cluster's teardown, then the cluster itself. Its project goes next, and with it
# the rest; deleting the cluster first lets GKE remove what it made in the shared network.
delete_cluster() {
  select_cluster "$1"
  project="$(cluster_setting projects.cluster_id)"
  cluster="$(cluster_setting cluster.name)"
  region="$(cluster_setting location.region)"
  step "Cluster ${cluster} in ${project}"
  if [[ "$(project_state "${project}")" != ACTIVE ]]; then
    echo "Project ${project} is gone already."
    return
  fi
  if ! cluster_exists; then
    echo "Cluster ${cluster} is gone already."
    return
  fi
  endpoint="$(cluster_endpoint)" || exit 1
  stop_argocd
  delete_gateways
  delete_endpoint_groups
  echo "Deleting cluster ${cluster}; this takes several minutes."
  gcloud container clusters delete "${cluster}" --project="${project}" "$(cluster_location_flag)" --quiet </dev/null ||
    fail "cannot delete cluster ${cluster}"
}

# A host project keeps a lien while it shares its network, and a service project cannot leave the network
# while it holds resources on it: so the clusters go first, then the attachments, then the projects.
release_shared_network() {
  local host="$1" attached id
  [[ "$(project_state "${host}")" == ACTIVE ]] || return 0
  attached="$(gcloud compute shared-vpc list-associated-resources "${host}" --format='value(id)' </dev/null)" ||
    fail "cannot list the projects attached to ${host}"
  for id in ${attached}; do
    echo "Detaching ${id} from the shared network of ${host}."
    gcloud compute shared-vpc associated-projects remove "${id}" --host-project="${host}" </dev/null ||
      fail "cannot detach ${id} from ${host}"
  done
  if [[ "$(gcloud compute project-info describe --project="${host}" --format='value(xpnProjectStatus)' </dev/null)" == HOST ]]; then
    echo "Ending ${host}'s role as the shared network's host."
    gcloud compute shared-vpc disable "${host}" </dev/null || fail "cannot stop ${host} hosting a shared network"
  fi
}

# The organization's log sinks whose destination is in one of the platform's projects.
delete_sinks() {
  step "The organization's log sinks into the deleted projects"
  local sinks name destination id
  sinks="$(gcloud logging sinks list --organization="${org_id}" --format='value(name,destination)' </dev/null)" ||
    fail "cannot list the log sinks of organization ${org_id}"
  while read -r name destination; do
    [[ -n "${name}" ]] || continue
    for id in ${projects}; do
      if [[ "${destination}" == *"/projects/${id}/"* || "${destination}" == "storage.googleapis.com/${id}-"* ]]; then
        echo "Deleting sink ${name} (${destination})."
        gcloud logging sinks delete "${name}" --organization="${org_id}" --quiet </dev/null ||
          fail "cannot delete sink ${name}"
        break
      fi
    done
  done <<<"${sinks}"
}

# FAST's folders as paths of display names, the deepest first: Networking/Production before Networking.
fast_folders() {
  python3 - "${FOLDER_DATA[@]}" <<'PYTHON'
import re, sys
from pathlib import Path

PARENT_KEY = "$folder_ids:"

def field(config: str, name: str) -> str:
    match = re.search(rf"^{name}:\s*(.+?)\s*$", config, re.MULTILINE)
    return match.group(1).strip("'\"") if match else ""

# FAST's key of each folder, its path in the data, to its display name and its parent's key. A folder's parent
# is the one its file names, in either stage's data, or else the folder its own is in.
folders = {}
for root in map(Path, sys.argv[1:]):
    for file in root.rglob(".config.yaml"):
        folder, config = file.parent.relative_to(root), file.read_text()
        above = "" if folder.parent == Path(".") else PARENT_KEY + folder.parent.as_posix()
        folders[folder.as_posix()] = (field(config, "name") or folder.name, field(config, "parent") or above)

def path(key: str) -> str:
    name, parent = folders[key]
    if not parent:
        return name
    if not parent.startswith(PARENT_KEY) or parent.removeprefix(PARENT_KEY) not in folders:
        sys.exit(f"folder {key} has an unknown parent: {parent}")
    return f"{path(parent.removeprefix(PARENT_KEY))}/{name}"

for each in sorted(set(map(path, folders)), key=lambda p: (-p.count("/"), p)):
    print(each)
PYTHON
}

# The id of the active folder at a path of display names under the organization, or nothing.
folder_id() {
  local parent="--organization=${org_id}" name id="" names
  IFS=/ read -r -a names <<<"$1"
  for name in "${names[@]}"; do
    id="$(gcloud resource-manager folders list "${parent}" --filter="displayName=\"${name}\"" \
      --format='value(name.basename())' </dev/null)" || fail "cannot list the folders under ${parent#--}"
    [[ -n "${id}" ]] || return 0
    parent="--folder=${id}"
  done
  printf '%s\n' "${id}"
}

delete_folders() {
  step "FAST's folders"
  local path id holds inside
  while IFS= read -r path; do
    id="$(folder_id "${path}")" || exit 1
    if [[ -z "${id}" ]]; then
      echo "Folder ${path} does not exist."
      continue
    fi
    holds="$(active_projects "parent.id=${id} AND lifecycleState=ACTIVE")" ||
      fail "cannot list the projects of folder ${path}"
    inside="$(gcloud resource-manager folders list --folder="${id}" --format='value(displayName)' </dev/null)" ||
      fail "cannot list the folders of folder ${path}"
    [[ -z "${inside}" ]] || holds+="${holds:+$'\n'}${inside}"
    if [[ -n "${holds}" ]]; then
      echo "warning: folder ${path} is kept: it still holds ${holds//$'\n'/, }" >&2
      continue
    fi
    echo "Deleting folder ${path}."
    gcloud resource-manager folders delete "${id}" --quiet </dev/null || fail "cannot delete folder ${path}"
  done <<<"${folders}"
}

# What the foundation leaves on this machine: FAST's outputs, the files fast.sh links into the stages, their
# Terraform state and working folders. With them, the next fast.sh would take the deleted foundation for the
# current one.
delete_local_state() {
  step "The foundation's files on this machine"
  local outputs dir
  outputs="$(fast_config_dir)"
  rm -rf "${outputs:?}"
  for dir in "${FAST_STAGES_DIR}"/0-org-setup "${FAST_STAGES_DIR}"/2-networking "${FAST_STAGES_DIR}"/2-project-factory \
    "${ROOT}"/infra/envs/prod/1-project "${ROOT}"/infra/envs/prod/2-cluster "${ROOT}"/infra/envs/prod/3-bootstrap; do
    [[ -d "${dir}" ]] || continue
    rm -rf "${dir:?}/.terraform"
    rm -f "${dir:?}"/[0-9]-*-providers.tf "${dir:?}"/*.auto.tfvars "${dir:?}"/*.auto.tfvars.json \
      "${dir:?}"/terraform.tfstate "${dir:?}"/terraform.tfstate.backup "${dir:?}"/*.tfplan "${dir:?}"/tfplan
  done
  gcloud config unset project >/dev/null 2>&1 </dev/null || true
  echo "Removed ${outputs} and the Terraform files of every stage and layer."
}

# Succeeds when no active project remains in the organization; lists those that do.
check_nothing_remains() {
  step "What remains in organization ${org_id}"
  local id listed remaining=""
  listed="$(active_projects 'lifecycleState=ACTIVE')" ||
    fail "cannot list the projects"
  for id in ${listed}; do
    ! in_organization "${id}" || remaining+="  ${id}"$'\n'
  done
  if [[ -n "${remaining}" ]]; then
    printf '%s\n%s' "These projects remain, and this platform did not make them: delete them by hand if they \
should go:" "${remaining}" >&2
    return 1
  fi
  echo "No projects remain in organization ${org_id}."
}

teardown_all() {
  local domain each id
  org_id="$(setting organization.id)"
  domain="$(setting organization.domain)"
  admin_group="$(setting organization.admin_group)"
  projects="$(platform_projects)" || exit 1
  folders="$(fast_folders)" || fail "cannot work out FAST's folders from foundation/data: nothing was deleted"
  cat <<EOF
This deletes everything the platform built in organization ${domain} (${org_id}): every cluster, and the
projects ${projects//$'\n'/, }, with all they hold: the network, the DNS zone, the audit logs, the billing
export's data, the Terraform state. It keeps the organization's IAM policy, org policies, custom roles,
constraints, tags and contacts. Rebuilding takes a new projects.prefix in config.toml.
EOF
  read -r -p "Type the organization's domain to go on: " answer || true
  [[ "${answer:-}" == "${domain}" ]] || fail "'${answer:-}' is not ${domain}: nothing was deleted"

  offline_github
  regrant_roles
  for each in $(cluster_keys); do
    delete_cluster "${each}"
  done
  step "The projects"
  release_shared_network "$(setting projects.network_id)"
  for id in ${projects}; do
    delete_project "${id}"
  done
  delete_sinks
  delete_folders
  delete_local_state
  check_nothing_remains || fail "the platform is gone, but organization ${org_id} still has projects"
  step "Organization ${org_id} has nothing of the platform left."
  echo "To build it again: set a new projects.prefix in config.toml, then run foundation/scripts/bootstrap.sh."
  echo "It prints new NS records for the registrar; the billing export needs turning on again too."
}

# --- one cluster ----------------------------------------------------------------------------------------

teardown_cluster() {
  select_cluster "${key}"
  project="$(cluster_setting projects.cluster_id)"
  cluster="$(cluster_setting cluster.name)"
  region="$(cluster_setting location.region)"

  cat <<EOF
This deletes cluster ${cluster} in ${project}, with its edge, registry caches, backups, platform secrets and
the volumes of its data. It keeps the foundation, the DNS zone of $(setting edge.domain), the other clusters
and the GitHub settings; foundation/scripts/bootstrap.sh --cluster ${cluster_key} builds the cluster again.
EOF
  read -r -p "Type the cluster's name to go on: " answer || true
  [[ "${answer:-}" == "${cluster}" ]] || fail "'${answer:-}' is not ${cluster}: nothing was deleted"

  if cluster_exists; then
    endpoint="$(cluster_endpoint)" || exit 1
    stop_argocd
    delete_gateways
    delete_endpoint_groups
  else
    echo "Cluster ${cluster} is gone already: nothing to stop in it."
  fi
  delete_backups
  step "Destroying layer 2 and forgetting layer 3"
  run_workflow "${repository}" "${WORKFLOW}" -f "cluster=${cluster}"
  ! cluster_exists || fail "cluster ${cluster} still exists after ${WORKFLOW}"
  delete_volumes

  step "Cluster ${cluster} is gone."
  echo "To build it again: foundation/scripts/bootstrap.sh --cluster ${cluster_key}"
  echo "To remove it for good: delete [clusters.${cluster_key}] from config.toml, then run foundation/scripts/bootstrap.sh."
}

# --- main -----------------------------------------------------------------------------------------------

for tool in gh gcloud python3 curl; do
  command -v "${tool}" >/dev/null || fail "${tool} is not installed"
done
load_settings
gcloud_account "$(setting organization.domain)" >/dev/null
gh auth status --hostname github.com >/dev/null 2>&1 || fail "gh is not signed in: gh auth login"
repository="$(setting github.repository)"

if [[ "${mode}" == all ]]; then
  teardown_all
else
  teardown_cluster
fi
