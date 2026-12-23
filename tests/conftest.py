"""Shared helpers: render the platform chart and its local child charts like Argo CD does."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "ci"))

import render  # noqa: E402  (ci/render.py)

RENDER_DIR = REPO_ROOT / ".render"
EXAMPLE_CONFIG = Path(__file__).with_name("config.toml")
MANAGED_ROOTS = ("foundation/data", "foundation/tfvars", "infra/envs", "gitops/platform")  # configure.py's


def _freeze(value: Any) -> str:
    return yaml.safe_dump(value, sort_keys=True)


@lru_cache(maxsize=None)
def _render_platform_cached(frozen_overrides: str, env: str) -> tuple:
    injected, _ = render.load_matrix()
    return tuple(render.render_platform(env, injected, yaml.safe_load(frozen_overrides) or {}))


def render_platform(overrides: dict[str, Any] | None = None, env: str = "prod") -> list[dict[str, Any]]:
    """Platform chart manifests for values-<env>.yaml plus overrides (cached per input)."""
    return list(_render_platform_cached(_freeze(overrides or {}), env))


def apps_by_name(manifests: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {m["metadata"]["name"]: m for m in render.applications(manifests)}


def child(app: dict[str, Any]) -> list[dict[str, Any]]:
    """Render a local child chart of an Application (upstream charts are covered by test_upstream)."""
    manifests = render.render_application(app, RENDER_DIR / "charts", upstream=False)
    assert manifests is not None, f"{app['metadata']['name']} is an upstream chart"
    return manifests


def values_object(app: dict[str, Any]) -> dict[str, Any]:
    spec = app["spec"]
    source = spec.get("source") or next(s for s in spec["sources"] if "chart" in s)
    return source.get("helm", {}).get("valuesObject", {})


def by_kind(manifests: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [m for m in manifests if m.get("kind") == kind]


def find(manifests: list[dict[str, Any]], kind: str, name: str, namespace: str | None = None) -> dict[str, Any]:
    for m in by_kind(manifests, kind):
        meta = m["metadata"]
        if meta["name"] == name and (namespace is None or meta.get("namespace") == namespace):
            return m
    raise AssertionError(f"{kind} {namespace}/{name} not rendered")


def expect_render_error(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(render.RenderError) as err:
        render_platform(overrides)
    assert message in str(err.value)


@pytest.fixture(scope="session")
def configured_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """What configure.py reads and writes, and the scripts, configured from tests/config.toml. Tests copy it, or
    only read it."""
    root = tmp_path_factory.mktemp("configured") / "repo"
    for folder in (*MANAGED_ROOTS, "templates", "foundation/scripts"):
        shutil.copytree(REPO_ROOT / folder, root / folder,
                        ignore=shutil.ignore_patterns(".terraform*", "*tfplan", "__pycache__"))
    shutil.copy(EXAMPLE_CONFIG, root)
    subprocess.run(["git", "init", "--quiet", "--template=", str(root)], check=True)  # lib.sh asks git for the root
    env = {k: v for k, v in os.environ.items() if k != "PLATFORM_CONFIG"}
    result = subprocess.run([sys.executable, str(root / "foundation" / "scripts" / "configure.py")], cwd=root, env=env,
                            capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    return root


@pytest.fixture(scope="session")
def prod() -> list[dict[str, Any]]:
    return render_platform()


@pytest.fixture(scope="session")
def prod_apps(prod) -> dict[str, dict[str, Any]]:
    return apps_by_name(prod)


@pytest.fixture(scope="session")
def injected() -> dict[str, Any]:
    return render.load_matrix()[0]
