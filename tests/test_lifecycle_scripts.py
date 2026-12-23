"""foundation/scripts/bootstrap.sh and teardown.sh, and the terraform-destroy workflow teardown.sh runs.

The scripts build and delete a whole platform, so they run here from a copy of the repository against
tests/fake_cloud.py, a stateful fake of gcloud, gh, curl, git and the scripts bootstrap.sh calls. The tests
check the order of what they do, what they wait for, and where they stop.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

from conftest import MANAGED_ROOTS, REPO_ROOT

FAKE = Path(__file__).with_name("fake_cloud.py")
SCRIPTS = REPO_ROOT / "foundation" / "scripts"
ORG_ID = "210987654321"
ORG_DOMAIN = "globex.example"
DOMAIN = "prod.infra.globex.example"  # cluster prod's, under edge.domain
PROJECT = "globex-prod-gke-0"
CLUSTER = "gke-prod"
STAGING = """
[clusters.staging]
project = "prod-gke-1"
cluster.name = "gke-staging"
network = { nodes = "10.11.0.0/24", pods = "10.20.64.0/18", services = "10.30.4.0/22", control_plane = "172.16.0.16/28" }
"""
STAGING_PROJECT = "globex-prod-gke-1"
REPOSITORY = "globex-inc/gke-platform"
UID = "92374b99-ac46-4278-a85c-f26cb667d818"
ENDPOINT = "gke-0123456789abcdef.us-central1.gke.goog"
BACKUPS = f"projects/{PROJECT}/locations/us-central1/backupPlans/{CLUSTER}-stateful/backups"
DESTROY_WORKFLOW = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "terraform-destroy.yml").read_text())
DEPLOY_WORKFLOW = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "terraform-deploy.yml").read_text())


def new_world() -> dict[str, Any]:
    """A platform that is up, and a checkout of main that GitHub has in full."""
    return {
        "account": "admin@globex.example", "gh_signed_in": True, "cluster": CLUSTER, "cluster_exists": True,
        "project": PROJECT, "endpoint": ENDPOINT, "domains": [DOMAIN, "staging.infra.globex.example"], "uid": UID,
        "vcpus": 4,
        "quotas": {"CPUS": 200, "E2_CPUS": 200, "SSD_TOTAL_GB": 4096},
        "git": {"branch": "main", "behind": 0, "ahead": 0, "other_changes": "", "config_changes": "",
                "origin": f"git@github.com:{REPOSITORY}.git"},
        "scripts": {}, "workflows": {}, "runs": [],
        "apps": 3, "apps_ready_after": 0, "app_polls": 0, "edge_ready_after": 0, "edge_polls": 0,
        "controllers": {"statefulsets/argocd-application-controller": 1,
                        "deployments/argocd-applicationset-controller": 1},
        "gateways": [
            {"namespace": "istio-ingress", "name": "edge", "class": "gke-l7-global-external-managed", "linger": 1},
            {"namespace": "istio-ingress", "name": "ingress", "class": "istio", "linger": 0},
        ],
        "services": [
            {"namespace": "istio-ingress", "name": "istio-ingressgateway", "neg": True},
            {"namespace": "istio-ingress", "name": "platform-ui", "neg": True},
            {"namespace": "default", "name": "kubernetes", "neg": False},
        ],
        "negs": [
            {"name": f"k8s1-ff36b029-istio-ingress-{svc}-{port}", "zone": zone, "uid": UID,
             "service": f"istio-ingress/{svc}"}
            for svc, port in (("istio-ingressgateway", 443), ("platform-ui", 8443))
            for zone in ("us-central1-a", "us-central1-c")
        ] + [{"name": "k8s1-other-cluster", "zone": "us-central1-a", "uid": "another-uid", "service": "x/y"}],
        "neg_controller_works": True,
        "backup_plan": True, "backups": [f"{BACKUPS}/daily-1", f"{BACKUPS}/daily-2"],
        "disks": [
            {"name": "pvc-79db9fde", "zone": "us-central1-c", "cluster": CLUSTER, "volume": True},
            {"name": "gke-gke-prod-platform-node", "zone": "us-central1-a", "cluster": CLUSTER, "volume": False},
        ],
    }


@dataclass
class Sandbox:
    root: Path
    env: dict[str, str]

    @property
    def world_file(self) -> Path:
        return Path(self.env["FAKE_WORLD"])

    def world(self) -> dict[str, Any]:
        return json.loads(self.world_file.read_text())

    def set(self, **changes: Any) -> None:
        self.world_file.write_text(json.dumps(self.world() | changes))

    def set_git(self, **changes: Any) -> None:
        world = self.world()
        world["git"] |= changes
        self.world_file.write_text(json.dumps(world))

    def run(self, script: str, *args: str, stdin: str = "", **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(self.root / "foundation" / "scripts" / script), *args],
                              cwd=self.root, env={**self.env, **env}, input=stdin, capture_output=True,
                              text=True, timeout=60)

    def calls(self, *prefixes: str) -> list[str]:
        log = Path(self.env["FAKE_LOG"])
        lines = log.read_text().splitlines() if log.exists() else []
        return [line for line in lines if line.startswith(prefixes)] if prefixes else lines

    def index(self, prefix: str) -> int:
        """The position of the first call that starts with prefix."""
        return next(i for i, line in enumerate(self.calls()) if line.startswith(prefix))


@pytest.fixture
def sandbox(configured_repo: Path, tmp_path: Path) -> Sandbox:
    root, bin_dir = tmp_path / "repo", tmp_path / "bin"
    for managed in (*MANAGED_ROOTS, "templates"):
        shutil.copytree(configured_repo / managed, root / managed)
    scripts = root / "foundation" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("lib.sh", "bootstrap.sh", "teardown.sh", "configure.py"):
        shutil.copy(SCRIPTS / name, scripts)
    shutil.copy(configured_repo / "config.toml", root)
    bin_dir.mkdir()
    shims = {name: bin_dir / name for name in ("gcloud", "gh", "curl", "git", "dig")}
    shims |= {name: scripts / name for name in ("fast.sh", "setup-dns.sh", "setup-github.sh")}
    for name, path in shims.items():
        path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" {name} "$@"\n')
        path.chmod(0o755)
    world = tmp_path / "world.json"
    world.write_text(json.dumps(new_world()))
    env = {
        **{k: v for k, v in os.environ.items() if k != "PLATFORM_CONFIG"},
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_WORLD": str(world), "FAKE_LOG": str(tmp_path / "calls.log"), "FAKE_ROOT": str(root),
        "BOOTSTRAP_POLL_SECONDS": "0", "TEARDOWN_POLL_SECONDS": "0", "WORKFLOW_POLL_SECONDS": "0",
        # teardown.sh --all deletes FAST's outputs and the stages' local files: never this machine's own.
        "FAST_CONFIG_DIR": str(tmp_path / "fast-config"), "FAST_STAGES_DIR": str(root / "fast-stages"),
    }
    return Sandbox(root, env)


def add_staging(sandbox: Sandbox) -> None:
    """A second cluster in config.toml, its files written as bootstrap.sh's configure step writes them."""
    config = sandbox.root / "config.toml"
    config.write_text(config.read_text() + STAGING)
    subprocess.run([sys.executable, str(sandbox.root / "foundation" / "scripts" / "configure.py")],
                   cwd=sandbox.root, env=sandbox.env, check=True, capture_output=True)


