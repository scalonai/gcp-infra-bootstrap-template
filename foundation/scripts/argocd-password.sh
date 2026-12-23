#!/usr/bin/env bash
# Prints the password of a cluster's Argo CD built-in admin account, the Argo CD UI's login until SSO is set
# up. With access.ui = "iap" in config.toml, the UI is at https://argocd.<key>.<edge.domain>, behind Google
# sign-in. --cluster names the cluster by its key in config.toml; it is optional while there is only one.
#
# Argo CD generates the password when it is installed and keeps it in the argocd-initial-admin-secret Secret.
# The script reads it through the cluster's DNS endpoint with your gcloud credentials: it needs no kubectl
# and changes no kubeconfig.
#
# Sign in first: gcloud auth login <you>@<domain>
#
# Usage: foundation/scripts/argocd-password.sh [--cluster <key>]
set -euo pipefail
# shellcheck source=foundation/scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

readonly NAMESPACE="argocd"
readonly SECRET="argocd-initial-admin-secret"

usage() {
  sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//p;}' "$0" >&2
  exit 2
}

key=""
case "${1:-}" in
  "") [[ $# -eq 0 ]] || usage ;;
  --cluster) [[ $# -eq 2 && -n "$2" ]] || usage; key="$2" ;;
  *) usage ;;
esac

command -v curl >/dev/null || fail "curl is not installed"
load_settings
select_cluster "${key}"
org_domain="$(setting organization.domain)"
cluster="$(cluster_setting cluster.name)"
account="$(gcloud_account "${org_domain}")"
endpoint="$(cluster_endpoint)" || exit 1

response="$(api_request GET "https://${endpoint}/api/v1/namespaces/${NAMESPACE}/secrets/${SECRET}")" ||
  fail "cannot reach cluster ${cluster} at ${endpoint}"
status="$(response_status "${response}")"
body="$(response_body "${response}")"

case "${status}" in
  200) ;;
  404) fail "there is no ${SECRET} Secret in ${NAMESPACE}: Argo CD is not installed yet, or the admin" \
    "password was changed and the Secret deleted, in which case use the new password" ;;
  401 | 403) fail "${account} may not read Secrets in the ${NAMESPACE} namespace (HTTP ${status})" ;;
  *) fail "cluster ${cluster} answered HTTP ${status} for the ${SECRET} Secret" ;;
esac

password="$(python3 -c '
import base64, json, sys
print(base64.b64decode(json.load(sys.stdin)["data"]["password"]).decode())' <<<"${body}" 2>/dev/null)" ||
  fail "the ${SECRET} Secret has no readable password"

if [[ "$(cluster_setting access.ui)" == "iap" ]]; then
  echo "Sign in at https://argocd.$(cluster_setting edge.domain) as admin, with this password:"
else
  echo "The Argo CD UI of cluster ${cluster_key} is internal (access.ui = \"$(cluster_setting access.ui)\" in config.toml). The admin password:"
fi
printf '%s\n' "${password}"
