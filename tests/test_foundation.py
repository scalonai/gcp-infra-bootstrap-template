"""Layer 1 (FAST) data: schema validity, and agreement with what layers 2-4 assume.

The org admin runs FAST once, far from this repository's CI, so a typo or a drifted value would only
surface as a failed apply in the organization (or a cluster that cannot reach its webhooks). These
tests catch both offline: every dataset file is validated against the FAST schema its header names,
and the values shared across layers (network plan, region, APIs, CI identity, state folder) are
compared with the Terraform and Helm code that consumes them.
"""

from __future__ import annotations

import ipaddress
import os
import re
import subprocess
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import jsonschema
import pytest
import yaml

from conftest import REPO_ROOT

DATA = REPO_ROOT / "foundation" / "data"
FABRIC = REPO_ROOT / "foundation" / "fabric"
INFRA = REPO_ROOT / "infra"
ORG_DEFAULTS = DATA / "0-org-setup" / "defaults.yaml"
CONFIG = REPO_ROOT / "config.toml"
GRANT_SCRIPT = REPO_ROOT / "foundation" / "scripts" / "grant-bootstrap-roles.sh"
SCHEMA_HEADER = re.compile(r"^# yaml-language-server: \$schema=(\S+)$", re.MULTILINE)
# Resource Manager rules: 6-30 characters, lowercase letters, digits and hyphens, starting with a letter.
PROJECT_ID = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
FAST_PROJECT_FILES = sorted(DATA.rglob("projects/**/*.yaml"))
DATASET_FILES = sorted(DATA.rglob("*.yaml"))
VPC = DATA / "2-networking" / "vpcs" / "prod"
DNS_ZONES = sorted((DATA / "2-networking" / "dns" / "zones").glob("*.yaml"))


@dataclass(frozen=True)
class Cluster:
    """One cluster of config.toml, and its files (templates/cluster, written by configure.py)."""
    key: str
    project_name: str

    @property
    def tfvars(self) -> Path:
        return INFRA / "envs" / "prod" / "clusters" / f"{self.key}.tfvars"

    @property
    def subnet(self) -> Path:
        return VPC / "subnets" / f"{self.key}-gke.yaml"

    @property
    def project(self) -> Path:
        return DATA / "2-project-factory" / "projects" / f"{self.project_name}.yaml"

    @property
    def standalone(self) -> Path:
        return INFRA / "envs" / "prod" / "1-project" / f"{self.key}.tfvars.example"

    @property
    def values(self) -> Path:
        return REPO_ROOT / "gitops" / "platform" / f"values-{self.key}.yaml"


CLUSTERS = [Cluster(key, table["project"]) for key, table in tomllib.loads(CONFIG.read_text())["clusters"].items()]
each_cluster = pytest.mark.parametrize("cluster", CLUSTERS, ids=lambda c: c.key)


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text()) or {}


@lru_cache(maxsize=None)
def schema_validator(path: Path) -> jsonschema.Draft7Validator:
    schema = yaml.safe_load(path.read_text())  # JSON is YAML
    jsonschema.Draft7Validator.check_schema(schema)
    return jsonschema.Draft7Validator(schema)


def hcl_string(text: str, key: str) -> str:
    """The quoted value of the first `key = "value"` line (enough for this repository's tfvars)."""
    match = re.search(rf'^\s*{re.escape(key)}\s*=\s*"([^"]*)"', text, re.MULTILINE)
    assert match, f"{key} not found"
    return match.group(1)


def hcl_string_list(text: str, key: str) -> list[str]:
    match = re.search(rf"^\s*{re.escape(key)}\s*=\s*\[(.*?)\]", text, re.MULTILINE | re.DOTALL)
    assert match, f"{key} not found"
    return re.findall(r'"([^"]+)"', match.group(1))


def fast_prefix() -> str:
    """The one prefix: stage 0 sets it, and the networking and project-factory stages inherit it."""
    return load(ORG_DEFAULTS)["projects"]["defaults"]["prefix"]


def hcl_block(text: str, key: str) -> dict[str, str]:
    """The quoted values of a top-level `key = { ... }` block."""
    block = re.search(rf"^{re.escape(key)}\s*=\s*\{{(.*?)^\}}", text, re.MULTILINE | re.DOTALL)
    assert block, f"{key} block not found"
    return dict(re.findall(r'^\s*(\w+)\s*=\s*"([^"]*)"', block.group(1), re.MULTILINE))


