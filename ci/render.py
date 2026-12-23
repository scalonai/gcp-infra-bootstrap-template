#!/usr/bin/env python3
"""Render the GitOps layer the way Argo CD would, for every combination in ci/toggle-matrix.yaml.

For each combination:
  1. `helm template` the platform app-of-apps chart (values.yaml + values-<env>.yaml + the values the
     root ApplicationSet injects + the combination's overrides);
  2. for every Application it produces, render the child the same way Argo CD's repo-server does:
     local charts (gitops/components/...) always, upstream charts with --upstream (needs network the
     first time; charts are cached under .render/charts).

Output: .render/<combination>/platform.yaml and .render/<combination>/apps/<application>.yaml.
Combinations marked `expectFailure` must fail to render with that message (validation in the chart).

Usage: ci/render.py [--upstream] [--only NAME ...] [--out DIR]
"""

from __future__ import annotations

import argparse
import copy
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
PLATFORM_CHART = REPO_ROOT / "gitops" / "platform"
MATRIX_FILE = REPO_ROOT / "ci" / "toggle-matrix.yaml"
DEFAULT_OUT = REPO_ROOT / ".render"
# Kubernetes version Helm reports to charts (GKE REGULAR channel at the time of writing).
KUBE_VERSION = "v1.35.0-gke.1000"


class ManifestLoader(yaml.SafeLoader):
    """SafeLoader that reads a bare `=` (YAML 1.1 "value" tag, found in some CRD enums) as a string."""


ManifestLoader.add_constructor("tag:yaml.org,2002:value", lambda loader, node: loader.construct_scalar(node))


class RenderError(RuntimeError):
    """A helm invocation failed; the message carries helm's stderr."""


@dataclass
class Combination:
    name: str
    env: str
    overrides: dict[str, Any] = field(default_factory=dict)
    expect_failure: str | None = None
    description: str = ""


