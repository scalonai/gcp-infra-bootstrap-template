# Shared helpers for foundation/scripts/*.sh. Source it; do not run it.

readonly ROOT="$(git rev-parse --show-toplevel)"

fail() {
  echo "error: $*" >&2
  exit 1
}

# Google's Cloud Foundation Fabric, a Git submodule (foundation/scripts/fabric.sh).
readonly FABRIC_PATH="foundation/fabric"

# Fetches the commit of Fabric this repository records. Does nothing, offline too, when it is there.
fetch_fabric() {
  [[ "$(git -C "${ROOT}" ls-files --stage -- "${FABRIC_PATH}")" == "160000 "* ]] ||
    fail "Git records no submodule in ${FABRIC_PATH}: was this repository made without Git, from a ZIP file?"
  git -C "${ROOT}" submodule --quiet update --init -- "${FABRIC_PATH}" >&2 ||
    fail "cannot fetch ${FABRIC_PATH} from GitHub"
}

# Reads config.toml. Fails if a value is missing or invalid, or has not been written to the files that use it.
load_settings() {
  command -v python3 >/dev/null || fail "python3 is not installed"
  settings="$(python3 "${ROOT}/foundation/scripts/configure.py" --list)" || exit 1
}

# The value of a setting of config.toml, or of one derived from it, e.g. setting organization.id.
setting() {
  local line
  while IFS= read -r line; do
    if [[ "${line}" == "$1="* ]]; then
      printf '%s\n' "${line#*=}"
      return
    fi
  done <<<"${settings}"
  fail "unknown setting $1"
}

# --- clusters ---------------------------------------------------------------------------------------------

# The key of the cluster that cluster_setting reads, in config.toml; select_cluster sets it.
cluster_key=""

# Each cluster's key, one per line, in config.toml's order.
cluster_keys() {
  local line
  while IFS= read -r line; do
    if [[ "${line}" == clusters.*.cluster.key=* ]]; then
      printf '%s\n' "${line#*=}"
    fi
  done <<<"${settings}"
}

# Picks the cluster to work on: the key given, or the only cluster when config.toml has a single one.
#   select_cluster [<key>]
select_cluster() {
  local keys
  keys="$(cluster_keys)"
  if [[ -n "${1:-}" ]]; then
    grep -qxF -- "$1" <<<"${keys}" || fail "config.toml has no cluster '$1'; its clusters are: ${keys//$'\n'/, }"
    cluster_key="$1"
  elif [[ -z "${keys}" ]]; then
    fail "config.toml has no clusters: add a [clusters.<key>] table"
  elif [[ "${keys}" != *$'\n'* ]]; then
    cluster_key="${keys}"
  else
    fail "config.toml has several clusters: name one with --cluster <key> (${keys//$'\n'/, })"
  fi
}

# The value of a setting of the selected cluster, e.g. cluster_setting cluster.name.
cluster_setting() {
  [[ -n "${cluster_key}" ]] || fail "no cluster selected for $1"
  setting "clusters.${cluster_key}.$1"
}

# Prints gcloud's active account; fails unless it is a signed-in user of the organization's domain.
gcloud_account() {
  local domain="$1" account
  command -v gcloud >/dev/null || fail "gcloud is not installed"
  account="$(gcloud config get-value account 2>/dev/null || true)"
  [[ "${account}" == *"@${domain}" ]] ||
    fail "gcloud's active account is '${account:-none}', not a ${domain} user: gcloud auth login <you>@${domain}"
  gcloud auth print-access-token >/dev/null 2>&1 ||
    fail "gcloud has no valid credentials for ${account}: gcloud auth login ${account}"
  printf '%s\n' "${account}"
}

# Where FAST writes the files later stages read (output_files.local_path in the 0-org-setup and 2-networking
# datasets, under the home folder). FAST_CONFIG_DIR overrides it (tests use it).
fast_config_dir() {
  printf '%s\n' "${FAST_CONFIG_DIR:-${HOME}/fast-config/gke-platform-bootstrap}"
}

# A project display name: 4-30 letters, digits, hyphens, single quotes, spaces or "!", ending in a letter or
# digit. Parentheses are refused with INVALID_ARGUMENT.
readonly BOOTSTRAP_PROJECT_NAME="FAST bootstrap - temporary"

# The temporary projects fast.sh made in an organization, whatever projects.prefix was then, one id per line.
# The list lags: check that one is still active before relying on it.
bootstrap_projects() {
  local listed id name
  listed="$(gcloud projects list --filter="parent.id=$1 AND lifecycleState=ACTIVE" \
    --format='value(projectId,name)' </dev/null)" || return 1
  while IFS=$'\t' read -r id name; do
    if [[ "${id}" == *-fast-bootstrap && "${name}" == "${BOOTSTRAP_PROJECT_NAME}" ]]; then
      printf '%s\n' "${id}"
    fi
  done <<<"${listed}"
}

