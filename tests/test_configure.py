"""config.toml and foundation/scripts/configure.py, which propagates it.

The configuration is the only file administrators author, so these tests check that every setting is used,
that every value arrives intact, that a different administrator's values replace all of ours, and that each
cluster's files come and go with its [clusters.<key>] table.
"""

from __future__ import annotations

import copy as copying
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from conftest import EXAMPLE_CONFIG as CONFIG, MANAGED_ROOTS, REPO_ROOT

SCRIPTS = REPO_ROOT / "foundation" / "scripts"

_spec = importlib.util.spec_from_file_location("configure", SCRIPTS / "configure.py")
configure = importlib.util.module_from_spec(_spec)
sys.modules["configure"] = configure  # dataclasses look their module up
_spec.loader.exec_module(configure)

# Another administrator's answers: every setting differs from this repository's. Two clusters, neither
# called prod; the second overrides some defaults.
OTHER = """
[organization]
domain = "acme.example"
id = 987654321098
customer_id = "C0zz9yy8x"
billing_account = "ABCDEF-012345-6789AB"
admin_group = "platform-owners@acme.example"
[projects]
prefix = "acme"
iac = "automation-0"
audit_logs = "logs-0"
billing_export = "billing-0"
network = "network-0"
[github]
repository = "acme-inc/platform"
private = false
apply_on_merge = true
[location]
region = "europe-west1"
zones = "single"
zone = "europe-west1-c"
[edge]
domain = "gke.acme.example"
cloud_armor = "enforce"
[cluster]
machine_type = "n2d-standard-8"
min_nodes_per_zone = 2
max_nodes_per_zone = 5
node_disk_gb = 80
spot_nodes = true
deletion_protection = false
[security]
binary_authorization = "ENFORCE"
kyverno = "enforce"
secret_manager_addon = true
[backup]
enabled = false
namespaces = ["monitoring", "apps-shop"]
retain_days = 14
[monitoring]
metrics_retention = "90d"
metrics_storage = "200Gi"
tracing = "full"
trace_sample_percent = 25
alert_receiver = "slack"
slack_channel = "#acme-alerts"
uptime_channels = ["projects/acme-cluster-0/notificationChannels/42"]
kiali = true
slo = true
[access]
ui = "none"
argocd_members = ["group:sre@acme.example"]
grafana_members = ["group:sre@acme.example", "user:ana@acme.example"]
kiali_members = []
[apps]
namespaces = ["apps-shop"]

[clusters.main]
project = "cluster-0"
cluster.name = "main"
network = { nodes = "10.64.0.0/24", pods = "10.65.0.0/18", services = "10.66.0.0/22", control_plane = "172.20.0.0/28" }

[clusters.eu4]
project = "cluster-1"
cluster.name = "second"
network = { nodes = "10.80.0.0/24", pods = "10.81.0.0/18", services = "10.82.0.0/22", control_plane = "172.20.0.16/28" }
location = { region = "europe-west4", zones = "multi" }
monitoring.tracing = "off"
"""

# A second cluster for tests/config.toml.
STAGING = """
[clusters.staging]
project = "prod-gke-1"
cluster.name = "gke-staging"
network = { nodes = "10.11.0.0/24", pods = "10.20.64.0/18", services = "10.30.4.0/22", control_plane = "172.16.0.16/28" }
"""


@pytest.fixture
def copy(configured_repo: Path, tmp_path: Path) -> Path:
    """tests/config.toml, the script, the templates and every managed file, outside the repository."""
    return Path(shutil.copytree(configured_repo, tmp_path / "copy"))


def run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "PLATFORM_CONFIG"}
    return subprocess.run([sys.executable, str(root / "foundation" / "scripts" / "configure.py"), *args],
                          env=env, capture_output=True, text=True, timeout=30)


def configure_with(root: Path, text: str) -> None:
    (root / "config.toml").write_text(text)
    result = run(root)
    assert result.returncode == 0, result.stderr


def snapshot(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for r in configure.MANAGED_ROOTS for p in sorted((root / r).rglob("*"))
            if p.name.endswith(configure.MANAGED_SUFFIXES)}


def cluster_files(key: str, project: str) -> dict[str, str]:
    """Where configure.py puts each template's copy for a cluster: path => template."""
    return {pattern.format(key=key, project=project): template for template, pattern in configure.CLUSTER_FILES.items()}


