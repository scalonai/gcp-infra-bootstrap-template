#!/usr/bin/env bash
# Validate everything ci/render.py produced with kubeconform (§9).
#   1. JSON schemas are generated from the CRDs the pinned charts ship (ci/crd_schemas.py);
#   2. Kubernetes built-in kinds use kubeconform's default schemas;
#   3. CRDs the cluster gets from GKE (Gateway API, GKE networking policies) come from the
#      datree CRDs-catalog.
# Usage: ci/validate.sh [RENDER_DIR]   (default .render)
set -euo pipefail

RENDER_DIR="${1:-.render}"
KUBERNETES_VERSION="${KUBERNETES_VERSION:-1.34.0}" # newest version published in the default schema repo
PYTHON="${PYTHON:-python3}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

command -v kubeconform >/dev/null || { echo "kubeconform is required" >&2; exit 1; }
[[ -d "${RENDER_DIR}" ]] || { echo "${RENDER_DIR} does not exist: run ci/render.py first" >&2; exit 1; }

manifests=()
while IFS= read -r file; do manifests+=("${file}"); done < <(
  find "${RENDER_DIR}" \( -path "${RENDER_DIR}/charts" -o -path "${RENDER_DIR}/schemas" \) -prune -o -name '*.yaml' -print | sort
)
[[ ${#manifests[@]} -gt 0 ]] || { echo "no rendered manifests under ${RENDER_DIR}" >&2; exit 1; }

schema_dir="${RENDER_DIR}/schemas"
rm -rf "${schema_dir}"
"${PYTHON}" "${SCRIPT_DIR}/crd_schemas.py" "${schema_dir}" "${manifests[@]}"

# CustomResourceDefinition objects themselves are skipped: no public schema exists for the kind, they come
# verbatim from the pinned charts, and crd_schemas.py above has already parsed every one of them.
kubeconform \
  -strict \
  -summary \
  -skip CustomResourceDefinition \
  -kubernetes-version "${KUBERNETES_VERSION}" \
  -schema-location default \
  -schema-location "${schema_dir}/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json" \
  -schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' \
  "${manifests[@]}"
