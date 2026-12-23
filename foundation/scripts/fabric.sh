#!/usr/bin/env bash
# Google's Cloud Foundation Fabric, a Git submodule in foundation/fabric: the FAST stages of layer 1 and the
# modules they use. This repository records one commit of it, a release's, whose tag .gitmodules names.
#
# A plain `git clone` leaves the folder empty, and `git pull` leaves it at its former commit. The scripts and make
# targets that need it fetch the recorded commit first, so this rarely has to be run by hand.
#
# Usage:
#   foundation/scripts/fabric.sh                      # fetch the recorded commit, if it is not there yet
#   foundation/scripts/fabric.sh --update [v62.0.0]   # move to a release (default: the tag .gitmodules names)
#   foundation/scripts/fabric.sh --check              # fail unless it is that release, unmodified
# Upgrades are deliberate: docs/runbooks/upgrades.md#fast--fabric.
set -euo pipefail
# shellcheck source=foundation/scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

fabric_git() {
  git -C "${ROOT}/${FABRIC_PATH}" "$@"
}

submodule_setting() {
  git config --file "${ROOT}/.gitmodules" "submodule.${FABRIC_PATH}.$1" || fail ".gitmodules has no $1 for ${FABRIC_PATH}"
}

# The release's tag: the one given, or the one .gitmodules names.
release_tag() {
  local tag="${1:-}"
  [[ -n "${tag}" ]] || tag="$(submodule_setting branch)" || exit 1
  [[ "${tag}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "a release tag looks like v62.0.0, not '${tag}'"
  printf '%s\n' "${tag}"
}

# The commit of a tag upstream. An annotated tag is listed twice, the second time (^{}) with its commit.
release_commit() {
  local url listed
  url="$(submodule_setting url)" || exit 1
  listed="$(git ls-remote "${url}" "refs/tags/$1" "refs/tags/$1^{}")" || fail "cannot read the tags of ${url}"
  [[ -n "${listed}" ]] || fail "${url} has no tag $1"
  tail -n 1 <<<"${listed}" | cut -f 1
}

update() {
  local tag commit
  tag="$(release_tag "${1:-}")" || exit 1
  commit="$(release_commit "${tag}")" || exit 1
  fetch_fabric
  [[ -z "$(fabric_git status --porcelain --untracked-files=no)" ]] || fail "${FABRIC_PATH} has local changes: undo them first"
  fabric_git fetch --quiet --depth 1 origin "refs/tags/${tag}:refs/tags/${tag}"
  fabric_git checkout --quiet --detach "${commit}"
  git config --file "${ROOT}/.gitmodules" "submodule.${FABRIC_PATH}.branch" "${tag}"
  git -C "${ROOT}" add -- .gitmodules "${FABRIC_PATH}"
  echo "${FABRIC_PATH} is at ${tag} (${commit}). Commit .gitmodules and ${FABRIC_PATH}, both staged."
}

check() {
  local tag commit recorded changes
  tag="$(release_tag)" || exit 1
  commit="$(release_commit "${tag}")" || exit 1
  recorded="$(git -C "${ROOT}" rev-parse --verify --quiet ":${FABRIC_PATH}")" || fail "Git records no commit for ${FABRIC_PATH}"
  [[ "${recorded}" == "${commit}" ]] ||
    fail "Git records commit ${recorded} for ${FABRIC_PATH}, but ${tag} is ${commit}: foundation/scripts/fabric.sh --update"
  fetch_fabric
  changes="$(fabric_git status --porcelain --untracked-files=no)"
  [[ -z "${changes}" ]] || fail "${FABRIC_PATH} differs from ${tag}:"$'\n'"${changes}"
  echo "${FABRIC_PATH} is ${tag} (${commit}), unmodified."
}

case "${1:-}" in
  "") fetch_fabric ;;
  --update) [[ $# -le 2 ]] || fail "usage: $0 --update [<tag>]"; update "${2:-}" ;;
  --check) [[ $# -eq 1 ]] || fail "usage: $0 --check"; check ;;
  *) fail "unknown argument: $1 (see the top of $0)" ;;
esac