def markers(files: dict[str, str]) -> list[tuple[str, str, str]]:
    """(file, setting, managed line) of every marker."""
    found = []
    for path, text in files.items():
        lines = text.split("\n")
        found += [(path, m[1], lines[i + 1]) for i, line in enumerate(lines) if (m := configure.MARKER.fullmatch(line))]
    return found


def settings_for(text: str) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """The values a configuration gives the organization's files, and each cluster's files, by key."""
    config = configure.config_from(tomllib.loads(text))
    organization = configure.organization_settings(config)
    return organization, {key: organization | configure.cluster_settings(organization, key, c)
                          for key, c in config.clusters.items()}


def parsed(value: str, path: str) -> Any:
    return yaml.safe_load(value) if path.endswith(".yaml") else json.loads(value)


# --- this repository ---------------------------------------------------------------------------------------

def test_the_repository_is_configured():
    """Fails when config.toml was edited without running configure.py, or a managed value was edited by hand."""
    result = run(REPO_ROOT, "--check")
    assert result.returncode == 0, result.stderr


def test_paths_name_the_config_and_every_folder_written(copy):
    """bootstrap.sh commits exactly these, so a managed file outside them would never reach CI or Argo CD."""
    result = run(copy, "--paths")
    assert result.returncode == 0, result.stderr
    config, *roots = result.stdout.splitlines()
    assert config == "config.toml" and roots == list(configure.MANAGED_ROOTS) == list(MANAGED_ROOTS)
    assert all((copy / root).is_dir() for root in roots)
    assert all(pattern.startswith(configure.MANAGED_ROOTS) for pattern in configure.CLUSTER_FILES.values())


def test_clusters_lists_each_key(copy):
    configure_with(copy, CONFIG.read_text() + STAGING)
    result = run(copy, "--clusters")
    assert result.returncode == 0 and result.stdout.split() == ["prod", "staging"]


def leaves(table: dict[str, Any], path: tuple[str, ...] = ()) -> dict[tuple[str, ...], Any]:
    """Every value of a TOML document by its path of keys."""
    found = {}
    for key, value in table.items():
        found |= leaves(value, (*path, key)) if isinstance(value, dict) else {(*path, key): value}
    return found


def with_value(document: dict[str, Any], path: tuple[str, ...], value: Any) -> dict[str, Any]:
    changed = copying.deepcopy(document)
    table = changed
    for key in path[:-1]:
        table = table.setdefault(key, {})
    table[path[-1]] = value
    return changed


def test_every_setting_is_used():
    """A setting nothing reads would look like a decision and do nothing."""
    ours, other = tomllib.loads(CONFIG.read_text()), tomllib.loads(OTHER)
    # Our cluster's settings against the other administrator's first cluster.
    prod, main = ours["clusters"]["prod"], other["clusters"]["main"]
    top = {path: value for path, value in leaves(ours).items() if path[0] != "clusters"}
    other_top = {path: value for path, value in leaves(other).items() if path[0] != "clusters"}
    assert {".".join(path) for path in top} == set(configure.TOP_LEVEL_RULES) == {".".join(path) for path in other_top}
    assert {".".join(path) for path in leaves(prod)} == set(configure.OWN_SETTINGS) == {".".join(p) for p in leaves(main)}
    differences = {path: other_top[path] for path in top} | {
        ("clusters", "prod", *path): value for path, value in leaves(main).items()}
    assert [path for path, value in differences.items() if leaves(ours)[path] == value] == [], "OTHER must differ in every setting"

    used = {setting for _, setting, _ in markers(snapshot(REPO_ROOT) | {
        str(path): path.read_text() for path in (REPO_ROOT / configure.TEMPLATES).iterdir()})}
    for script in SCRIPTS.glob("*.sh"):
        used |= set(re.findall(r"\$\((?:cluster_)?setting ([\w.]+)", script.read_text()))

    def outputs(document: dict[str, Any]) -> dict[str, Any]:
        # Unchecked: one setting of another organization alone, such as its domain, is not a valid whole.
        return configure.all_settings(configure.merged(document))

    for path, value in differences.items():
        # location.zone only matters for a single zone, so changes are tried from there.
        base = with_value(ours, ("location", "zones"), "single") if path == ("location", "zone") else ours
        before, after = outputs(base), outputs(with_value(base, path, value))
        changed = {re.sub(r"^clusters\.\w+\.", "", name) for name in after if after[name] != before.get(name)}
        assert changed & used, f"{'.'.join(path)} is not used anywhere"


