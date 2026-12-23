#!/usr/bin/env python3
"""Propagates config.toml, the one file administrators author, to every file that uses its values.

A managed value is the line below a "# config: <setting>" comment. To use a setting in another file of
MANAGED_ROOTS, add such a comment above the line; nothing changes here. In Terraform files, put no comment after
the value: terraform fmt lines those up, so another value's length would fail the format check.

Several clusters can share the organization. A cluster's settings are those of its [clusters.<key>] table over
the top-level sections, which give every cluster its defaults. Each cluster also has files of its own
(CLUSTER_FILES), made from templates/cluster/ when the cluster first appears: their first line names the cluster
and the template, their markers take that cluster's values, and they go when the cluster leaves config.toml.
Their other lines are that cluster's own fine-tuning, which stays.

Usage: foundation/scripts/configure.py              check config.toml and write its values
       foundation/scripts/configure.py --check      only report the files that are out of date (exit status 1)
       foundation/scripts/configure.py --list       print setting=value lines, for the other scripts
       foundation/scripts/configure.py --clusters   print each cluster's key, one per line
       foundation/scripts/configure.py --paths      print config.toml's path, then each folder it writes into

Needs Python 3.11 or later and no packages. PLATFORM_CONFIG overrides the path of config.toml (tests use it).
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:
    sys.exit(f"error: Python 3.11 or later is needed, this is {sys.version.split()[0]}")

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path(os.environ.get("PLATFORM_CONFIG", ROOT / "config.toml"))
MANAGED_ROOTS = ("foundation/data", "foundation/tfvars", "infra/envs", "gitops/platform")
MANAGED_SUFFIXES = (".yaml", ".tfvars", ".hcl", ".example")
YAML_SUFFIX = ".yaml"

# Each cluster's own files: template in TEMPLATES => where the cluster's copy lives. {key} is the cluster's key,
# {project} the name of its project.
TEMPLATES = Path("templates/cluster")
CLUSTER_FILES = {
    "project.yaml": "foundation/data/2-project-factory/projects/{project}.yaml",
    "subnet.yaml": "foundation/data/2-networking/vpcs/prod/subnets/{key}-gke.yaml",
    "cluster.tfvars": "infra/envs/prod/clusters/{key}.tfvars",
    "standalone.tfvars.example": "infra/envs/prod/1-project/{key}.tfvars.example",
    "values.yaml": "gitops/platform/values-{key}.yaml",
}
# A cluster's key names its subdomain, state, subnet and files: a DNS label short enough for all of them.
CLUSTER_KEY = r"[a-z][a-z0-9]{0,9}"
HEADER = re.compile(rf"# config-cluster: ({CLUSTER_KEY}) (\S+)")
# The platform's public DNS zone, in the network project (foundation/data/2-networking/dns/zones/).
DNS_ZONE = "platform-edge"
# Where setup-github.sh keeps the Argo CD deploy key of a cluster, in the cluster's project.
REPOSITORY_SECRET = "argocd-repo-credentials"

# What has to run, in this order, for a change under each path to take effect.
APPLY_STEPS = {
    "foundation/data/0-org-setup": "foundation/scripts/fast.sh apply 0-org-setup",
    "foundation/tfvars": "foundation/scripts/fast.sh apply 0-org-setup",
    "foundation/data/2-networking": "foundation/scripts/fast.sh apply 2-networking",
    "foundation/data/2-project-factory": "foundation/scripts/fast.sh apply 2-project-factory",
    "infra/envs": "the terraform-deploy workflow",
    "gitops/platform": "(Argo CD applies gitops/platform by itself, minutes after the push)",
}


# --- what each setting accepts ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Rule:
    accepts: Callable[[Any], bool]
    expected: str


def matches(pattern: str, expected: str) -> Rule:
    return Rule(lambda v: isinstance(v, str) and re.fullmatch(pattern, v) is not None, expected)


def one_of(*values: str) -> Rule:
    return Rule(lambda v: v in values, " or ".join(f'"{v}"' for v in values))


def integer(low: int, high: int) -> Rule:
    return Rule(lambda v: type(v) is int and low <= v <= high, f"a whole number from {low} to {high}")


def list_of(rule: Rule) -> Rule:
    return Rule(lambda v: isinstance(v, list) and all(map(rule.accepts, v)), f"a list, each item {rule.expected}")


def is_private_range(value: Any) -> bool:
    try:
        return isinstance(value, str) and ipaddress.IPv4Network(value).is_private
    except ValueError:
        return False


BOOLEAN = Rule(lambda v: isinstance(v, bool), "true or false")
DOMAIN = r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}"
DOMAIN_NAME = matches(DOMAIN, "a domain name")
PROJECT_NAME = matches(r"[a-z0-9][a-z0-9-]*[a-z0-9]", "lowercase letters, digits and hyphens")
PRIVATE_RANGE = Rule(is_private_range, "a private IPv4 range such as 10.10.0.0/24")
REGION = matches(r"[a-z]+-[a-z]+\d+", "a region such as us-central1")
# The organization's projects; each cluster adds its own.
ORG_PROJECTS = ("iac", "audit_logs", "billing_export", "network")
# The platform UIs behind IAP, each at <name>.<cluster domain>, each with its own members.
UIS = ("argocd", "grafana", "kiali")
PRINCIPALS = list_of(matches(rf"(user|group):[\w.+-]+@{DOMAIN}|domain:{DOMAIN}",
                             "user:<email>, group:<email> or domain:<domain>"))
MAX_PROJECT_ID_LENGTH = 30

# Settings of the whole organization, set once at the top level.
ORG_RULES: dict[str, Rule] = {
    "organization.domain": DOMAIN_NAME,
    "organization.id": Rule(lambda v: type(v) is int and v > 0, "the organization's number, without quotes"),
    "organization.customer_id": matches(r"C[0-9a-z]+", "a customer id such as C01abc2de"),
    "organization.billing_account": matches(r"[0-9A-F]{6}(-[0-9A-F]{6}){2}", "an id such as 0A1B2C-3D4E5F-678901"),
    "organization.admin_group": matches(rf"[\w.+-]+@{DOMAIN}", "a group's email address"),
    "projects.prefix": matches(r"[a-z][a-z0-9-]{0,7}", "at most 8 lowercase letters, digits and hyphens, starting with a letter"),
    **{f"projects.{name}": PROJECT_NAME for name in ORG_PROJECTS},
    "github.repository": matches(r"[A-Za-z0-9-]+/[\w.-]+", "<owner>/<name>"),
    "github.private": BOOLEAN,
    "github.apply_on_merge": BOOLEAN,
    "location.region": REGION,
    "edge.domain": DOMAIN_NAME,
}

# Settings of each cluster. Those in OWN_SETTINGS each cluster sets in its own table; the others take the
# top-level value unless the cluster's table has its own.
CLUSTER_RULES: dict[str, Rule] = {
    "project": PROJECT_NAME,
    "location.region": REGION,
    "location.zones": one_of("multi", "single"),
    "location.zone": matches(r"[a-z]+-[a-z]+\d+-[a-z]", "a zone such as us-central1-a"),
    "network.nodes": PRIVATE_RANGE,
    "network.pods": PRIVATE_RANGE,
    "network.services": PRIVATE_RANGE,
    "network.control_plane": Rule(lambda v: is_private_range(v) and v.endswith("/28"), "a private /28 range"),
    "edge.cloud_armor": one_of("preview", "enforce"),
    "cluster.name": matches(r"[a-z][a-z0-9-]{0,38}[a-z0-9]", "2 to 40 lowercase letters, digits and hyphens"),
    "cluster.machine_type": matches(r"[a-z0-9]+(-[a-z0-9]+)+", "a machine type such as e2-standard-4"),
    "cluster.min_nodes_per_zone": integer(0, 100),
    "cluster.max_nodes_per_zone": integer(1, 100),
    "cluster.node_disk_gb": integer(30, 65536),
    "cluster.spot_nodes": BOOLEAN,
    "cluster.deletion_protection": BOOLEAN,
    "security.binary_authorization": one_of("DRYRUN", "ENFORCE"),
    "security.kyverno": one_of("audit", "enforce"),
    "security.secret_manager_addon": BOOLEAN,
    "backup.enabled": BOOLEAN,
    "backup.namespaces": list_of(matches(r"[a-z0-9-]+", "a namespace")),
    "backup.retain_days": integer(1, 365),
    "monitoring.metrics_retention": matches(r"[1-9]\d*[dwy]", "a period such as 30d"),
    "monitoring.metrics_storage": matches(r"[1-9]\d*Gi", "a size such as 50Gi"),
    "monitoring.tracing": one_of("off", "sampled", "full"),
    "monitoring.trace_sample_percent": integer(0, 100),
    "monitoring.alert_receiver": one_of("none", "slack", "pagerduty", "webhook"),
    "monitoring.slack_channel": matches(r"#[\w-]+", 'a channel such as "#platform-alerts"'),
    "monitoring.uptime_channels": list_of(
        matches(r"projects/[a-z0-9-]+/notificationChannels/\d+", "projects/<project>/notificationChannels/<number>")),
    "monitoring.kiali": BOOLEAN,
    "monitoring.slo": BOOLEAN,
    "access.ui": one_of("none", "iap"),
    **{f"access.{ui}_members": PRINCIPALS for ui in UIS},
    "apps.namespaces": list_of(matches(r"apps-[a-z0-9-]*[a-z0-9]", "a name starting with apps-")),
}
# No two clusters may share these, so each cluster's table sets them.
OWN_SETTINGS = ("project", "cluster.name", "network.nodes", "network.pods", "network.services", "network.control_plane")
TOP_LEVEL_RULES = ORG_RULES | {name: rule for name, rule in CLUSTER_RULES.items() if name not in OWN_SETTINGS}


@dataclass(frozen=True)
class Config:
    top: dict[str, Any]  # the top-level settings: the organization's, and every cluster's defaults
    clusters: dict[str, dict[str, Any]]  # each cluster's settings by key, defaults applied


def flatten(table: dict[str, Any]) -> dict[str, Any]:
    """{"a": {"b": 1}, "c": 2} => {"a.b": 1, "c": 2}: TOML sections and dotted keys, one level deep."""
    return {
        f"{section}.{name}" if isinstance(values, dict) else section: value
        for section, values in table.items()
        for name, value in (values.items() if isinstance(values, dict) else [("", values)])
    }


def rule_problems(values: dict[str, Any], rules: dict[str, Rule], where: str) -> Iterator[str]:
    for name, value in values.items():
        if name in rules and not rules[name].accepts(value):
            yield f"{where}{name}: expected {rules[name].expected}, got {json.dumps(value, default=str)}"


def top_level_problems(top: dict[str, Any]) -> Iterator[str]:
    for name in top:
        if name in OWN_SETTINGS or name == "projects.cluster":
            yield f"{name}: each cluster has its own, so set it in each [clusters.<key>] table"
        elif name not in TOP_LEVEL_RULES:
            yield f"{name}: unknown setting"
    for name, rule in TOP_LEVEL_RULES.items():
        if name not in top:
            yield f"{name}: missing, expected {rule.expected}"
    yield from rule_problems(top, TOP_LEVEL_RULES, "")


def cluster_problems(key: str, table: Any) -> Iterator[str]:
    where = f"clusters.{key}"
    if not re.fullmatch(CLUSTER_KEY, key):
        yield f"{where}: a cluster's key is 1 to 10 lowercase letters and digits, starting with a letter"
    if not isinstance(table, dict):
        yield f"{where}: expected a table of settings"
        return
    own = flatten(table)
    for name in own:
        if name in ORG_RULES and name not in CLUSTER_RULES:
            yield f"{where}.{name}: applies to the whole organization, so set it at the top level only"
        elif name not in CLUSTER_RULES:
            yield f"{where}.{name}: unknown setting"
    for name in OWN_SETTINGS:
        if name not in own:
            yield f"{where}.{name}: missing, expected {CLUSTER_RULES[name].expected}"
    yield from rule_problems(own, CLUSTER_RULES, f"{where}.")


def combined_problems(config: Config) -> Iterator[str]:
    """Rules that involve more than one setting, or more than one cluster."""
    top, clusters = config.top, config.clusters
    prefix = top["projects.prefix"]
    names = [top[f"projects.{name}"] for name in ORG_PROJECTS] + [c["project"] for c in clusters.values()]
    for name, count in Counter(names).items():
        if count > 1:
            yield f"projects: every project needs its own name, and {name} is used {count} times"
        if len(f"{prefix}-{name}") > MAX_PROJECT_ID_LENGTH:
            yield f"projects: {prefix}-{name} is longer than {MAX_PROJECT_ID_LENGTH} characters"
    for name, count in Counter(c["cluster.name"] for c in clusters.values()).items():
        if count > 1:
            yield f"clusters: every cluster needs its own cluster.name, and {name} is used {count} times"

    ranges = [(f"clusters.{key}: network.{kind}" if len(clusters) > 1 else f"network.{kind}",
               ipaddress.ip_network(c[f"network.{kind}"]))
              for key, c in clusters.items() for kind in ("nodes", "pods", "services", "control_plane")]
    for i, (a, range_a) in enumerate(ranges):
        for b, range_b in ranges[i + 1:]:
            if range_a.overlaps(range_b):
                yield f"{a} overlaps {b}"

    for key, c in clusters.items():
        where = f"clusters.{key}: "
        if c["location.zones"] == "single" and not c["location.zone"].startswith(c["location.region"] + "-"):
            yield f"{where}location.zone: {c['location.zone']} is not in {c['location.region']}"
        if c["cluster.min_nodes_per_zone"] > c["cluster.max_nodes_per_zone"]:
            yield f"{where}cluster.min_nodes_per_zone is larger than cluster.max_nodes_per_zone"
        if c["backup.enabled"] and not c["backup.namespaces"]:
            yield f"{where}backup.namespaces: list at least one namespace, or set backup.enabled to false"
        for ui in UIS:
            for member in c[f"access.{ui}_members"]:
                if member.split(":", 1)[1].rsplit("@", 1)[-1] != top["organization.domain"]:
                    yield (f"{where}access.{ui}_members: {member} is not in {top['organization.domain']}, "
                           "and the organization only allows its own accounts")
        if c["access.ui"] == "iap" and not any(c[f"access.{ui}_members"] for ui in UIS):
            yield (f'{where}access: with access.ui = "iap", list who may open each UI in '
                   + ", ".join(f"access.{ui}_members" for ui in UIS))


def load_config() -> Config:
    """The settings of config.toml. Exits with every problem found, not just the first."""
    try:
        document = tomllib.loads(CONFIG.read_text())
    except FileNotFoundError:
        sys.exit(f"error: {CONFIG} not found")
    except tomllib.TOMLDecodeError as error:
        sys.exit(f"error: {CONFIG} is not valid TOML: {error}")
    return config_from(document)


def config_from(document: dict[str, Any]) -> Config:
    """The settings of a parsed config.toml. Exits with every problem found, not just the first."""
    tables = document.get("clusters", {})
    problems = list(top_level_problems(flatten({k: v for k, v in document.items() if k != "clusters"})))
    if not isinstance(tables, dict) or not tables:
        problems.append("clusters: add a [clusters.<key>] table for each cluster, at least one")
    else:
        for key, table in tables.items():
            problems += cluster_problems(key, table)
    if problems:
        exit_with(problems)
    config = merged(document)
    if problems := list(combined_problems(config)):
        exit_with(problems)
    return config


def merged(document: dict[str, Any]) -> Config:
    """The settings of a parsed config.toml, each cluster's table over the top-level defaults. Unchecked."""
    top = flatten({k: v for k, v in document.items() if k != "clusters"})
    defaults = {name: top[name] for name in CLUSTER_RULES if name in top}
    return Config(top, {key: defaults | flatten(table) for key, table in document["clusters"].items()})


