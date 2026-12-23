#!/usr/bin/env bash
# Applies the FAST stages with this repository's data and mocked providers (foundation/tests): no credentials, no
# cloud. Also fails on a reference such as $iam_principals:... that a stage leaves as it is: Terraform takes it for
# plain text, and only Google refuses it, halfway through a real apply.
#
# Terraform only runs tests inside a stage's folder, and foundation/fabric stays as Google released it, hence a copy.
# Stage 0's output files, which fast.sh links into the stages, are not in Git and stay out of it.
#   ci/test-foundation.sh [terraform|tofu]
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
tf="${1:-terraform}"
work="$(mktemp -d)"
trap 'rm -rf "${work:?}"' EXIT
export TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-${work}/plugins}" # one download for every stage
export HOME="${work}/home" # the stages write their output files under ~: never over the real ones
mkdir -p "${TF_PLUGIN_CACHE_DIR}" "${HOME}"

git ls-files -z --cached --others --exclude-standard foundation ':!:foundation/fabric' |
  tar --null -T - -cf - | tar -xf - -C "${work}"
mkdir -p "${work}/foundation/fabric"
git -C foundation/fabric ls-files -z fast modules ':!:*.png' |
  tar -C foundation/fabric --null -T - -cf - | tar -xf - -C "${work}/foundation/fabric"

stage_dir() {
  printf '%s' "${work}/foundation/fabric/fast/stages/$1"
}

# test_stage <stage>: its report goes to <stage>.log, with every value applied (-verbose).
test_stage() {
  local log="${work}/$1.log" unresolved
  "${tf}" -chdir="$(stage_dir "$1")" test -no-color -verbose \
    -var-file="${work}/foundation/tfvars/$1.tfvars" >"${log}" 2>&1 || return 1
  # Addresses hold the references of their keys: only values count.
  unresolved="$(grep -vE '^ *#|^ *resource ' "${log}" | grep -oE '"[^"]*\$[a-z_]+:[^"]*"' | sort -u || true)"
  [[ -z "${unresolved}" ]] || {
    printf 'Error: references to nothing the stage knows:\n%s\n' "${unresolved}" >>"${log}"
    return 1
  }
}

stages=()
for test in foundation/tests/*.tftest.hcl; do
  stage="$(basename "${test}" .tftest.hcl)"
  stages+=("${stage}")
  cp "${test}" "$(stage_dir "${stage}")/"
  # As in the providers file FAST writes: Terraform mocks only the providers a stage's own files name, and
  # google-beta is only used by its modules.
  printf 'provider "%s" {}\n' google google-beta >"$(stage_dir "${stage}")/providers.tf"
  # One at a time: the plugin cache does not take concurrent inits.
  "${tf}" -chdir="$(stage_dir "${stage}")" init -backend=false -input=false >/dev/null
done

pids=()
for stage in "${stages[@]}"; do
  test_stage "${stage}" &
  pids+=("$!")
done

status=0
for i in "${!stages[@]}"; do
  if wait "${pids[i]}"; then
    echo "${stages[i]}: passed"
  else
    status=1
    echo "${stages[i]}: FAILED"
    grep -A 20 'Error: ' "${work}/${stages[i]}.log" || tail -n 40 "${work}/${stages[i]}.log"
  fi
done
exit "${status}"