# Runs a command that changes something, or only prints it when dry_run is true.
dry_run=false
run() {
  if ${dry_run}; then
    printf '+'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

# --- the cluster and Google's APIs, over HTTPS with gcloud's credentials -----------------------------------

readonly REQUEST_TIMEOUT_SECONDS=30

# gcloud's location flag for the selected cluster: --region=<region>, or --zone=<zone> for a single zone.
cluster_location_flag() {
  if [[ "$(cluster_setting location.cluster_type)" == "regional" ]]; then
    printf -- '--region=%s\n' "$(cluster_setting location.region)"
  else
    printf -- '--zone=%s\n' "$(cluster_setting location.cluster_zone)"
  fi
}

# The selected cluster's DNS endpoint, which takes gcloud's credentials from anywhere: no kubectl, no
# kubeconfig. Fails if the cluster does not exist. Use as: endpoint="$(cluster_endpoint)" || exit 1
cluster_endpoint() {
  local cluster project endpoint
  cluster="$(cluster_setting cluster.name)"
  project="$(cluster_setting projects.cluster_id)"
  endpoint="$(gcloud container clusters describe "${cluster}" --project="${project}" "$(cluster_location_flag)" \
    --format='value(controlPlaneEndpointsConfig.dnsEndpointConfig.endpoint)')" ||
    fail "cannot read cluster ${cluster} in ${project}: has layer 2 been applied?"
  [[ -n "${endpoint}" ]] || fail "cluster ${cluster} has no DNS endpoint"
  printf '%s\n' "${endpoint}"
}

# Sends an HTTPS request with gcloud's access token, fetched for each request because waits outlast it. The
# token reaches curl on stdin, never on a command line other local users could read. Prints the response
# body, then the HTTP status on a line of its own; fails only if the server cannot be reached.
#   api_request GET|POST|PATCH|DELETE <url> [<body> [<content type>]]
api_request() {
  local method="$1" url="$2" body="${3:-}" content_type="${4:-application/json}" token
  token="$(gcloud auth print-access-token)" || fail "gcloud has no valid credentials: gcloud auth login"
  local args=(--silent --show-error --max-time "${REQUEST_TIMEOUT_SECONDS}" --header @- --write-out '\n%{http_code}')
  [[ "${method}" == GET ]] || args+=(--request "${method}")
  [[ -z "${body}" ]] || args+=(--header "Content-Type: ${content_type}" --data "${body}")
  curl "${args[@]}" "${url}" <<<"Authorization: Bearer ${token}"
}

# The HTTP status and the body of an api_request response.
response_status() {
  printf '%s\n' "${1##*$'\n'}"
}
response_body() {
  printf '%s\n' "${1%$'\n'*}"
}

# --- GitHub Actions ---------------------------------------------------------------------------------------

readonly WORKFLOW_POLL_SECONDS="${WORKFLOW_POLL_SECONDS:-10}"
# How long to wait for GitHub to list a run just started.
readonly RUN_LISTING_TIMEOUT_SECONDS="${RUN_LISTING_TIMEOUT_SECONDS:-120}"

# Starts a workflow on main and follows its run to the end; fails if the run does.
#   run_workflow <owner>/<repository> <workflow file> [-f <input>=<value>...]
run_workflow() {
  local repository="$1" workflow="$2" since runs id="" deadline=$((SECONDS + RUN_LISTING_TIMEOUT_SECONDS))
  shift 2
  # A minute early, as this clock and GitHub's may disagree.
  since="$(python3 -c 'import datetime as d
print((d.datetime.now(d.timezone.utc) - d.timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))')"
  gh workflow run "${workflow}" --repo "${repository}" --ref main "$@" >/dev/null ||
    fail "cannot start ${workflow} in ${repository}: has foundation/scripts/setup-github.sh run?"
  while [[ -z "${id}" ]]; do
    runs="$(gh run list --repo "${repository}" --workflow "${workflow}" --event workflow_dispatch --branch main \
      --limit 10 --json databaseId,createdAt)" || fail "cannot list the runs of ${workflow}"
    id="$(python3 -c '
import json, sys
runs = [run for run in json.load(sys.stdin) if run["createdAt"] >= sys.argv[1]]
print(min(runs, key=lambda run: run["createdAt"])["databaseId"] if runs else "")' "${since}" <<<"${runs}")"
    [[ -z "${id}" ]] || break
    ((SECONDS < deadline)) || fail "GitHub lists no run of ${workflow} started after ${since}"
    sleep "${WORKFLOW_POLL_SECONDS}"
  done
  echo "Following https://github.com/${repository}/actions/runs/${id}"
  gh run watch "${id}" --repo "${repository}" --exit-status --interval "${WORKFLOW_POLL_SECONDS}" ||
    fail "${workflow} failed: https://github.com/${repository}/actions/runs/${id}"
}