def exit_with(problems: list[str]) -> None:
    sys.exit("\n".join([f"error: {CONFIG} needs changes:", *(f"  {p}" for p in problems)]))


# --- the values the files use ----------------------------------------------------------------------------

def organization_settings(config: Config) -> dict[str, Any]:
    """The settings of the whole organization, and the values that follow from them, by dotted name."""
    top, clusters = config.top, config.clusters
    project_ids = {f"projects.{name}_id": f"{top['projects.prefix']}-{top[f'projects.{name}']}" for name in ORG_PROJECTS}
    iac = project_ids["projects.iac_id"]
    repository = top["github.repository"]
    other_regions = sorted({c["location.region"] for c in clusters.values()} - {top["location.region"]})
    return {
        **{name: top[name] for name in ORG_RULES},
        **project_ids,
        "organization.admin_group_principal": f"group:{top['organization.admin_group']}",
        "projects.state_bucket": f"{iac}-iac-stage-state",
        "projects.outputs_bucket": f"{iac}-iac-outputs",
        # FAST's CI service accounts for layers 2 and 3 (foundation/data/0-org-setup/projects/core/iac-0.yaml).
        "projects.cicd_apply_member": f"serviceAccount:iac-gke-cicd-rw@{iac}.iam.gserviceaccount.com",
        "projects.cicd_plan_member": f"serviceAccount:iac-gke-cicd-ro@{iac}.iam.gserviceaccount.com",
        "github.owner_condition": f'attribute.repository_owner=="{repository.split("/")[0]}"',
        # Argo CD reads a private repository with an SSH deploy key.
        "github.clone_url": f"git@github.com:{repository}.git" if top["github.private"] else f"https://github.com/{repository}.git",
        "edge.dns_zone": DNS_ZONE,
        "edge.dns_name": f"{top['edge.domain']}.",
        "clusters": list(clusters),
        "network.control_plane_ranges": [c["network.control_plane"] for c in clusters.values()],
        # One NAT per region with a cluster; the primary one keeps FAST's name for it.
        "network.nat_config": {"nat-primary": {"region": "$locations:primary"},
                               **{f"nat-{region}": {"region": region} for region in other_regions}},
    }