def test_every_ui_has_its_own_members():
    """The UIs with IAP members are the UIs the platform publishes, by the same names in every file."""
    helpers = (REPO_ROOT / "gitops" / "platform" / "templates" / "_helpers.tpl").read_text()
    published = set(re.findall(r'"host" \(printf "([a-z]+)\.%s"', helpers))
    layer2 = (REPO_ROOT / "infra" / "envs" / "prod" / "2-cluster" / "main.tf").read_text()
    granted = dict(re.findall(r"^\s+([a-z]+)\s+= var\.([a-z]+_ui_members)$", layer2, re.MULTILINE))
    assert published == set(configure.UIS) == set(granted)
    assert granted == {ui: f"{ui}_ui_members" for ui in configure.UIS}
    tfvars = (REPO_ROOT / configure.TEMPLATES / "cluster.tfvars").read_text()
    for ui in configure.UIS:
        assert f"# config: access.{ui}_members\n{ui}_ui_members = " in tfvars, ui


def test_terraform_values_have_no_comment_after_them():
    """terraform fmt aligns such comments, so a value of another length would fail `make fmt-check`."""
    files = snapshot(REPO_ROOT) | {str(p): p.read_text() for p in (REPO_ROOT / configure.TEMPLATES).iterdir()}
    lines = [line for path, _, line in markers(files) if path.endswith((".tfvars", ".hcl", ".example"))]
    assert lines and [line for line in lines if configure.MANAGED_LINE.fullmatch(line)["tail"].strip()] == []


# --- another administrator ---------------------------------------------------------------------------------

def test_another_administrators_values_replace_all_of_ours(copy):
    configure_with(copy, OTHER)
    assert run(copy, "--check").returncode == 0

    ours = leaves(tomllib.loads(CONFIG.read_text()))
    identifying = [str(value) for path, value in ours.items()
                   if path[0] in ("organization", "projects", "clusters") or path in (("github", "repository"), ("edge", "domain"), ("location", "region"))
                   if value and path != ("projects", "prefix")] + ["globex"]
    for path, text in snapshot(copy).items():
        assert [v for v in identifying if v in text] == [], path


def test_each_cluster_gets_its_files_and_the_old_ones_go(copy):
    before = snapshot(copy)
    configure_with(copy, OTHER)
    after = snapshot(copy)
    ours = cluster_files("prod", "prod-gke-0")
    theirs = cluster_files("main", "cluster-0") | cluster_files("eu4", "cluster-1")
    assert set(before) - set(after) == set(ours)
    assert set(after) - set(before) == set(theirs)


def test_values_arrive_intact(copy):
    configure_with(copy, OTHER)
    organization, clusters = settings_for(OTHER)
    files = snapshot(copy)
    for path, setting, line in markers(files):
        header = configure.HEADER.match(files[path])
        expected = clusters[header[1]][setting] if header else organization[setting]
        value = parsed(configure.MANAGED_LINE.fullmatch(line)["value"], path)
        assert value == expected and type(value) is type(expected), f"{path}: {line}"


def test_a_cluster_table_overrides_the_defaults(copy):
    configure_with(copy, OTHER)
    tfvars = {key: (copy / f"infra/envs/prod/clusters/{key}.tfvars").read_text() for key in ("main", "eu4")}
    values = {key: yaml.safe_load((copy / f"gitops/platform/values-{key}.yaml").read_text()) for key in ("main", "eu4")}
    assert 'region = "europe-west1"' in tfvars["main"] and 'region = "europe-west4"' in tfvars["eu4"]
    assert 'cluster_location_type = "zonal"' in tfvars["main"] and 'cluster_location_type = "regional"' in tfvars["eu4"]
    assert values["main"]["observability"]["tracing"]["mode"] == "full"
    assert values["eu4"]["observability"]["tracing"]["mode"] == "off"
    # Each cluster is served from its own subdomain of the platform's.
    assert 'domain = "main.gke.acme.example"' in tfvars["main"] and 'domain = "eu4.gke.acme.example"' in tfvars["eu4"]
    # One NAT per region with a cluster.
    vpc = yaml.safe_load((copy / "foundation/data/2-networking/vpcs/prod/.config.yaml").read_text())
    assert vpc["nat_config"] == {"nat-primary": {"region": "$locations:primary"}, "nat-europe-west4": {"region": "europe-west4"}}