def remove_staging(sandbox: Sandbox) -> None:
    config = sandbox.root / "config.toml"
    config.write_text(config.read_text().replace(STAGING, ""))


# --- bootstrap.sh ----------------------------------------------------------------------------------------

def test_bootstrap_builds_the_platform_in_order(sandbox):
    sandbox.set_git(config_changes=" M config.toml\n M infra/envs/prod/clusters/prod.tfvars\n")
    sandbox.set(cluster_exists=False, scripts={"setup-dns.sh": [3, 0]}, apps_ready_after=2, edge_ready_after=2)
    result = sandbox.run("bootstrap.sh", stdin="y\ny\n")
    assert result.returncode == 0, result.stdout + result.stderr

    steps = ["git commit", "git push", "fast.sh all", "setup-dns.sh", "setup-github.sh", "setup-dns.sh --wait",
             "gh workflow run terraform-deploy.yml", "gh run watch",
             "curl GET https://" + ENDPOINT, f"curl GET https://{DOMAIN}/", f"curl GET https://argocd.{DOMAIN}/"]
    positions = [sandbox.index(step) for step in steps]
    assert positions == sorted(positions), sandbox.calls()
    assert "Carrying on meanwhile" in result.stdout
    assert f"https://argocd.{DOMAIN}" in result.stdout and "platform-grafana-admin" in result.stdout


def test_bootstrap_commits_only_what_configure_writes(sandbox):
    sandbox.set_git(config_changes=" M config.toml\n")
    assert sandbox.run("bootstrap.sh", stdin="y\ny\n").returncode == 0
    commit = next(c for c in sandbox.calls() if " commit " in c)
    assert commit.endswith(" -- config.toml " + " ".join(MANAGED_ROOTS))
    # A new cluster's files are untracked: staged first, or the commit would leave them out.
    assert sandbox.index("git add --all -- config.toml " + " ".join(MANAGED_ROOTS)) < sandbox.index("git commit")
    [push] = [c for c in sandbox.calls() if " push " in c]
    assert push.endswith("push --quiet origin HEAD:main")


def test_bootstrap_needs_no_answers_when_github_has_everything(sandbox):
    result = sandbox.run("bootstrap.sh", stdin="")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not [c for c in sandbox.calls() if " commit " in c or " push " in c]


@pytest.mark.parametrize("git, message", [
    ({"branch": "feature"}, "check out main"),
    ({"behind": 2}, "behind origin/main"),
    ({"other_changes": " M infra/envs/prod/2-cluster/main.tf\n"}, "commit or stash these changes first"),
    ({"origin": "git@github.com:someone/fork.git"}, "but github.repository in config.toml is " + REPOSITORY),
])
def test_bootstrap_refuses_a_checkout_it_cannot_publish(sandbox, git, message):
    sandbox.set_git(**git)
    result = sandbox.run("bootstrap.sh", stdin="y\ny\n")
    assert result.returncode != 0 and message in result.stderr, result.stderr
    assert not sandbox.calls("fast.sh") and not [c for c in sandbox.calls() if " commit " in c]


@pytest.mark.parametrize("old, example, setting", [
    ("globex.example", "example.com", "organization.domain, organization.admin_group, edge.domain"),
    ("id = 210987654321", "id = 123456789012", "organization.id"),
    ("C0aa1bb2c", "C0000000", "organization.customer_id"),
    ("0A1B2C-3D4E5F-678901", "000000-000000-000000", "organization.billing_account"),
    ('prefix = "globex"', 'prefix = "example"', "projects.prefix"),
    ("globex-inc/gke-platform", "your-org/your-repo", "github.repository"),
])
def test_bootstrap_refuses_the_example_values_of_the_template(sandbox, old, example, setting):
    """They are valid, so only this stops a half-filled config.toml before it is pushed and built."""
    config = sandbox.root / "config.toml"
    assert old in config.read_text()
    config.write_text(config.read_text().replace(old, example))
    result = sandbox.run("bootstrap.sh", stdin="y\ny\n")
    assert result.returncode != 0
    assert result.stderr.strip().endswith(f"config.toml still has the template's example values: {setting}")
    assert not sandbox.calls("fast.sh") and not [c for c in sandbox.calls() if " commit " in c]