def cluster_settings(organization: dict[str, Any], key: str, c: dict[str, Any]) -> dict[str, Any]:
    """One cluster's settings, and the values that follow from them, by dotted name."""
    multi_zone = c["location.zones"] == "multi"
    project_id = f"{organization['projects.prefix']}-{c['project']}"
    return {
        **{name: value for name, value in c.items() if name != "project"},
        "cluster.key": key,
        "projects.cluster": c["project"],
        "projects.cluster_id": project_id,
        "location.cluster_type": "regional" if multi_zone else "zonal",
        "location.cluster_zone": None if multi_zone else c["location.zone"],
        "network.node_ranges": [c["network.nodes"]],
        "network.subnet": f"{key}-gke",
        # A subnet's description is set once, when it is created.
        "network.subnet_description": f"GKE nodes (up to ~250), pods and services for {key}",
        "edge.domain": f"{key}.{organization['edge.domain']}",
        "github.repository_credentials_secret": (
            f"projects/{project_id}/secrets/{REPOSITORY_SECRET}" if organization["github.private"] else None),
    }


# --- writing the values ----------------------------------------------------------------------------------

MARKER = re.compile(r"\s*# config: (\S+)\s*")
# `key: value`, `key = value` or `- value`, with an optional comment after it.
MANAGED_LINE = re.compile(
    r"""(?P<head>\s*(?:-\ |[\w.-]+\s*[:=]\s+))(?P<value>"(?:[^"\\]|\\.)*"|\[[^\]]*\]|\{[^#]*\}|\S+)(?P<tail>\s*|\s+\#.*)""",
    re.VERBOSE)