def tfvars_network(cluster: Cluster) -> dict[str, str]:
    return hcl_block(cluster.tfvars.read_text(), "network")


def primary_region() -> str:
    return load(DATA / "2-networking" / "defaults.yaml")["context"]["locations"]["primary"]


def resolved_region(region: str) -> str:
    """A region as FAST's 2-networking stage reads it: a $locations: name or a region."""
    return primary_region() if region == "$locations:primary" else region


def test_every_cluster_has_its_files():
    """configure.py makes them from templates/cluster; a missing one would fail an apply, not a test."""
    assert CLUSTERS
    for cluster in CLUSTERS:
        for path in (cluster.tfvars, cluster.subnet, cluster.project, cluster.standalone, cluster.values):
            assert path.read_text().startswith(f"# config-cluster: {cluster.key} "), path


@pytest.mark.parametrize("path", DATASET_FILES, ids=lambda p: str(p.relative_to(DATA)))
def test_dataset_file_matches_the_fast_schema_it_names(path):
    header = SCHEMA_HEADER.search(path.read_text())
    assert header, "every dataset file names its FAST schema (editors validate with it too)"
    schema = (path.parent / header.group(1)).resolve()
    assert schema.is_file(), f"schema {header.group(1)} does not exist"
    assert schema.is_relative_to(FABRIC), "schemas come from the pinned FAST release"
    errors = sorted(schema_validator(schema).iter_errors(load(path)), key=str)
    assert not errors, "\n".join(f"{'/'.join(map(str, e.path))}: {e.message}" for e in errors)


def test_every_stage_tfvars_points_at_an_existing_dataset():
    for tfvars in sorted((REPO_ROOT / "foundation" / "tfvars").glob("*.tfvars")):
        stage_dir = FABRIC / "fast" / "stages" / tfvars.stem
        assert stage_dir.is_dir(), f"{tfvars.name}: no FAST stage {tfvars.stem}"
        dataset = (stage_dir / hcl_string(tfvars.read_text(), "dataset")).resolve()
        assert dataset == DATA / tfvars.stem, f"{tfvars.name}: dataset resolves to {dataset}"
        assert (dataset / "defaults.yaml").is_file()


def test_primary_region_is_the_same_in_every_stage():
    for stage in ("0-org-setup", "2-networking", "2-project-factory"):
        assert load(DATA / stage / "defaults.yaml")["context"]["locations"]["primary"] == primary_region(), stage


@each_cluster
def test_network_plan_matches_layers_2_and_4(cluster):
    network = tfvars_network(cluster)
    vpc = load(VPC / ".config.yaml")
    subnet = load(cluster.subnet)

    assert hcl_string(cluster.tfvars.read_text(), "region") == resolved_region(subnet["region"])
    assert vpc["name"] == network["name"]
    assert subnet["name"] == network["subnetwork"]
    assert set(subnet["secondary_ip_ranges"]) == {network["ip_range_pods"], network["ip_range_services"]}

    values = load(cluster.values)["network"]
    assert values["nodeCidrs"] == [subnet["ip_cidr_range"]], "network policies allow node-originated traffic"
    shared = load(REPO_ROOT / "gitops" / "platform" / "values.yaml").get("network", {})
    assert not {"nodeCidrs", "controlPlaneCidr"} & set(shared), "each cluster's values file has its own"


def test_every_cluster_region_has_a_nat():
    """Nodes have no external addresses: without a NAT in its region, a cluster cannot pull its images."""
    nat_regions = {resolved_region(nat["region"]) for nat in load(VPC / ".config.yaml")["nat_config"].values()}
    assert {resolved_region(load(cluster.subnet)["region"]) for cluster in CLUSTERS} <= nat_regions


@each_cluster
def test_layers_2_and_3_use_the_projects_and_bucket_fast_creates(cluster):
    """FAST names projects <prefix>-<name> and buckets <prefix>-<project name>-<bucket key> (Fabric's
    project factory). A prefix that differs between files would only fail at init or plan."""
    prefix = fast_prefix()
    service = load(cluster.project)["name"]
    host = load(DATA / "2-networking" / "projects" / "net-prod-0.yaml")["name"]
    iac = load(DATA / "0-org-setup" / "projects" / "core" / "iac-0.yaml")
    assert "name" not in iac["buckets"]["iac-stage-state"], "the bucket name must be derived"

    assert hcl_string(cluster.tfvars.read_text(), "project_id") == f"{prefix}-{service}"
    assert tfvars_network(cluster)["project_id"] == f"{prefix}-{host}"
    backend = (INFRA / "envs" / "prod" / "backend.hcl").read_text()
    assert hcl_string(backend, "bucket") == f"{prefix}-{iac['name']}-iac-stage-state"