def test_only_managed_values_change(copy):
    """In the files that stay; a cluster's new files are its templates with its values."""
    before = snapshot(copy)
    configure_with(copy, OTHER)
    after = snapshot(copy)
    templates = {path: template for key, project in (("main", "cluster-0"), ("eu4", "cluster-1"))
                 for path, template in cluster_files(key, project).items()}
    for path, text in after.items():
        if path in before:
            old = before[path]
        else:
            header, text = text.split("\n", 1)
            assert header == f"# config-cluster: {configure.HEADER.match(header + chr(10))[1]} {templates[path]}"
            old = (copy / configure.TEMPLATES / templates[path]).read_text()
        old_lines, new_lines = old.split("\n"), text.split("\n")
        assert len(old_lines) == len(new_lines), path
        for i, (a, b) in enumerate(zip(old_lines, new_lines)):
            assert a == b or configure.MARKER.fullmatch(old_lines[i - 1]), f"{path}:{i + 1}"
            tail = configure.MANAGED_LINE.fullmatch(a)["tail"] if a != b else ""
            assert b.endswith(tail), f"{path}:{i + 1} lost its comment"


# --- clusters coming and going -----------------------------------------------------------------------------

def test_a_second_cluster_changes_no_file_of_the_first(copy):
    before = snapshot(copy)
    configure_with(copy, CONFIG.read_text() + STAGING)
    after = snapshot(copy)
    staging = cluster_files("staging", "prod-gke-1")
    assert set(after) - set(before) == set(staging)
    assert {path for path in before if before[path] != after[path]} == {
        "foundation/data/2-networking/vpcs/prod/firewall-rules/default-ingress.yaml"}
    rules = yaml.safe_load(after["foundation/data/2-networking/vpcs/prod/firewall-rules/default-ingress.yaml"])
    assert rules["ingress"]["prod-0-allow-gke-control-plane-webhooks"]["source_ranges"] == ["172.16.0.0/28", "172.16.0.16/28"]
    tfvars = after["infra/envs/prod/clusters/staging.tfvars"]
    assert 'env = "staging"' in tfvars and 'subnetwork        = "staging-gke"' in tfvars
    assert 'domain = "staging.infra.globex.example"' in tfvars
    assert 'credentials_secret = "projects/globex-prod-gke-1/secrets/argocd-repo-credentials"' in tfvars


def test_a_cluster_keeps_its_fine_tuning(copy):
    values = copy / "gitops/platform/values-prod.yaml"
    values.write_text(values.read_text().replace("accessLogs: false", "accessLogs: true"))
    config = (copy / "config.toml").read_text()
    configure_with(copy, config.replace('tracing = "sampled"', 'tracing = "full"'))
    tuned = yaml.safe_load(values.read_text())
    assert tuned["mesh"]["accessLogs"] is True and tuned["observability"]["tracing"]["mode"] == "full"


def test_removing_a_cluster_deletes_only_its_files(copy):
    before = snapshot(copy)
    configure_with(copy, CONFIG.read_text() + STAGING)
    result = run(copy)
    assert result.returncode == 0
    (copy / "config.toml").write_text(CONFIG.read_text())
    result = run(copy)
    assert result.returncode == 0, result.stderr
    assert snapshot(copy) == before
    assert all(f"deleted {path}" in result.stdout for path in cluster_files("staging", "prod-gke-1"))


def test_a_cluster_file_someone_else_wrote_stops_everything(copy):
    """configure.py only replaces or deletes files it made, whose first line says so."""
    mine = copy / "foundation/data/2-project-factory/projects/prod-gke-1.yaml"
    mine.write_text("name: prod-gke-1\n")
    before = snapshot(copy)
    (copy / "config.toml").write_text(CONFIG.read_text() + STAGING)
    result = run(copy)
    assert result.returncode != 0 and "move it away" in result.stderr
    assert snapshot(copy) == before


def test_a_copy_of_a_removed_cluster_stops_everything(copy):
    """A standalone-mode copy of the example names its cluster: once the cluster goes, someone has to decide."""
    configure_with(copy, CONFIG.read_text() + STAGING)
    example = copy / "infra/envs/prod/1-project/staging.tfvars.example"
    (example.parent / "staging.tfvars").write_text(example.read_text())
    before = snapshot(copy)
    (copy / "config.toml").write_text(CONFIG.read_text())
    result = run(copy)
    assert result.returncode != 0 and "staging.tfvars is cluster staging's" in result.stderr
    assert snapshot(copy) == before


