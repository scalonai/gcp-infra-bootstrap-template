#!/usr/bin/env bash
# Checks that the parent domain delegates the platform's domain (edge.domain in config.toml) to its public
# Cloud DNS zone, which foundation/scripts/fast.sh apply 2-networking creates in the network project. Layer 2
# needs both: it writes each cluster's records into the zone, and Google validates their certificates
# through public DNS. It changes nothing.
#
# The delegation itself is made at the parent domain's DNS provider, once per organization: every cluster
# is served from a subdomain of edge.domain. The script prints the NS records to add there and exits with
# status 3 until they are in place; run it again to check, or pass --wait to have it check every 30 seconds
# until they are. Any other failure exits with status 1.
#
# Sign in first: gcloud auth login <you>@<domain>
#
# Usage: foundation/scripts/setup-dns.sh [--wait]
set -euo pipefail
# shellcheck source=foundation/scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

# The certificate authority of Google-managed certificates.
readonly CERTIFICATE_AUTHORITY="pki.goog"

# The exit status that means: the zone is ready, the parent domain does not delegate to it yet.
readonly NOT_DELEGATED=3
readonly POLL_SECONDS="${SETUP_DNS_POLL_SECONDS:-30}"

wait=false
case "${1:-}" in
  "") ;;
  --wait) wait=true ;;
  *) sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//p;}' "$0" >&2; exit 2 ;;
esac
[[ $# -le 1 ]] || { sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//p;}' "$0" >&2; exit 2; }

command -v dig >/dev/null || fail "dig is not installed"
load_settings
org_domain="$(setting organization.domain)"
domain="$(setting edge.domain)"
zone="$(setting edge.dns_zone)"
project="$(setting projects.network_id)"
gcloud_account "${org_domain}" >/dev/null

# --- the zone -------------------------------------------------------------------------------------------

found="$(gcloud dns managed-zones describe "${zone}" --project="${project}" \
  --format='value(dnsName,visibility)' 2>/dev/null)" ||
  fail "zone ${zone} not found in ${project}: run foundation/scripts/fast.sh apply 2-networking first"
[[ "${found}" == "${domain}."$'\t'"public" ]] ||
  fail "zone ${zone} in ${project} is not a public zone for ${domain}: ${found}"
echo "Zone ${zone} exists in ${project}."
name_servers="$(gcloud dns managed-zones describe "${zone}" --project="${project}" \
  --flatten='nameServers[]' --format='value(nameServers)' | sort)"
[[ -n "${name_servers}" ]] || fail "zone ${zone} has no name servers"

# --- certificate authorities ----------------------------------------------------------------------------

# The closest CAA records up the tree apply. None at all means any authority may issue.
name="${domain}"
while [[ "${name}" == *.* ]]; do
  caa="$(dig +short CAA "${name}")"
  if [[ -n "${caa}" ]]; then
    [[ "${caa}" == *"\"${CERTIFICATE_AUTHORITY}"* ]] ||
      fail "the CAA records of ${name} do not allow ${CERTIFICATE_AUTHORITY}: add '0 issue \"${CERTIFICATE_AUTHORITY}\"' there"
    break
  fi
  name="${name#*.}"
done

# --- the delegation -------------------------------------------------------------------------------------

parent="${domain#*.}"
until parent_server="$(dig +short NS "${parent}." | head -n 1)" && [[ -n "${parent_server}" ]]; do
  [[ "${parent}" == *.* ]] || fail "no name servers found above ${domain}: check the network connection"
  parent="${parent#*.}"
done
# The name servers the parent domain delegates edge.domain to. Ask the parent's own server: public resolvers
# remember a missing delegation for up to an hour.
delegation() {
  dig +noall +answer +authority NS "${domain}." "@${parent_server}" |
    awk -v name="${domain}." 'tolower($1) == name && $4 == "NS" { print tolower($5) }' | sort
}

delegated="$(delegation)"
if [[ "${delegated}" != "${name_servers}" ]]; then
  [[ -z "${delegated}" ]] || printf '%s\n' "${domain} is delegated elsewhere or only in part, to:" "${delegated}" ""
  echo "Add these records to ${parent} at its DNS provider (${parent_server%.}):"
  echo
  while read -r server; do
    printf '  type NS   host %s   value %s\n' "${domain%".${parent}"}" "${server}"
  done <<<"${name_servers}"
  echo
  if ! ${wait}; then
    echo "Then run this script again to check."
    exit "${NOT_DELEGATED}"
  fi
  echo "Waiting for them, checking every ${POLL_SECONDS} seconds (Ctrl-C stops waiting)."
  until [[ "$(delegation)" == "${name_servers}" ]]; do
    sleep "${POLL_SECONDS}"
  done
fi
echo "${domain} is delegated to the zone. DNS is ready for layer 2."