@each_cluster
def test_every_cluster_writes_into_the_platform_zone(cluster):
    """Layer 2 reads the zone in the network project and writes the cluster's records there: its domain has to
    be inside the zone's, and its CI accounts need the zone's IAM."""
    zone_file, = DNS_ZONES
    zone = load(zone_file)
    assert zone["project_id"] == "$project_ids:net-prod-0" and "public" in zone
    tfvars = cluster.tfvars.read_text()
    dns_zone = hcl_block(tfvars, "dns_zone")
    host = load(DATA / "2-networking" / "projects" / "net-prod-0.yaml")["name"]
    assert dns_zone == {"name": zone_file.stem, "project_id": f"{fast_prefix()}-{host}"}
    assert f"{hcl_string(tfvars, 'domain')}." == f"{cluster.key}.{zone['domain']}"

    iac = load(DATA / "0-org-setup" / "projects" / "core" / "iac-0.yaml")
    accounts = {
        role: f"serviceAccount:{name.rsplit('/', 1)[1]}@{fast_prefix()}-{iac['name']}.iam.gserviceaccount.com"
        for role, name in load(DATA / "0-org-setup" / "cicd.yaml")["gke-platform"]["service_accounts"].items()
    }
    assert zone["iam"] == {"roles/dns.admin": [accounts["apply"]], "roles/dns.reader": [accounts["plan"]]}


@pytest.mark.parametrize("path", FAST_PROJECT_FILES, ids=lambda p: str(p.relative_to(DATA)))
def test_fast_project_ids_are_valid(path):
    """Project ids are global and permanent: an invalid one fails FAST's first apply, mid-way."""
    project_id = f"{fast_prefix()}-{load(path).get('name', path.stem)}"
    assert PROJECT_ID.match(project_id), f"{project_id} is not a valid project id"


def cluster_ranges(cluster: Cluster) -> dict[str, str]:
    subnet = load(cluster.subnet)
    return {
        "nodes": subnet["ip_cidr_range"],
        "pods": subnet["secondary_ip_ranges"]["pods"]["ip_cidr_range"],
        "services": subnet["secondary_ip_ranges"]["services"]["ip_cidr_range"],
        "control_plane": control_plane_cidr(cluster),
    }


def test_ranges_do_not_overlap():
    """Not within a cluster, and not across clusters: they share one VPC."""
    networks = {f"{c.key}.{kind}": ipaddress.ip_network(cidr) for c in CLUSTERS for kind, cidr in cluster_ranges(c).items()}
    names = list(networks)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            assert not networks[a].overlaps(networks[b]), f"{a} overlaps {b}"


@each_cluster
def test_ranges_match_standalone_mode(cluster):
    ranges = cluster_ranges(cluster)
    standalone = cluster.standalone.read_text()
    assert {name: hcl_string(standalone, name) for name in ranges} == ranges


def control_plane_cidr(cluster: Cluster) -> str:
    return tfvars_network(cluster)["control_plane_range"]


def test_firewall_rules_match_standalone_mode_and_the_platform():
    rules = load(VPC / "firewall-rules" / "default-ingress.yaml")["ingress"]
    locals_tf = (INFRA / "envs" / "prod" / "1-project" / "locals.tf").read_text()

    webhooks = rules["prod-0-allow-gke-control-plane-webhooks"]
    assert sorted(webhooks["source_ranges"]) == sorted(control_plane_cidr(c) for c in CLUSTERS)
    assert [str(p) for p in webhooks["rules"][0]["ports"]] == hcl_string_list(locals_tf, "webhook_ports")
    for cluster in CLUSTERS:
        assert load(cluster.values)["network"]["controlPlaneCidr"] == control_plane_cidr(cluster), cluster.key

    lb = rules["prod-0-allow-google-lb-to-gateway"]
    assert lb["source_ranges"] == hcl_string_list(locals_tf, "google_lb_ranges")
    assert [str(p) for p in lb["rules"][0]["ports"]] == hcl_string_list(locals_tf, "gateway_ports")
    # Every gateway port the cluster opens to the load balancer is open in the VPC too. GKE creates no
    # firewall rule for the Gateway's backends, so a missing port is silently dropped and the load balancer
    # times out, while the health checks on 15021 still pass.
    cluster = load(REPO_ROOT / "gitops" / "components" / "istio" / "network-policies" / "values.yaml")
    assert sorted(lb["rules"][0]["ports"]) == sorted(cluster["ingressGatewayPorts"])
    assert sorted(lb["source_ranges"]) == sorted(cluster["googleFrontEndCidrs"])


