"""foundation/scripts/fabric.sh, run in a repository with a small stand-in for Google's as its submodule."""

from __future__ import annotations

import configparser
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from conftest import REPO_ROOT

FABRIC = "foundation/fabric"
SCRIPTS = ("lib.sh", "fabric.sh")
STAGE_FILE = "fast/main.tf"
ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "protocol.file.allow", "GIT_CONFIG_VALUE_0": "always",
    **{f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER")
       for key, value in (("NAME", "Test"), ("EMAIL", "test@example.com"))},
}


def git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(folder), *args], env=ENV, check=True, capture_output=True,
                          text=True).stdout.strip()


def commit(folder: Path, message: str) -> str:
    git(folder, "add", "--all")
    git(folder, "commit", "--quiet", "-m", message)
    return git(folder, "rev-parse", "HEAD")


@dataclass
class World:
    upstream: Path
    origin: Path  # this repository, as GitHub has it
    releases: dict[str, str]

    def clone(self, folder: Path) -> Path:
        git(self.origin.parent, "clone", "--quiet", f"file://{self.origin}", str(folder))
        return folder


def fabric(checkout: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(checkout / "foundation" / "scripts" / "fabric.sh"), *args], cwd=checkout, env=ENV,
                          capture_output=True, text=True, timeout=60)


def stage(checkout: Path) -> Path:
    return checkout / FABRIC / STAGE_FILE


@pytest.fixture
def world(tmp_path: Path) -> World:
    upstream, origin = tmp_path / "upstream", tmp_path / "origin"
    (upstream / "fast").mkdir(parents=True)
    git(upstream, "init", "--quiet", "-b", "main")
    releases = {}
    for tag, annotated in (("v1.0.0", False), ("v1.1.0", True)):
        (upstream / STAGE_FILE).write_text(f"# {tag}\n")
        releases[tag] = commit(upstream, tag)
        git(upstream, "tag", *(["-a", "-m", tag] if annotated else []), tag)
    (upstream / STAGE_FILE).write_text("# unreleased\n")
    commit(upstream, "after the releases")

    (origin / "foundation" / "scripts").mkdir(parents=True)
    for name in SCRIPTS:
        shutil.copy(REPO_ROOT / "foundation" / "scripts" / name, origin / "foundation" / "scripts")
    git(origin, "init", "--quiet", "-b", "main")
    git(origin, "submodule", "--quiet", "add", f"file://{upstream}", FABRIC)
    settings = (REPO_ROOT / ".gitmodules").read_text()
    url = configured()["url"]
    (origin / ".gitmodules").write_text(settings.replace(url, f"file://{upstream}").replace(configured()["branch"], "v1.0.0"))
    git(origin / FABRIC, "checkout", "--quiet", "v1.0.0")
    commit(origin, "the platform")
    return World(upstream, origin, releases)


def configured() -> configparser.SectionProxy:
    parser = configparser.ConfigParser()
    parser.read_string("\n".join(line.strip() for line in (REPO_ROOT / ".gitmodules").read_text().splitlines()))
    return parser[f'submodule "{FABRIC}"']


def test_a_plain_clone_gets_fabric_and_then_needs_no_network(world, tmp_path):
    checkout = world.clone(tmp_path / "clone")
    assert not stage(checkout).exists()
    assert fabric(checkout).returncode == 0
    assert stage(checkout).read_text() == "# v1.0.0\n"
    world.upstream.rename(tmp_path / "gone")
    result = fabric(checkout)
    assert result.returncode == 0, result.stderr


def test_fabric_follows_a_pull(world, tmp_path):
    """git pull alone leaves the submodule at its former commit: fast.sh would apply the former stages."""
    checkout = world.clone(tmp_path / "clone")
    fabric(checkout)
    assert fabric(world.origin, "--update", "v1.1.0").returncode == 0
    commit(world.origin, "upgrade Fabric")
    git(checkout, "pull", "--quiet")
    assert stage(checkout).read_text() == "# v1.0.0\n"
    assert fabric(checkout).returncode == 0
    assert stage(checkout).read_text() == "# v1.1.0\n"


def test_update_stages_the_release_and_its_tag(world, tmp_path):
    checkout = world.clone(tmp_path / "clone")
    result = fabric(checkout, "--update", "v1.1.0")
    assert result.returncode == 0, result.stderr
    assert git(checkout, "rev-parse", f":{FABRIC}") == world.releases["v1.1.0"]
    assert "branch = v1.1.0" in git(checkout, "show", ":.gitmodules")
    assert git(checkout, "status", "--porcelain").splitlines() == ["M  .gitmodules", f"M  {FABRIC}"]
    assert fabric(checkout, "--check").returncode == 0


def test_update_follows_the_tag_renovate_wrote(world, tmp_path):
    checkout = world.clone(tmp_path / "clone")
    modules = checkout / ".gitmodules"
    modules.write_text(modules.read_text().replace("v1.0.0", "v1.1.0"))
    result = fabric(checkout, "--check")
    assert result.returncode != 0 and "but v1.1.0 is " + world.releases["v1.1.0"] in result.stderr
    assert fabric(checkout, "--update").returncode == 0
    assert git(checkout, "rev-parse", f":{FABRIC}") == world.releases["v1.1.0"]


def test_check_refuses_a_tag_that_moved(world, tmp_path):
    checkout = world.clone(tmp_path / "clone")
    git(world.upstream, "tag", "--force", "v1.0.0", "main")
    result = fabric(checkout, "--check")
    assert result.returncode != 0 and "but v1.0.0 is " in result.stderr


def test_check_refuses_local_changes_but_not_what_a_stage_leaves(world, tmp_path):
    checkout = world.clone(tmp_path / "clone")
    fabric(checkout)
    for name in ("terraform.tfstate", "local-adopted-imports.tf", "0-org-setup-providers.tf"):
        (stage(checkout).parent / name).write_text("left by fast.sh\n")
    assert fabric(checkout, "--check").returncode == 0
    assert git(checkout, "status", "--porcelain") == ""

    stage(checkout).write_text("# edited\n")
    result = fabric(checkout, "--check")
    assert result.returncode != 0 and "differs from v1.0.0" in result.stderr and STAGE_FILE in result.stderr
    assert fabric(checkout, "--update", "v1.1.0").returncode != 0
    assert stage(checkout).read_text() == "# edited\n"


def test_a_repository_without_the_submodule_says_so(world, tmp_path):
    checkout = world.clone(tmp_path / "clone")
    git(checkout, "rm", "--quiet", "--cached", FABRIC)
    result = fabric(checkout)
    assert result.returncode != 0 and "Git records no submodule in " + FABRIC in result.stderr


@pytest.mark.parametrize("args", [("--update", "main"), ("--update", "v9.9.9"), ("--check", "v1.0.0"), ("v1.1.0",)])
def test_wrong_arguments_change_nothing(world, tmp_path, args):
    checkout = world.clone(tmp_path / "clone")
    result = fabric(checkout, *args)
    assert result.returncode != 0 and result.stderr.startswith("error: ")
    assert git(checkout, "status", "--porcelain") == ""


def test_the_repository_ignores_what_a_stage_leaves_in_the_submodule():
    assert configured()["ignore"] == "untracked"


def test_argocd_does_not_download_the_submodule():
    values = yaml.safe_load((REPO_ROOT / "gitops" / "components" / "argocd" / "values.yaml").read_text())
    assert values["configs"]["params"]["reposerver.enable.git.submodule"] is False