# Strings YAML reads back as the same string without quotes.
PLAIN_YAML = re.compile(r'(?![\d.eE+_:-]+$)(?!(?:true|false|yes|no|on|off|null|y|n)$)[A-Za-z0-9~][\w~./@=":-]*', re.IGNORECASE)


def literal(value: Any, path: Path) -> str:
    if isinstance(value, str) and path.suffix == YAML_SUFFIX and PLAIN_YAML.fullmatch(value):
        return value
    return json.dumps(value)  # JSON values are valid YAML and HCL


def configured(text: str, where: str, settings: dict[str, Any], path: Path, cluster_only: frozenset[str] = frozenset()) -> str:
    """text with every managed value set from settings. cluster_only: the settings only a cluster's files have."""
    lines = text.split("\n")
    for number, line in enumerate(lines[:-1]):
        marker = MARKER.fullmatch(line)
        if not marker:
            continue
        name = marker[1]
        if name not in settings:
            hint = ": each cluster has its own, so only the files in templates/cluster/ can use it" if name in cluster_only else ""
            sys.exit(f"error: {where}:{number + 1}: unknown setting {name}{hint}")
        managed = MANAGED_LINE.fullmatch(lines[number + 1])
        if not managed:
            sys.exit(f"error: {where}:{number + 1}: the next line is not a single value")
        lines[number + 1] = managed["head"] + literal(settings[name], path) + managed["tail"]
    return "\n".join(lines)


