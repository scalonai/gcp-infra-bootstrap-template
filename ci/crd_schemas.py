#!/usr/bin/env python3
"""Write kubeconform JSON schemas for every CRD found in rendered manifests.

The pinned charts carry the exact CRD versions the cluster will run, so validating against them is more
precise than a public catalog. Output layout matches kubeconform's schema-location template
`{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json` (kind lowercased).

Usage: ci/crd_schemas.py OUT_DIR MANIFEST.yaml [MANIFEST.yaml ...]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from render import ManifestLoader  # noqa: E402  (shared YAML loader)


def to_json_schema(node: Any) -> Any:
    """Translate the OpenAPI v3 dialect of CRDs into JSON Schema that kubeconform understands."""
    if isinstance(node, list):
        return [to_json_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {key: to_json_schema(value) for key, value in node.items()}
    if out.pop("x-kubernetes-int-or-string", False) or out.get("format") == "int-or-string":
        out.pop("type", None)
        out.pop("format", None)
        out["oneOf"] = [{"type": "string"}, {"type": "integer"}]
    if out.pop("nullable", False) and "type" in out and isinstance(out["type"], str):
        out["type"] = [out["type"], "null"]
    return out


def crd_schemas(crd: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Map 'group/kind_version.json' to its JSON schema for every served version of a CRD."""
    spec = crd.get("spec") or {}
    group = spec.get("group")
    kind = (spec.get("names") or {}).get("kind")
    if not group or not kind:
        raise ValueError(f"CRD {crd.get('metadata', {}).get('name')!r} has no group or kind")
    schemas = {}
    for version in spec.get("versions") or []:
        schema = ((version.get("schema") or {}).get("openAPIV3Schema"))
        if not version.get("served", True) or not schema:
            continue
        schemas[f"{group}/{kind.lower()}_{version['name']}.json"] = to_json_schema(schema)
    return schemas


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    out_dir = Path(argv[0])
    written = 0
    for manifest in argv[1:]:
        for doc in yaml.load_all(Path(manifest).read_text(), Loader=ManifestLoader):
            if not isinstance(doc, dict) or doc.get("kind") != "CustomResourceDefinition":
                continue
            for rel_path, schema in crd_schemas(doc).items():
                target = out_dir / rel_path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(schema))
                written += 1
    print(f"wrote {written} schemas to {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