# --- reporting ---------------------------------------------------------------------------------------------

def test_list_prints_the_organization_then_each_cluster(copy):
    configure_with(copy, CONFIG.read_text() + STAGING)
    lines = run(copy, "--list").stdout.splitlines()
    assert "edge.domain=infra.globex.example" in lines and 'clusters=["prod", "staging"]' in lines
    assert "clusters.prod.edge.domain=prod.infra.globex.example" in lines
    assert "clusters.staging.cluster.name=gke-staging" in lines
    assert "clusters.staging.projects.cluster_id=globex-prod-gke-1" in lines


def test_check_reports_and_changes_nothing(copy):
    before = snapshot(copy)
    config = (copy / "config.toml").read_text()
    (copy / "config.toml").write_text(config.replace("infra.globex.example", "other.globex.example"))
    for mode in ("--check", "--list"):
        result = run(copy, mode)
        assert result.returncode == 1 and result.stdout == ""
        assert "infra/envs/prod/clusters/prod.tfvars" in result.stderr
        assert "foundation/data/2-networking/dns/zones/platform-edge.yaml" in result.stderr
    assert snapshot(copy) == before


def test_says_what_to_run_for_a_change_in_order(copy):
    config = (copy / "config.toml").read_text()
    (copy / "config.toml").write_text(config.replace('control_plane = "172.16.0.0/28"', 'control_plane = "172.16.1.0/28"'))
    steps = run(copy).stdout.split("take effect")[1]
    assert steps.index("apply 2-networking") < steps.index("terraform-deploy") < steps.index("Argo CD")
    assert "0-org-setup" not in steps


# --- refusals ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("old", "new", "message"), [
    ("id = 210987654321", 'id = "210987654321"', "organization.id: expected the organization's number"),
    ('prefix = "globex"', 'prefix = "globex-prod"', "projects.prefix: expected at most 8"),
    ('network = "prod-net-spoke-0"', 'network = "a-very-long-network-project-0"', "longer than 30 characters"),
    ('network = "prod-net-spoke-0"', 'network = "prod-gke-0"', "every project needs its own name"),
    ('zones = "multi"', 'zones = "regional"', 'location.zones: expected "multi" or "single"'),
    ('zones = "multi"\nzone = "us-central1-a"', 'zones = "single"\nzone = "us-east1-b"', "us-east1-b is not in us-central1"),
    ('services = "10.30.0.0/22"', 'services = "10.20.4.0/22"', "network.pods overlaps network.services"),
    ('nodes = "10.10.0.0/24"', 'nodes = "10.10.0.5/24"', "clusters.prod.network.nodes: expected a private IPv4 range"),
    ("max_nodes_per_zone = 2", "max_nodes_per_zone = 0", "cluster.max_nodes_per_zone: expected a whole number"),
    ("min_nodes_per_zone = 1", "min_nodes_per_zone = 3", "is larger than cluster.max_nodes_per_zone"),
    ("spot_nodes = false", "spot_nodes = 0", "cluster.spot_nodes: expected true or false"),
    ('argocd_members = ["user:operator@globex.example"]\ngrafana_members = ["user:operator@globex.example"]\n'
     'kiali_members = ["user:operator@globex.example"]',
     "argocd_members = []\ngrafana_members = []\nkiali_members = []",
     "list who may open each UI in access.argocd_members, access.grafana_members, access.kiali_members"),
    ('grafana_members = ["user:operator@globex.example"]', 'grafana_members = ["user:operator@gmail.com"]',
     "access.grafana_members: user:operator@gmail.com is not in globex.example"),
    ('kiali_members = ["user:operator@globex.example"]', 'kiali_members = ["domain:example.com"]',
     "access.kiali_members: domain:example.com is not in globex.example"),
    ("private = true\n", "", "github.private: missing"),
    ("private = true\n", "private = true\nprivat = true\n", "github.privat: unknown setting"),
    ("private = true\n", "private = yes\n", "is not valid TOML"),
    # clusters
    ('[cluster]\n', '[cluster]\nname = "gke-other"\n', "cluster.name: each cluster has its own"),
    ('cluster.name = "gke-prod"\n', "", "clusters.prod.cluster.name: missing"),
    ('[clusters.prod]', '[clusters.Prod-1]', "a cluster's key is 1 to 10 lowercase letters and digits"),
    ('cluster.name = "gke-prod"\n', 'cluster.name = "gke-prod"\nedge.domain = "prod.example.com"\n',
     "clusters.prod.edge.domain: applies to the whole organization"),
    ('cluster.name = "gke-prod"\n', 'cluster.name = "gke-prod"\ncluster.colour = "red"\n',
     "clusters.prod.cluster.colour: unknown setting"),
    ('[clusters.prod] # permanent', "[elsewhere]", "add a [clusters.<key>] table for each cluster"),
])
def test_refuses_invalid_settings(copy, old, new, message):
    before = snapshot(copy)
    config = (copy / "config.toml").read_text()
    assert config.count(old) == 1, old
    (copy / "config.toml").write_text(config.replace(old, new))
    result = run(copy)
    assert result.returncode != 0
    assert message in result.stderr
    assert snapshot(copy) == before