def managed_files() -> Iterator[Path]:
    for root in MANAGED_ROOTS:
        for folder, subfolders, names in os.walk(ROOT / root):
            subfolders[:] = sorted(d for d in subfolders if not d.startswith("."))  # .terraform is large
            yield from (Path(folder, name) for name in sorted(names) if name.endswith(MANAGED_SUFFIXES))


def made_from(name: str, key: str, template: str) -> bool:
    """Whether name is where configure.py puts cluster key's copies of template, whatever the project's name."""
    pattern = CLUSTER_FILES.get(template)
    if pattern is None:
        return False
    regex = re.escape(pattern).replace(r"\{key\}", re.escape(key)).replace(r"\{project\}", r"[a-z0-9-]+")
    return re.fullmatch(regex, name) is not None


def changes(config: Config) -> dict[str, str | None]:
    """Every managed file whose text has to change, by path: its new text, or None when it has to go."""
    organization = organization_settings(config)
    clusters = {key: organization | cluster_settings(organization, key, c) for key, c in config.clusters.items()}
    cluster_only = frozenset(name for settings in clusters.values() for name in settings) - organization.keys()
    expected = {pattern.format(key=key, project=c["project"]): (key, template)
                for key, c in config.clusters.items() for template, pattern in CLUSTER_FILES.items()}
    result: dict[str, str | None] = {}
    for path in managed_files():
        name = str(path.relative_to(ROOT))
        text = path.read_text()
        header = HEADER.match(text)
        if header and expected.get(name) != (header[1], header[2]) and made_from(name, header[1], header[2]):
            result[name] = None  # its cluster left config.toml, or the cluster's project has another name
            continue
        if header and header[1] not in clusters:  # a copy someone made, such as a standalone <key>.tfvars
            sys.exit(f"error: {name} is cluster {header[1]}'s, and config.toml has no such cluster: delete or move it")
        if not header and name in expected:
            key, template = expected[name]
            sys.exit(f"error: {name} is where cluster {key}'s copy of {TEMPLATES / template} goes, but it is not "
                     f"one (its first line is not '# config-cluster: {key} {template}'): move it away")
        settings = clusters[header[1]] if header else organization
        new = configured(text, name, settings, path, cluster_only)
        if new != text:
            result[name] = new
        expected.pop(name, None)
    for name, (key, template) in expected.items():  # new clusters
        text = configured((ROOT / TEMPLATES / template).read_text(), str(TEMPLATES / template), clusters[key], Path(name))
        result[name] = f"# config-cluster: {key} {template}\n{text}"
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="only report files that are out of date")
    mode.add_argument("--list", action="store_true", help="print setting=value lines")
    mode.add_argument("--clusters", action="store_true", help="print each cluster's key")
    mode.add_argument("--paths", action="store_true", help="print config.toml's path, then the folders written")
    args = parser.parse_args()

    if args.paths:
        print(CONFIG.relative_to(ROOT) if CONFIG.is_relative_to(ROOT) else CONFIG)
        print("\n".join(MANAGED_ROOTS))
        return

    config = load_config()
    if args.clusters:
        print("\n".join(config.clusters))
        return
    # Every file is computed before any is written, so an error leaves all of them as they were.
    outdated = changes(config)

    if args.check or args.list:
        if outdated:
            sys.exit("\n".join(["error: config.toml has changes these files do not have yet:", *(f"  {p}" for p in outdated),
                                "Run foundation/scripts/configure.py"]))
        if args.list:
            print_settings(config)
        return

    if not outdated:
        print("config.toml is valid, and every file is up to date.")
        return
    for name, text in outdated.items():
        path = ROOT / name
        if text is None:
            path.unlink()
            print(f"deleted {name}")
        else:
            print(f"{'updated' if path.exists() else 'created'} {name}")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    print("\nfoundation/scripts/bootstrap.sh commits, pushes and applies them. By hand: commit and push them,")
    print("then, for them to take effect, run in this order:")
    steps = [step for prefix, step in APPLY_STEPS.items() if any(name.startswith(prefix) for name in outdated)]
    for step in dict.fromkeys(steps):
        print(f"  {step}")


def all_settings(config: Config) -> dict[str, Any]:
    """The organization's settings by name, then each cluster's by clusters.<key>.<name>."""
    organization = organization_settings(config)
    return organization | {f"clusters.{key}.{name}": value
                           for key, c in config.clusters.items()
                           for name, value in cluster_settings(organization, key, c).items()}


def print_settings(config: Config) -> None:
    """Every setting as <name>=<value>: strings as they are, other values as JSON."""
    for name, value in all_settings(config).items():
        print(f"{name}={value if isinstance(value, str) else json.dumps(value)}")


if __name__ == "__main__":
    main()