@each_cluster
def test_cluster_project_apis_match_standalone_mode(cluster):
    services = load(cluster.project)["services"]
    standalone = hcl_string_list((INFRA / "envs" / "prod" / "1-project" / "locals.tf").read_text(), "services")
    assert services == standalone


@each_cluster
def test_project_factory_only_grants_roles_the_networking_folder_delegates(cluster):
    """The project factory's host-project grants must pass the networking folder's IAM condition."""
    networking = load(DATA / "0-org-setup" / "folders" / "networking" / ".config.yaml")
    expression = networking["iam_bindings"]["project_factory"]["condition"]["expression"]
    delegated = set(re.findall(r"'(roles/[^']+)'", expression))

    service = load(cluster.project)["shared_vpc_service_config"]
    agent_roles = load(FABRIC / "modules" / "project" / "sharedvpc-agent-iam.yaml")
    granted = {"roles/compute.networkUser"} if service.get("network_users") else set()
    for entry in agent_roles:
        if f"$service_agents:{entry['service']}" in service.get("service_iam_grants", []):
            granted |= {role for roles in entry["agents"].values() for role in roles}
    assert granted <= delegated, f"not delegated to the project factory: {sorted(granted - delegated)}"


@pytest.mark.parametrize("stage", ["2-networking", "2-project-factory"])
def test_stage_2_iam_principals_resolve(stage):
    """FAST passes an unknown $iam_principals: name through as is, and only the IAM API rejects it, mid-apply.

    The name of a stage-0 service account depends on the stage: v61's project factory leaves out the
    service_accounts/ prefix the others add, so the format is read from the stage's own code.
    """
    main_tf = (FABRIC / "fast" / "stages" / stage / "main.tf").read_text()
    key = re.search(r'for k, v in var\.service_accounts :\s+(\S+)\s+=> "serviceAccount:', main_tf)
    assert key, f"{stage} no longer builds principals from service_accounts as expected"
    name_format = "${k}" if key.group(1) == "k" else key.group(1).strip('"')

    accounts = load(DATA / "0-org-setup" / "projects" / "core" / "iac-0.yaml")["service_accounts"]
    known = {name_format.replace("${k}", f"iac-0/{account}") for account in accounts}
    known |= set(load(ORG_DEFAULTS)["context"]["iam_principals"])
    used = {
        name for path in (DATA / stage).rglob("*.yaml")
        for name in re.findall(r"\$iam_principals:([\w/.-]+)", path.read_text())
    }
    assert used <= known, f"not known to {stage}: {sorted(used - known)}"


@each_cluster
def test_ci_identity_targets_this_repository_and_state_folder(cluster):
    workflow = load(DATA / "0-org-setup" / "cicd.yaml")["gke-platform"]
    repo_url = hcl_string(cluster.tfvars.read_text(), "repo_url")
    repository = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)([^/]+/[^/]+?)(?:\.git)?", repo_url)
    assert repository, f"unexpected repo_url {repo_url}"
    assert workflow["repository"]["name"] == repository.group(1)
    assert workflow["repository"]["type"] == "github"

    iac = load(DATA / "0-org-setup" / "projects" / "core" / "iac-0.yaml")
    provider = iac["workload_identity_pools"]["default"]["providers"]["github-default"]
    owner = repository.group(1).split("/")[0]
    assert provider["attribute_condition"] == f'attribute.repository_owner=="{owner}"'

    service_accounts = {
        role: value.removeprefix("$iam_principals:service_accounts/iac-0/")
        for role, value in workflow["service_accounts"].items()
    }
    assert set(service_accounts.values()) <= set(iac["service_accounts"])

    # The layers' state lives in the stage-state bucket under a managed folder the CI identities own.
    folder = iac["buckets"]["iac-stage-state"]["managed_folders"]["gke-platform"]["iam"]
    assert f"$iam_principals:service_accounts/iac-0/{service_accounts['apply']}" in folder["roles/storage.admin"]
    # Each cluster's layers keep their state under gke-platform/<key>/ (the Makefile sets the prefix).
    makefile = (REPO_ROOT / "Makefile").read_text()
    assert "STATE_PREFIX = gke-platform/$(CLUSTER)\n" in makefile
    assert "-backend-config=prefix=$(STATE_PREFIX)/$*" in makefile
    for layer in ("1-project", "2-cluster", "3-bootstrap"):
        versions = (INFRA / "envs" / "prod" / layer / "versions.tf").read_text()
        assert 'backend "gcs" {}' in versions, layer