@dataclass
class RenderedApp:
    name: str
    application: dict[str, Any]
    manifests: list[dict[str, Any]]


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Merge override into a copy of base the way Helm merges values files (maps merge, lists replace)."""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_matrix(path: Path = MATRIX_FILE) -> tuple[dict[str, Any], list[Combination]]:
    """Return (injected values, combinations) from the toggle matrix file."""
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or "combinations" not in data:
        raise ValueError(f"{path}: expected a mapping with a 'combinations' list")
    injected = data.get("injected") or {}
    combos = []
    seen = set()
    for raw in data["combinations"]:
        name = raw.get("name")
        if not name or name in seen:
            raise ValueError(f"{path}: every combination needs a unique name (got {name!r})")
        seen.add(name)
        combos.append(
            Combination(
                name=name,
                env=raw.get("env", "prod"),
                overrides=raw.get("values") or {},
                expect_failure=raw.get("expectFailure"),
                description=raw.get("description", ""),
            )
        )
    return injected, combos


def helm(args: list[str]) -> str:
    """Run helm and return stdout; raise RenderError with stderr on failure."""
    proc = subprocess.run(["helm", *args], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RenderError(proc.stderr.strip() or f"helm {' '.join(args)} failed")
    return proc.stdout


def parse_manifests(text: str) -> list[dict[str, Any]]:
    return [doc for doc in yaml.load_all(text, Loader=ManifestLoader) if isinstance(doc, dict) and doc]


def write_values(directory: Path, name: str, values: dict[str, Any]) -> Path:
    path = directory / f"{name}.yaml"
    path.write_text(yaml.safe_dump(values, sort_keys=False))
    return path


def render_platform(env: str, injected: dict[str, Any], overrides: dict[str, Any]) -> list[dict[str, Any]]:
    """helm template the platform chart for one environment and one set of overrides."""
    env_values = PLATFORM_CHART / f"values-{env}.yaml"
    if not env_values.is_file():
        raise ValueError(f"unknown environment {env!r}: {env_values} does not exist")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        args = [
            "template", "platform", str(PLATFORM_CHART),
            "--namespace", "argocd",
            "--kube-version", KUBE_VERSION,
            "-f", str(PLATFORM_CHART / "values.yaml"),
            "-f", str(env_values),
            "-f", str(write_values(tmp_dir, "injected", injected)),
            "-f", str(write_values(tmp_dir, "overrides", overrides)),
        ]
        return parse_manifests(helm(args))


def applications(manifests: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [m for m in manifests if m.get("kind") == "Application"]


def chart_cache_path(cache_dir: Path, source: dict[str, Any]) -> Path:
    """Pull an upstream chart once into the cache and return its directory."""
    chart, version = source["chart"], str(source["targetRevision"])
    target = cache_dir / f"{chart}-{version}"
    if not (target / chart / "Chart.yaml").is_file():
        target.mkdir(parents=True, exist_ok=True)
        helm(["pull", chart, "--repo", source["repoURL"], "--version", version, "--untar", "--untardir", str(target)])
    return target / chart


def render_application(app: dict[str, Any], cache_dir: Path, upstream: bool) -> list[dict[str, Any]] | None:
    """Render the child of one Application; None when it is an upstream chart and upstream is off."""
    spec = app["spec"]
    namespace = spec["destination"]["namespace"]
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        if "source" in spec:  # local chart in this repository
            source = spec["source"]
            helm_cfg = source.get("helm", {})
            chart_dir = REPO_ROOT / source["path"]
            if not (chart_dir / "Chart.yaml").is_file():
                raise RenderError(f"{app['metadata']['name']}: {source['path']} is not a chart")
            args = ["template", helm_cfg.get("releaseName", app["metadata"]["name"]), str(chart_dir)]
        else:  # upstream chart + $values ref to this repository
            if not upstream:
                return None
            chart_source = next(s for s in spec["sources"] if "chart" in s)
            helm_cfg = chart_source.get("helm", {})
            args = ["template", helm_cfg.get("releaseName", app["metadata"]["name"]),
                    str(chart_cache_path(cache_dir, chart_source))]
            for value_file in helm_cfg.get("valueFiles", []):
                if not value_file.startswith("$values/"):
                    raise RenderError(f"{app['metadata']['name']}: valueFiles must use the $values ref")
                local = REPO_ROOT / value_file.removeprefix("$values/")
                if not local.is_file():
                    raise RenderError(f"{app['metadata']['name']}: {local} does not exist")
                args += ["-f", str(local)]
        if helm_cfg.get("valuesObject"):
            args += ["-f", str(write_values(tmp_dir, "values-object", helm_cfg["valuesObject"]))]
        # Argo CD renders charts with their crds/ directory included (unless skipCrds is set).
        args += ["--namespace", namespace, "--kube-version", KUBE_VERSION, "--include-crds"]
        return parse_manifests(helm(args))


def render_combination(combo: Combination, injected: dict[str, Any], cache_dir: Path,
                       upstream: bool) -> tuple[list[dict[str, Any]], list[RenderedApp]]:
    platform = render_platform(combo.env, injected, combo.overrides)
    rendered = []
    for app in applications(platform):
        manifests = render_application(app, cache_dir, upstream)
        if manifests is not None:
            rendered.append(RenderedApp(app["metadata"]["name"], app, manifests))
    return platform, rendered


def dump(path: Path, manifests: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump_all(manifests, sort_keys=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--upstream", action="store_true", help="also render upstream charts (network)")
    parser.add_argument("--only", nargs="*", default=None, help="combination names to render")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory (default .render)")
    args = parser.parse_args(argv)

    injected, combos = load_matrix()
    if args.only:
        unknown = set(args.only) - {c.name for c in combos}
        if unknown:
            parser.error(f"unknown combination(s): {', '.join(sorted(unknown))}")
        combos = [c for c in combos if c.name in args.only]

    cache_dir = args.out / "charts"
    failures = 0
    for combo in combos:
        try:
            platform, rendered = render_combination(combo, injected, cache_dir, args.upstream)
        except RenderError as err:
            if combo.expect_failure and combo.expect_failure in str(err):
                print(f"ok    {combo.name}: failed as expected ({combo.expect_failure})")
            else:
                failures += 1
                print(f"FAIL  {combo.name}: {err}", file=sys.stderr)
            continue
        if combo.expect_failure:
            failures += 1
            print(f"FAIL  {combo.name}: rendered, but should fail with {combo.expect_failure!r}", file=sys.stderr)
            continue
        out = args.out / combo.name
        dump(out / "platform.yaml", platform)
        for app in rendered:
            dump(out / "apps" / f"{app.name}.yaml", app.manifests)
        print(f"ok    {combo.name}: {len(applications(platform))} applications, {len(rendered)} rendered")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