@pytest.mark.parametrize("answers, made", [("n\n", []), ("y\nn\n", ["commit"])])
def test_bootstrap_stops_where_the_operator_declines(sandbox, answers, made):
    sandbox.set_git(config_changes=" M config.toml\n")
    result = sandbox.run("bootstrap.sh", stdin=answers)
    assert result.returncode != 0 and "stopped before the" in result.stderr
    assert [verb for verb in ("commit", "push") if [c for c in sandbox.calls() if f" {verb} " in c]] == made
    assert not sandbox.calls("fast.sh")


def test_bootstrap_stops_without_github_sign_in(sandbox):
    sandbox.set(gh_signed_in=False)
    result = sandbox.run("bootstrap.sh")
    assert result.returncode != 0 and "gh auth login" in result.stderr
    assert not sandbox.calls("fast.sh")


@pytest.mark.parametrize("failing, after", [
    ("fast.sh", "setup-dns.sh"), ("setup-dns.sh", "setup-github.sh"), ("setup-github.sh", "gh workflow"),
])
def test_bootstrap_stops_at_a_failed_step(sandbox, failing, after):
    sandbox.set(scripts={failing: [1]})
    result = sandbox.run("bootstrap.sh")
    assert result.returncode != 0
    assert sandbox.calls(failing) and not sandbox.calls(after)


def test_bootstrap_stops_when_the_deploy_fails(sandbox):
    sandbox.set(workflows={"terraform-deploy.yml": "failure"})
    result = sandbox.run("bootstrap.sh")
    assert result.returncode != 0
    assert f"https://github.com/{REPOSITORY}/actions/runs/1000" in result.stderr
    assert not sandbox.calls("curl")


def test_bootstrap_resumes_from_a_step(sandbox):
    result = sandbox.run("bootstrap.sh", "--from", "deploy")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not sandbox.calls("fast.sh", "setup-dns.sh", "setup-github.sh")
    assert not [c for c in sandbox.calls() if " fetch " in c]
    assert sandbox.calls("gh workflow run terraform-deploy.yml --repo " + REPOSITORY + " --ref main")


def test_bootstrap_deploys_only_the_cluster_it_is_given(sandbox):
    result = sandbox.run("bootstrap.sh", "--from", "deploy", "--cluster", "prod")
    assert result.returncode == 0, result.stdout + result.stderr
    assert sandbox.calls(f"gh workflow run terraform-deploy.yml --repo {REPOSITORY} --ref main -f cluster=prod")
    assert "foundation/scripts/argocd-password.sh --cluster prod" in result.stdout


def test_bootstrap_refuses_a_cluster_config_toml_lacks(sandbox):
    result = sandbox.run("bootstrap.sh", "--cluster", "nope")
    assert result.returncode != 0
    assert "config.toml has no cluster 'nope'; its clusters are: prod" in result.stderr
    assert not [c for c in sandbox.calls() if c.startswith(("git", "fast.sh", "gh workflow"))]


def test_bootstrap_builds_and_waits_for_every_cluster(sandbox):
    add_staging(sandbox)
    sandbox.set(other_clusters={STAGING_PROJECT: "gke-staging"})
    result = sandbox.run("bootstrap.sh", "--from", "deploy")
    assert result.returncode == 0, result.stdout + result.stderr
    [deploy] = sandbox.calls("gh workflow run")
    assert deploy == f"gh workflow run terraform-deploy.yml --repo {REPOSITORY} --ref main"  # one run, every cluster
    quota_checks = sandbox.calls("gcloud compute machine-types describe")
    assert [c.split("--project=")[1].split()[0] for c in quota_checks] == [PROJECT, STAGING_PROJECT]
    assert sandbox.calls("curl GET https://staging.infra.globex.example/")
    for key in ("prod", "staging"):
        assert f"Cluster {key} (gke-{key}):" in result.stdout
        assert f"https://argocd.{key}.infra.globex.example" in result.stdout
        assert f"argocd-password.sh --cluster {key}" in result.stdout


def test_bootstrap_refuses_to_drop_a_cluster_that_still_runs(sandbox):
    """Its project would go with the next foundation apply, the cluster's state and load balancer with it."""
    add_staging(sandbox)
    remove_staging(sandbox)
    sandbox.set(other_clusters={STAGING_PROJECT: "gke-staging"},
                projects={STAGING_PROJECT: {"state": "ACTIVE", "org": ORG_ID}})
    sandbox.set_git(config_changes=" M config.toml\n")
    result = sandbox.run("bootstrap.sh", stdin="y\ny\n")
    assert result.returncode != 0
    assert "no longer has [clusters.staging], but cluster gke-staging still runs" in result.stderr
    assert "teardown.sh staging" in result.stderr
    assert (sandbox.root / "infra" / "envs" / "prod" / "clusters" / "staging.tfvars").exists()
    assert not [c for c in sandbox.calls() if " commit " in c] and not sandbox.calls("fast.sh")