@pytest.mark.parametrize(("old", "new", "message"), [
    ('nodes = "10.11.0.0/24"', 'nodes = "10.10.0.128/25"', "clusters.prod: network.nodes overlaps clusters.staging: network.nodes"),
    ('control_plane = "172.16.0.16/28"', 'control_plane = "172.16.0.0/28"',
     "clusters.prod: network.control_plane overlaps clusters.staging: network.control_plane"),
    ('cluster.name = "gke-staging"', 'cluster.name = "gke-prod"', "every cluster needs its own cluster.name, and gke-prod"),
    ('project = "prod-gke-1"', 'project = "prod-gke-0"', "every project needs its own name, and prod-gke-0"),
])
def test_refuses_clusters_that_collide(copy, old, new, message):
    before = snapshot(copy)
    assert STAGING.count(old) == 1, old
    (copy / "config.toml").write_text(CONFIG.read_text() + STAGING.replace(old, new))
    result = run(copy)
    assert result.returncode != 0
    assert message in result.stderr
    assert snapshot(copy) == before


def test_reports_every_problem_at_once(copy):
    config = (copy / "config.toml").read_text()
    (copy / "config.toml").write_text(config.replace("id = 210987654321", "id = 0").replace('prefix = "globex"', 'prefix = ""'))
    errors = run(copy).stderr
    assert "organization.id" in errors and "projects.prefix" in errors


@pytest.mark.parametrize(("setting", "hint"), [("cluster.colour", False), ("cluster.name", True), ("projects.cluster_id", True)])
def test_an_unknown_marker_changes_no_file(copy, setting, hint):
    """The organization's files have no cluster's values: there may be several clusters."""
    values = copy / "gitops" / "platform" / "values.yaml"
    values.write_text(values.read_text() + f"# config: {setting}\ncolour: red\n")
    before = snapshot(copy)
    (copy / "config.toml").write_text(OTHER)
    result = run(copy)
    assert result.returncode != 0 and f"unknown setting {setting}" in result.stderr
    assert ("each cluster has its own" in result.stderr) is hint
    assert snapshot(copy) == before


@pytest.mark.parametrize("value", ["true", "No", "null", "123", "1e3", "2026-12-21", "#channel", "", "a: b", "012345-678901-234567"])
def test_ambiguous_strings_stay_strings_in_yaml(value):
    assert yaml.safe_load(configure.literal(value, Path("x.yaml"))) == value


@pytest.mark.parametrize("command", [["fast.sh", "bootstrap-project"], ["setup-dns.sh"], ["setup-github.sh"],
                                     ["grant-bootstrap-roles.sh", "--account", "a@example.com"]], ids=lambda c: c[0])
def test_scripts_refuse_a_config_that_was_not_propagated(tmp_path, command):
    """They would act on the new values while Terraform still has the old ones."""
    gcloud = tmp_path / "bin" / "gcloud"
    gcloud.parent.mkdir()
    gcloud.write_text(f'#!/usr/bin/env bash\necho "$*" >> "{tmp_path}/calls"\n')
    gcloud.chmod(0o755)
    config = tmp_path / "config.toml"
    config.write_text(CONFIG.read_text().replace("infra.globex.example", "other.globex.example"))
    env = {**os.environ, "PLATFORM_CONFIG": str(config), "PATH": f"{gcloud.parent}:{os.environ['PATH']}"}
    result = subprocess.run(["bash", str(SCRIPTS / command[0]), *command[1:]], cwd=REPO_ROOT, env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert "Run foundation/scripts/configure.py" in result.stderr
    assert not (tmp_path / "calls").exists()