# --- bootstrap roles script ----------------------------------------------------------------------------


def run_grant_script(
    *args: str, config: Path = CONFIG, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, **(env or {}), "PLATFORM_CONFIG": str(config)}
    return subprocess.run(
        ["bash", str(GRANT_SCRIPT), *args], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=30
    )


def test_bootstrap_roles_go_to_the_admin_group_of_this_organization():
    defaults = load(ORG_DEFAULTS)
    result = run_grant_script("--account", "superadmin@example.com", "--dry-run")
    assert result.returncode == 0, result.stderr

    commands = result.stdout.splitlines()
    assert commands, "the dry run printed no grants"
    org_id = str(defaults["global"]["organization"]["id"])
    principal = defaults["context"]["iam_principals"]["gcp-organization-admins"]
    for command in commands:
        assert command.startswith(f"gcloud organizations add-iam-policy-binding {org_id} "), command
        assert f"--member={principal} " in command
        assert command.endswith(" --condition=None --account=superadmin@example.com")


def test_bootstrap_roles_follow_fast_minus_org_billing():
    """FAST's README is the source of the list; a Fabric upgrade that changes it must update the script.
    roles/billing.admin is left out because the billing account is managed outside the organization."""
    readme = (FABRIC / "fast" / "stages" / "0-org-setup" / "README.md").read_text()
    block = re.search(r'export FAST_ROLES="(.*?)"', readme, re.DOTALL)
    assert block, "FAST_ROLES not found in the 0-org-setup README"
    fast_roles = set(re.findall(r"roles/[\w.]+", block.group(1)))

    output = run_grant_script("--account", "superadmin@example.com", "--dry-run").stdout
    granted = re.findall(r"--role=(\S+)", output)
    assert len(granted) == len(set(granted)), "duplicate roles"
    assert set(granted) == fast_roles - {"roles/billing.admin"}
    billing = load(DATA / "0-org-setup" / "billing-accounts" / "default.yaml")
    assert billing["id"] == "$defaults:billing_account", "the dataset must manage an external billing account"


def test_bootstrap_roles_need_the_super_admin_account():
    result = run_grant_script("--dry-run")
    assert result.returncode != 0
    assert "--account is required" in result.stderr


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("\nid = ", "\nid = 0 # ", "organization.id: expected"),
        ("\nadmin_group = ", '\nadmin_group = "admins" # ', "organization.admin_group: expected a group's email"),
    ],
    ids=["org-id-unset", "group-not-an-email"],
)
def test_bootstrap_roles_refuse_an_unfinished_config(tmp_path, old, new, message):
    text = CONFIG.read_text()
    assert text.count(old) == 1, old
    broken = tmp_path / "config.toml"
    broken.write_text(text.replace(old, new))

    result = run_grant_script("--account", "superadmin@example.com", "--dry-run", config=broken)
    assert result.returncode != 0
    assert message in result.stderr


STUB_GCLOUD = """#!/usr/bin/env bash
echo "$*" >> "${GCLOUD_LOG}"
case "$1 $2" in
  "organizations describe") [[ -n "${STUB_DISPLAY_NAME:-}" ]] || exit 1; echo "${STUB_DISPLAY_NAME}" ;;
  "organizations get-iam-policy") printf '%s\\n' ${STUB_GRANTED} ;;
esac
"""