def test_bootstrap_never_takes_a_failed_listing_for_a_gone_cluster(sandbox):
    add_staging(sandbox)
    remove_staging(sandbox)
    sandbox.set(breaks="clusters", projects={STAGING_PROJECT: {"state": "ACTIVE", "org": ORG_ID}})
    sandbox.set_git(config_changes=" M config.toml\n")
    result = sandbox.run("bootstrap.sh", stdin="y\ny\n")
    assert result.returncode != 0
    assert f"cannot tell whether cluster gke-staging still runs in {STAGING_PROJECT}" in result.stderr
    assert (sandbox.root / "infra" / "envs" / "prod" / "clusters" / "staging.tfvars").exists()


def test_bootstrap_drops_a_cluster_whose_project_has_no_cluster(sandbox):
    add_staging(sandbox)
    remove_staging(sandbox)
    sandbox.set(projects={STAGING_PROJECT: {"state": "ACTIVE", "org": ORG_ID}})
    sandbox.set_git(config_changes=" M config.toml\n")
    result = sandbox.run("bootstrap.sh", stdin="y\ny\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert sandbox.calls(f"gcloud container clusters list --project={STAGING_PROJECT} --filter=name=gke-staging")
    assert not (sandbox.root / "infra" / "envs" / "prod" / "clusters" / "staging.tfvars").exists()


def test_bootstrap_drops_a_cluster_that_is_gone(sandbox):
    add_staging(sandbox)
    remove_staging(sandbox)
    sandbox.set_git(config_changes=" M config.toml\n")
    result = sandbox.run("bootstrap.sh", stdin="y\ny\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Cluster staging is gone: its files and project go too." in result.stdout
    assert not (sandbox.root / "infra" / "envs" / "prod" / "clusters" / "staging.tfvars").exists()
    assert sandbox.index("git add --all") < sandbox.index("fast.sh all")


@pytest.mark.parametrize("args", [["--from", "nowhere"], ["--from"], ["extra"], ["--cluster"]])
def test_bootstrap_rejects_unknown_arguments(sandbox, args):
    result = sandbox.run("bootstrap.sh", *args)
    assert result.returncode == 2 and "Usage:" in result.stderr
    assert sandbox.calls() == []


def test_bootstrap_waits_for_two_passing_checks_in_a_row(sandbox):
    sandbox.set(apps_ready_after=3)
    result = sandbox.run("bootstrap.sh", "--from", "platform")
    assert result.returncode == 0, result.stdout + result.stderr
    assert sandbox.world()["app_polls"] == 5  # three waiting, then two passing
    assert "0 of 3 applications Synced and Healthy; waiting for app-0 (Synced/Progressing)" in result.stdout
    assert result.stdout.count("waiting for") == 1  # an unchanged report is printed once


def test_bootstrap_says_how_to_keep_waiting_when_time_runs_out(sandbox):
    sandbox.set(apps_ready_after=1000)
    result = sandbox.run("bootstrap.sh", "--from", "platform", BOOTSTRAP_PLATFORM_TIMEOUT_SECONDS="0")
    assert result.returncode != 0 and "--from platform" in result.stderr


def test_bootstrap_stops_when_it_may_not_read_the_applications(sandbox):
    sandbox.set(kube_refuses=["GET"])
    result = sandbox.run("bootstrap.sh", "--from", "platform")
    assert result.returncode != 0 and "may not read Argo CD applications (HTTP 403)" in result.stderr
    assert sandbox.world()["app_polls"] == 0


def test_bootstrap_warns_when_the_cluster_could_outgrow_its_quota(sandbox):
    """Three zones of two e2-standard-4 nodes, plus one surge node each: 36 vCPUs."""
    sandbox.set(quotas={"CPUS": 200, "E2_CPUS": 24, "SSD_TOTAL_GB": 500})
    result = sandbox.run("bootstrap.sh", "--from", "deploy")
    assert result.returncode == 0, result.stderr
    assert "E2_CPUS 36 > 24" in result.stdout and "SSD_TOTAL_GB" not in result.stdout


# --- teardown.sh -----------------------------------------------------------------------------------------

def changes(sandbox: Sandbox) -> list[str]:
    return [c for c in sandbox.calls() if c.startswith(("curl PATCH", "curl DELETE", "gh workflow run"))
            or " delete " in c]


def test_teardown_needs_the_cluster_name_typed(sandbox):
    result = sandbox.run("teardown.sh", stdin="yes\n")
    assert result.returncode != 0 and "nothing was deleted" in result.stderr
    assert changes(sandbox) == []


def test_teardown_takes_the_cluster_down_in_order(sandbox):
    result = sandbox.run("teardown.sh", stdin=f"{CLUSTER}\n")
    assert result.returncode == 0, result.stdout + result.stderr
    steps = [
        "curl PATCH https://" + ENDPOINT + "/apis/apps/v1/namespaces/argocd/statefulsets/argocd-application-controller/scale",
        "curl PATCH https://" + ENDPOINT + "/apis/apps/v1/namespaces/argocd/deployments/argocd-applicationset-controller/scale",
        "curl DELETE https://" + ENDPOINT + "/apis/gateway.networking.k8s.io/v1/namespaces/istio-ingress/gateways/edge",
        "curl DELETE https://" + ENDPOINT + "/api/v1/namespaces/istio-ingress/services/istio-ingressgateway",
        f"curl DELETE https://gkebackup.googleapis.com/v1/{BACKUPS}/daily-1?force=true",
        f"gh workflow run terraform-destroy.yml --repo {REPOSITORY} --ref main -f cluster={CLUSTER}",
        f"gcloud compute disks delete pvc-79db9fde --zone=us-central1-c --project={PROJECT} --quiet",
    ]
    positions = [sandbox.index(step) for step in steps]
    assert positions == sorted(positions), sandbox.calls()

    world = sandbox.world()
    assert [g["name"] for g in world["gateways"]] == ["ingress"]  # Istio's own Gateway makes nothing outside
    assert [n["name"] for n in world["negs"]] == ["k8s1-other-cluster"]
    assert world["backups"] == []
    assert [d["name"] for d in world["disks"]] == ["gke-gke-prod-platform-node"]  # boot disks go with nodes
    [listing] = sandbox.calls("gcloud compute disks list")
    assert "labels.goog-k8s-cluster-name=gke-prod" in listing and "created-for/pv/name" in listing
    assert not sandbox.calls("curl DELETE https://" + ENDPOINT + "/api/v1/namespaces/default/services/kubernetes")


def test_teardown_destroys_only_once_gke_has_deleted_the_load_balancer(sandbox):
    world = new_world()
    world["gateways"][0]["linger"] = 3
    sandbox.set(gateways=world["gateways"])
    assert sandbox.run("teardown.sh", stdin=f"{CLUSTER}\n").returncode == 0
    gateway_polls = [i for i, c in enumerate(sandbox.calls()) if c.endswith("/apis/gateway.networking.k8s.io/v1/gateways")]
    assert len(gateway_polls) == 5  # the listing before deleting, three with the gateway, one without
    assert gateway_polls[-1] < sandbox.index("gh workflow run")


def test_teardown_stops_before_destroying_while_the_load_balancer_remains(sandbox):
    world = new_world()
    world["gateways"][0]["linger"] = 1000
    sandbox.set(gateways=world["gateways"])
    result = sandbox.run("teardown.sh", stdin=f"{CLUSTER}\n", TEARDOWN_WAIT_SECONDS="0")
    assert result.returncode != 0 and "GKE has not deleted the load balancer" in result.stderr
    assert not sandbox.calls("gh workflow run")


def test_teardown_deletes_the_groups_gke_leaves_behind(sandbox):
    sandbox.set(neg_controller_works=False)
    result = sandbox.run("teardown.sh", stdin=f"{CLUSTER}\n", TEARDOWN_NEG_WAIT_SECONDS="0")
    assert result.returncode == 0, result.stdout + result.stderr
    deleted = sandbox.calls("gcloud compute network-endpoint-groups delete")
    assert len(deleted) == 4 and not [c for c in deleted if "other-cluster" in c]


@pytest.mark.parametrize("listing, message", [
    ("gateways", "listing the Gateways: HTTP 500"),
    ("negs", "cannot list the network endpoint groups"),
    ("backups", "listing the backups: HTTP 503"),
])
def test_teardown_never_takes_a_failed_listing_for_an_empty_one(sandbox, listing, message):
    """Each wait lists what is left; a listing that fails must stop it, not read as "nothing left"."""
    sandbox.set(breaks=listing, neg_controller_works=False)
    result = sandbox.run("teardown.sh", stdin=f"{CLUSTER}\n", TEARDOWN_NEG_WAIT_SECONDS="0")
    assert result.returncode != 0 and message in result.stderr, result.stderr
    assert not sandbox.calls("gh workflow run")


def test_teardown_carries_on_once_the_cluster_is_gone(sandbox):
    sandbox.set(cluster_exists=False)
    result = sandbox.run("teardown.sh", stdin=f"{CLUSTER}\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not sandbox.calls("curl GET https://" + ENDPOINT, "curl PATCH", "gcloud container clusters describe")
    assert sandbox.calls("gh workflow run terraform-destroy.yml")
    assert sandbox.calls("gcloud compute disks delete pvc-79db9fde")


def test_teardown_needs_no_backup_plan(sandbox):
    sandbox.set(backup_plan=False)
    assert sandbox.run("teardown.sh", stdin=f"{CLUSTER}\n").returncode == 0
    assert not sandbox.calls("curl DELETE https://gkebackup")


def test_teardown_keeps_the_volumes_when_the_destroy_fails(sandbox):
    sandbox.set(workflows={"terraform-destroy.yml": "failure"})
    result = sandbox.run("teardown.sh", stdin=f"{CLUSTER}\n")
    assert result.returncode != 0 and "terraform-destroy.yml failed" in result.stderr
    assert not sandbox.calls("gcloud compute disks delete")


def test_teardown_stops_when_the_cluster_refuses_a_change(sandbox):
    sandbox.set(kube_refuses=["PATCH"])
    result = sandbox.run("teardown.sh", stdin=f"{CLUSTER}\n")
    assert result.returncode != 0 and "scaling statefulsets/argocd-application-controller to zero: HTTP 403" in (
        result.stderr)
    assert not sandbox.calls("gh workflow run") and not sandbox.calls("curl DELETE")


@pytest.mark.parametrize("args", [["--yes"], ["prod", "staging"], ["--all", "prod"]])
def test_teardown_rejects_unknown_arguments(sandbox, args):
    result = sandbox.run("teardown.sh", *args)
    assert result.returncode == 2 and "Usage:" in result.stderr
    assert sandbox.calls() == []


def test_teardown_takes_the_cluster_down_by_its_key(sandbox):
    result = sandbox.run("teardown.sh", "prod", stdin=f"{CLUSTER}\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert sandbox.calls(f"gh workflow run terraform-destroy.yml --repo {REPOSITORY} --ref main -f cluster={CLUSTER}")
    assert "foundation/scripts/bootstrap.sh --cluster prod" in result.stdout


def test_teardown_refuses_a_cluster_config_toml_lacks(sandbox):
    result = sandbox.run("teardown.sh", "nope", stdin=f"{CLUSTER}\n")
    assert result.returncode != 0 and "config.toml has no cluster 'nope'" in result.stderr
    assert changes(sandbox) == []


def test_teardown_needs_the_key_of_one_of_several_clusters(sandbox):
    add_staging(sandbox)
    result = sandbox.run("teardown.sh", stdin=f"{CLUSTER}\n")
    assert result.returncode != 0 and "name one with --cluster <key> (prod, staging)" in result.stderr
    assert changes(sandbox) == []


# --- teardown.sh --all -----------------------------------------------------------------------------------

PLATFORM_PROJECTS = {  # each project's folders, nearest first
    PROJECT: ["f-gke-prod", "f-gke", "f-teams"], "globex-prod-net-spoke-0": ["f-net-prod", "f-net"],
    "globex-prod-audit-logs-0": [], "globex-prod-billing-exp-0": [], "globex-prod-iac-core-0": [],
}
FOLDERS = [  # FAST's: 0-org-setup's and 2-project-factory's
    ("f-net", "Networking", f"organizations/{ORG_ID}"), ("f-net-prod", "Production", "folders/f-net"),
    ("f-sec", "Security", f"organizations/{ORG_ID}"), ("f-sec-prod", "Production", "folders/f-sec"),
    ("f-teams", "Teams", f"organizations/{ORG_ID}"),
    ("f-gke", "GKE Platform", "folders/f-teams"), ("f-gke-prod", "Production", "folders/f-gke"),
]
AUDIT_BUCKET = "logging.googleapis.com/projects/globex-prod-audit-logs-0/locations/global/buckets/audit-logs"


def organization_world(sandbox: Sandbox, **changes: Any) -> None:
    """An organization the platform was built in, with what teardown.sh --all must leave alone."""
    projects = {pid: {"state": "ACTIVE", "org": ORG_ID, "folders": folders}
                for pid, folders in PLATFORM_PROJECTS.items()}
    projects["globex-fast-bootstrap"] = {"state": "DELETE_REQUESTED", "org": ORG_ID, "folders": []}
    sandbox.set(**({
        "projects": projects,
        "folders": [{"id": i, "name": n, "parent": parent} for i, n, parent in FOLDERS],
        "sinks": [{"name": "audit-logs", "destination": AUDIT_BUCKET},
                  {"name": "vpc-sc", "destination": AUDIT_BUCKET.removesuffix("audit-logs") + "vpc-sc"},
                  {"name": "someone-elses", "destination": "bigquery.googleapis.com/projects/other/datasets/x"}],
        "shared_vpc": {"host": "globex-prod-net-spoke-0", "attached": [PROJECT]},
        "variables": ["GCP_APPLY_ON_MERGE", "GCP_WORKLOAD_IDENTITY_PROVIDER", "UNRELATED"],
        "deploy_keys": [{"id": 7, "title": f"argocd ({PROJECT})"}, {"id": 8, "title": "someone else's"}],
    } | changes))


def all_deletions(sandbox: Sandbox) -> list[str]:
    return [c for c in sandbox.calls() if re.match(r"(gcloud|gh) .*\b(delete|remove|disable)\b", c)]


def test_teardown_all_needs_the_organizations_domain_typed(sandbox):
    organization_world(sandbox)
    result = sandbox.run("teardown.sh", "--all", stdin=f"{CLUSTER}\n")
    assert result.returncode != 0 and "nothing was deleted" in result.stderr
    assert all_deletions(sandbox) == [] and not sandbox.calls("gcloud organizations")


def test_teardown_all_leaves_no_project_in_the_organization(sandbox):
    organization_world(sandbox)
    result = sandbox.run("teardown.sh", "--all", stdin=f"{ORG_DOMAIN}\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"No projects remain in organization {ORG_ID}." in result.stdout
    world = sandbox.world()
    assert {pid for pid, p in world["projects"].items() if p["state"] == "ACTIVE"} == set()
    assert world["folders"] == []
    assert [s["name"] for s in world["sinks"]] == ["someone-elses"]
    assert world["variables"] == ["UNRELATED"]
    assert [k["id"] for k in world["deploy_keys"]] == [8]
    assert sandbox.calls("gh repo deploy-key delete") == [f"gh repo deploy-key delete 7 --repo {REPOSITORY}"]
    group = "group:gcp-organization-admins@globex.example"
    assert world["org_grants"] == [[group, "roles/logging.admin"], [group, "roles/iam.organizationRoleAdmin"]]
    assert not sandbox.calls("gh workflow run")  # the projects go, and their Terraform state with them


def test_teardown_all_goes_in_an_order_every_service_accepts(sandbox):
    organization_world(sandbox)
    assert sandbox.run("teardown.sh", "--all", stdin=f"{ORG_DOMAIN}\n").returncode == 0
    steps = [
        f"gh variable delete GCP_WORKLOAD_IDENTITY_PROVIDER --repo {REPOSITORY}",  # no deploy from here on
        "gcloud organizations add-iam-policy-binding",
        "curl PATCH https://" + ENDPOINT + "/apis/apps/v1/namespaces/argocd/statefulsets/argocd-application-controller/scale",
        "curl DELETE https://" + ENDPOINT + "/apis/gateway.networking.k8s.io/v1/namespaces/istio-ingress/gateways/edge",
        "curl DELETE https://" + ENDPOINT + "/api/v1/namespaces/istio-ingress/services/istio-ingressgateway",
        f"gcloud container clusters delete {CLUSTER} --project={PROJECT} --region=us-central1",
        f"gcloud compute shared-vpc associated-projects remove {PROJECT} --host-project=globex-prod-net-spoke-0",
        "gcloud compute shared-vpc disable globex-prod-net-spoke-0",
        f"gcloud projects delete {PROJECT}",
        "gcloud projects delete globex-prod-net-spoke-0",
        "gcloud projects delete globex-prod-iac-core-0",  # the Terraform state, last
        "gcloud logging sinks delete audit-logs",
        "gcloud resource-manager folders delete f-gke-prod",
        "gcloud resource-manager folders delete f-gke ",
        "gcloud resource-manager folders delete f-teams",
    ]
    positions = [sandbox.index(step) for step in steps]
    assert positions == sorted(positions), sandbox.calls()
    deleted = [c.split()[3] for c in sandbox.calls("gcloud projects delete")]
    assert deleted[-1] == "globex-prod-iac-core-0" and "globex-fast-bootstrap" not in deleted


def test_teardown_all_runs_again_after_a_failure(sandbox):
    organization_world(sandbox)
    assert sandbox.run("teardown.sh", "--all", stdin=f"{ORG_DOMAIN}\n").returncode == 0
    Path(sandbox.env["FAKE_LOG"]).unlink()
    result = sandbox.run("teardown.sh", "--all", stdin=f"{ORG_DOMAIN}\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert all_deletions(sandbox) == []
    assert f"Project {PROJECT} is gone already." in result.stdout


def test_teardown_all_takes_down_only_the_clusters_that_exist(sandbox):
    add_staging(sandbox)
    organization_world(sandbox)  # no project globex-prod-gke-1: staging was never built
    result = sandbox.run("teardown.sh", "--all", stdin=f"{ORG_DOMAIN}\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Project {STAGING_PROJECT} is gone already." in result.stdout
    assert [c.split()[5] for c in sandbox.calls("gcloud container clusters delete")] == [f"--project={PROJECT}"]


def test_teardown_all_never_deletes_a_project_of_another_organization(sandbox):
    organization_world(sandbox)
    world = sandbox.world()
    world["projects"]["globex-prod-audit-logs-0"]["org"] = "999"
    sandbox.set(projects=world["projects"])
    result = sandbox.run("teardown.sh", "--all", stdin=f"{ORG_DOMAIN}\n")
    assert result.returncode != 0 and f"project globex-prod-audit-logs-0 is not in organization {ORG_ID}" in (
        result.stderr)
    assert not sandbox.calls("gcloud projects delete globex-prod-audit-logs-0")


def test_teardown_all_finishes_what_a_lagging_project_list_made_an_earlier_run_keep(sandbox):
    organization_world(sandbox)
    world = sandbox.world()
    for project in world["projects"].values():
        project.update(state="DELETE_REQUESTED", listed=True)
    sandbox.set(projects=world["projects"], cluster_exists=False)
    result = sandbox.run("teardown.sh", "--all", stdin=f"{ORG_DOMAIN}\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "is kept" not in result.stderr
    assert sandbox.world()["folders"] == []
    assert not sandbox.calls("gcloud projects delete")


def test_teardown_all_deletes_the_temporary_project_of_an_earlier_prefix(sandbox):
    organization_world(sandbox)
    world = sandbox.world()
    world["projects"]["earlier-fast-bootstrap"] = {
        "state": "ACTIVE", "org": ORG_ID, "folders": [], "name": "FAST bootstrap - temporary"}
    sandbox.set(projects=world["projects"])
    result = sandbox.run("teardown.sh", "--all", stdin=f"{ORG_DOMAIN}\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "earlier-fast-bootstrap" in result.stdout.split("Rebuilding takes")[0]  # named before the question
    assert sandbox.world()["projects"]["earlier-fast-bootstrap"]["state"] == "DELETE_REQUESTED"
    assert sandbox.calls("gcloud projects delete")[-1].split()[3] == "globex-prod-iac-core-0"


def test_teardown_all_stops_at_a_folder_whose_parent_it_does_not_know(sandbox):
    organization_world(sandbox)
    config = sandbox.root / "foundation/data/2-project-factory/folders/gke-platform/.config.yaml"
    config.write_text(config.read_text().replace("$folder_ids:teams", "$folder_ids:nowhere"))
    result = sandbox.run("teardown.sh", "--all", stdin=f"{ORG_DOMAIN}\n")
    assert result.returncode != 0
    assert "folder gke-platform has an unknown parent: $folder_ids:nowhere" in result.stderr
    assert "cannot work out FAST's folders" in result.stderr
    assert not sandbox.calls("gcloud projects delete")


def test_teardown_all_keeps_what_it_did_not_make_and_says_so(sandbox):
    organization_world(sandbox)
    world = sandbox.world()
    world["projects"]["someone-elses-0"] = {"state": "ACTIVE", "org": ORG_ID, "folders": ["f-teams"]}
    sandbox.set(projects=world["projects"])
    result = sandbox.run("teardown.sh", "--all", stdin=f"{ORG_DOMAIN}\n")
    assert result.returncode != 0
    assert "folder Teams is kept: it still holds someone-elses-0" in result.stderr
    assert "These projects remain" in result.stderr and "  someone-elses-0" in result.stderr
    assert sandbox.world()["projects"]["someone-elses-0"]["state"] == "ACTIVE"
    assert [f["name"] for f in sandbox.world()["folders"]] == ["Teams"]


def test_teardown_all_deletes_the_foundations_files_on_this_machine(sandbox):
    organization_world(sandbox)
    outputs = Path(sandbox.env["FAST_CONFIG_DIR"])
    (outputs / "providers").mkdir(parents=True)
    (outputs / "providers" / "0-org-setup-providers.tf").write_text("")
    stage = Path(sandbox.env["FAST_STAGES_DIR"]) / "0-org-setup"
    stage.mkdir(parents=True)
    (stage / "main.tf").write_text("")
    (stage / "0-org-setup-providers.tf").symlink_to(outputs / "providers" / "0-org-setup-providers.tf")
    for name in ("terraform.tfstate", "terraform.tfstate.backup", "0-globals.auto.tfvars.json"):
        (stage / name).write_text("{}")
    (stage / ".terraform").mkdir()
    layer = sandbox.root / "infra" / "envs" / "prod" / "2-cluster"
    (layer / "prod.tfplan").write_text("")

    result = sandbox.run("teardown.sh", "--all", stdin=f"{ORG_DOMAIN}\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not outputs.exists()
    assert sorted(p.name for p in stage.iterdir()) == ["main.tf"]  # FAST's own files stay
    assert not (layer / "prod.tfplan").exists() and (layer / "main.tf").exists()
    assert sandbox.calls("gcloud config unset project")


# --- the terraform-destroy workflow ----------------------------------------------------------------------

def destroy_steps() -> list[dict[str, Any]]:
    return DESTROY_WORKFLOW["jobs"]["destroy"]["steps"]


def step_index(name: str) -> int:
    return next(i for i, s in enumerate(destroy_steps()) if s.get("name") == name or name in s.get("uses", ""))


def test_destroy_runs_only_by_hand_from_main_in_production():
    assert list(DESTROY_WORKFLOW[True]) == ["workflow_dispatch"]  # PyYAML reads the key `on` as True
    jobs = DESTROY_WORKFLOW["jobs"]
    assert jobs["destroy"]["environment"] == "production"
    assert "github.ref == 'refs/heads/main'" in jobs["confirm"]["if"] and jobs["destroy"]["needs"] == "confirm"


def test_destroy_never_runs_alongside_a_deploy_of_the_same_cluster():
    """Both take the cluster's own group: one cluster's deploy never waits on another's destroy."""
    destroy = DESTROY_WORKFLOW["jobs"]["destroy"]["concurrency"]
    apply = DEPLOY_WORKFLOW["jobs"]["apply"]["concurrency"]
    assert destroy["group"] == "terraform-${{ needs.confirm.outputs.key }}"
    assert apply["group"] == "terraform-${{ matrix.cluster }}"
    assert destroy["cancel-in-progress"] is False and apply["cancel-in-progress"] is False
    assert "concurrency" not in DESTROY_WORKFLOW and "concurrency" not in DEPLOY_WORKFLOW


def test_destroy_confirms_before_anything_can_change():
    assert DESTROY_WORKFLOW["jobs"]["destroy"]["needs"] == "confirm"
    confirm_uses = [s.get("uses", "") for s in DESTROY_WORKFLOW["jobs"]["confirm"]["steps"]]
    assert not [u for u in confirm_uses if "auth" in u]  # no credentials before the confirmation
    order = [step_index(name) for name in ("google-github-actions/auth", "Lift deletion protection",
                                           "Destroy layer 2", "Forget layer 3")]
    assert order == sorted(order)


def confirm(sandbox_root: Path, confirmation: str) -> subprocess.CompletedProcess[str]:
    [step] = [s for s in DESTROY_WORKFLOW["jobs"]["confirm"]["steps"] if s.get("id") == "key"]
    env = {**os.environ, "CONFIRMATION": confirmation, "GITHUB_OUTPUT": str(sandbox_root / "output")}
    env.pop("PLATFORM_CONFIG", None)
    return subprocess.run(["bash", "-c", step["run"]], cwd=sandbox_root, env=env, capture_output=True, text=True)


@pytest.mark.parametrize("confirmation, key", [(CLUSTER, "prod"), ("gke-staging", "staging"), ("gke-other", None),
                                               ("", None), ("prod", None)])
def test_destroy_confirmation_names_a_configured_cluster(sandbox, confirmation, key):
    add_staging(sandbox)
    result = confirm(sandbox.root, confirmation)
    assert (result.returncode == 0) == (key is not None), result.stdout + result.stderr
    if key:
        assert (sandbox.root / "output").read_text() == f"key={key}\n"
    else:
        assert "its clusters are: gke-prod, gke-staging" in result.stdout


@pytest.mark.parametrize("actions, lifts", [
    ([["update"], ["no-op"]], True),  # the cluster exists: turn the protection off
    ([["create"], ["create"]], False),  # the cluster is gone: the plan would build it again
    ([["delete", "create"]], True),  # a replacement still needs the protection off
    ([], True),
])
def test_destroy_lifts_the_protection_only_from_an_existing_cluster(actions, lifts):
    run = destroy_steps()[step_index("Lift deletion protection")]["run"]
    check = re.search(r"python3 -c '\n(.*?)'", run, re.DOTALL).group(1)
    plan = {"resource_changes": [{"change": {"actions": a}} for a in actions]}
    result = subprocess.run([sys.executable, "-c", check], input=json.dumps(plan), capture_output=True, text=True)
    assert (result.returncode == 0) == lifts, result.stderr


def test_destroy_forgets_layer_3_addresses_verbatim():
    """Addresses such as kubernetes_secret_v1.this["name"] hold quotes that xargs would otherwise strip."""
    run = destroy_steps()[step_index("Forget layer 3")]["run"]
    assert 'xargs -r -d "\\n"' in run
