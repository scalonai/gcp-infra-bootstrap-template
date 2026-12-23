# 0001 — Fabric is a Git submodule, whole and unmodified

**Status:** Accepted

## Context

The design (§5, §6.1) puts FAST in `foundation/fast` as a git subtree of `cloud-foundation-fabric/fast`.
FAST stages source Fabric modules by relative path (`../../../modules/<name>`), so `fast/` alone does not
plan. The standalone path (`infra/envs/<env>/1-project`) also uses Fabric's `project`, `net-vpc` and
`net-cloudnat` modules.

Copying `fast/` and `modules/` into this repository works too, but adds about 1,900 files of Google's to the
200-odd of its own, and needs a check that nobody edited them.

## Decision

`foundation/fabric` is a Git submodule of `GoogleCloudPlatform/cloud-foundation-fabric`, at a release. Git records
its commit; `branch` in `.gitmodules` names the tag, which Renovate reads. CI checks that the two agree
(`fabric.sh --check`): a tag that moves upstream fails the check, and changes nothing here.

## Consequences

- This repository has no copy of Google's code. Building the foundation needs GitHub to serve that repository.
- A plain `git clone` leaves the folder empty and `git pull` leaves it at its former commit, so everything that
  needs it fetches it first: `fast.sh` and the make targets, through `foundation/scripts/fabric.sh`.
- A ZIP download from GitHub does not work: use `git clone`.
- FAST stages run inside the submodule, where they leave state, provider and variable files. This repository's
  `.gitignore` does not apply there: `.gitmodules` has Git ignore untracked files in it.
- Argo CD has nothing to read there: its submodule support is off (`reposerver.enable.git.submodule`).
- Customization lives in `foundation/data`, the FAST factory datasets, never in the submodule.
- Upgrades are deliberate: Renovate's Fabric PR opens only on approval (docs/runbooks/upgrades.md#fast--fabric).