@pytest.mark.parametrize(
    ("display_name", "drop_role", "error"),
    [
        (None, None, "cannot see organization"),  # e.g. a Gmail account
        ("other.example", None, "but config.toml says"),
        ("DOMAIN", "roles/owner", "not granted after the run: roles/owner"),
        ("DOMAIN", None, None),
    ],
    ids=["account-outside-org", "wrong-org", "grant-missing", "ok"],
)
def test_bootstrap_roles_script_checks_before_and_after_granting(tmp_path, display_name, drop_role, error):
    roles = re.findall(r"--role=(\S+)", run_grant_script("--account", "a@example.com", "--dry-run").stdout)
    stub = tmp_path / "bin" / "gcloud"
    stub.parent.mkdir()
    stub.write_text(STUB_GCLOUD)
    stub.chmod(0o755)
    log = tmp_path / "gcloud.log"
    domain = load(ORG_DEFAULTS)["global"]["organization"]["domain"]
    env = {
        "PATH": f"{stub.parent}:{os.environ['PATH']}",
        "GCLOUD_LOG": str(log),
        "STUB_GRANTED": " ".join(r for r in roles if r != drop_role),
    }
    if display_name:
        env["STUB_DISPLAY_NAME"] = domain if display_name == "DOMAIN" else display_name

    result = run_grant_script("--account", "a@example.com", env=env)
    calls = log.read_text().splitlines()
    grants = [c for c in calls if c.startswith("organizations add-iam-policy-binding")]
    if error:
        assert result.returncode != 0
        assert error in result.stderr
    else:
        assert result.returncode == 0, result.stderr
    if display_name != "DOMAIN":
        assert grants == [], "nothing may be granted before the organization is confirmed"
    else:
        assert [re.search(r"--role=(\S+)", g).group(1) for g in grants] == roles
        assert all("--account=a@example.com" in c for c in calls)



def test_workload_identity_grants_wait_for_the_cluster():
    """The project's identity pool only exists once its first cluster does, and IAM refuses a grant to a pool
    that does not exist. Taking the pool's name from the cluster orders the two."""
    main_tf = (INFRA / "envs" / "prod" / "2-cluster" / "main.tf").read_text()
    block = re.search(r'^module "workload_identity" \{(.*?)^\}', main_tf, re.MULTILINE | re.DOTALL)
    assert block
    assert re.search(r"^\s*workload_pool\s*=\s*module\.cluster\.identity_namespace$", block.group(1), re.MULTILINE)
    module = (INFRA / "modules" / "workload-identity" / "main.tf").read_text()
    assert "var.workload_pool" in module and "svc.id.goog" not in module.split("\n\n", 1)[1]


# The forwarding rule type each GKE gateway class creates, as compute.restrictLoadBalancerCreationForTypes
# names it.
LOAD_BALANCER_TYPES = {"gke-l7-global-external-managed": "GLOBAL_EXTERNAL_MANAGED_HTTP_HTTPS"}


def allowed_load_balancer_types(policy: dict) -> set[str]:
    return {value for rule in policy["rules"] for value in rule.get("allow", {}).get("values", [])}


@each_cluster
def test_the_cluster_project_allows_the_edge_load_balancer(cluster):
    """The organization allows internal load balancers only. Without a project exception, GKE cannot create the
    edge's load balancer, and the Gateway stays unprogrammed (Constraint ... violated)."""
    constraint = "compute.restrictLoadBalancerCreationForTypes"
    gateway = (REPO_ROOT / "gitops/components/ingress/edge/templates/gke-gateway.yaml").read_text()
    edge_type = LOAD_BALANCER_TYPES[re.search(r"gatewayClassName: (\S+)", gateway).group(1)]
    organization = load(DATA / "0-org-setup" / "organization" / "org-policies" / "compute.yaml")[constraint]
    assert edge_type not in allowed_load_balancer_types(organization)
    project = load(cluster.project)
    allowed = allowed_load_balancer_types(project.get("org_policies", {}).get(constraint, {"rules": []}))
    assert edge_type in allowed
    # A project policy replaces the organization's, so it must keep what the organization allows.
    assert allowed_load_balancer_types(organization) <= allowed


@pytest.mark.parametrize("path", sorted((REPO_ROOT / "foundation" / "data").rglob("*.yaml")),
                         ids=lambda path: str(path.relative_to(REPO_ROOT / "foundation" / "data")))
def test_files_adapted_from_fabric_say_so(path):
    """The Apache License asks for it: keep Google's copyright, and say that the file was changed."""
    stage, *rest = path.relative_to(REPO_ROOT / "foundation" / "data").parts
    originals = [dataset.joinpath(*rest) for dataset in (FABRIC / "fast" / "stages" / stage / "datasets").iterdir()]
    if not any(original.is_file() for original in originals):
        return
    text = path.read_text()
    assert re.match(r"# Copyright \d{4} Google LLC\n", text) and "Licensed under the Apache License" in text
    [original] = re.findall(r"^# Changed from the original in Google's Cloud Foundation Fabric v[\d.]+:\n# (.+)$", text, re.M)
    assert (FABRIC / original).is_file()
