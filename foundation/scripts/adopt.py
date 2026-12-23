#!/usr/bin/env python3
"""Writes Terraform import blocks for what a plan would create but the organization already has.

FAST's stage 0 creates resources at the organization level: tag keys and values, custom roles, custom
constraints, essential contacts, org policies and log sinks. A new organization comes with some org policies
preset by Google, and foundation/scripts/teardown.sh --all leaves the others in the organization (a deleted
custom role keeps its id for weeks). Creating any of them again fails with 409 Conflict, so before stage 0's
first apply, foundation/scripts/fast.sh plans it, and this script finds which of the planned creations exist
already. It writes an import block for each into a file of the stage, so that the apply adopts them.

With --project, the IaC project once it exists, it first sets the org policies the plan creates on it, and
adopts them too. They are exceptions to the organization's, which teardown.sh --all keeps: FAST creates the
project's GitHub identity provider in one pass and the exception that allows it in the next, so with the
organization's policy already enforced, its apply fails on the provider every time.

Usage: adopt.py --plan <terraform show -json output> --organization <id> --billing-project <project>
                --out <file.tf> [--project <id> [--wait-seconds <n>]]

It lists what the organization has with gcloud, billing quota to --billing-project, and waits while that
project, when new, is not usable everywhere yet. Without anything to adopt, it writes no file (and deletes an
earlier one). It prints what it adopts.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path


# What Google answers while a service has yet to learn of a new billing project's owner, or of an API just
# enabled in it. fast.sh creates that project moments before this script runs, and each service learns on its own.
PROPAGATION_REASONS = ("USER_PROJECT_DENIED", "SERVICE_DISABLED")
PROPAGATION_SECONDS = 600
RETRY_SECONDS = 15
# Google enforces a new org policy within a minute or two, usually.
POLICY_WAIT_SECONDS = 120


class AdoptError(Exception):
    pass


def basename(name: str) -> str:
    """The last segment of a resource name: compute.skipDefaultNetworkCreation of
    organizations/1/policies/compute.skipDefaultNetworkCreation."""
    return name.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class Change:
    """A resource change of a plan, as `terraform show -json` gives it."""

    address: str
    module_address: str
    type: str
    index: object
    actions: tuple[str, ...]
    after: dict

    @classmethod
    def from_json(cls, entry: dict) -> Change:
        change = entry.get("change") or {}
        return cls(
            address=entry["address"],
            module_address=entry.get("module_address", ""),
            type=entry["type"],
            index=entry.get("index"),
            actions=tuple(change.get("actions") or ()),
            after=change.get("after") or {},
        )


class Organization:
    """What the organization has, listed once per kind with gcloud."""

    def __init__(self, org_id: str, billing_project: str, gcloud: Callable[[list[str]], list[dict]],
                 project: str | None = None):
        self.org_id = org_id
        self.project_parent = f"projects/{project}" if project else None
        self.parent = f"organizations/{org_id}"
        self.billing_project = billing_project
        self._gcloud = gcloud
        self._cache: dict[str, dict[str, str]] = {}

    def _list(self, *args: str) -> list[dict]:
        return self._gcloud([*args, f"--billing-project={self.billing_project}", "--format=json"])

    def _cached(self, kind: str, load: Callable[[], dict[str, str]]) -> dict[str, str]:
        if kind not in self._cache:
            self._cache[kind] = load()
        return self._cache[kind]

    def tag_keys(self) -> dict[str, str]:
        """Short name -> tagKeys/<id>."""
        return self._cached("tag_keys", lambda: {
            item["shortName"]: item["name"]
            for item in self._list("resource-manager", "tags", "keys", "list", f"--parent={self.parent}")
        })

    def tag_values(self) -> dict[str, str]:
        """<org id>/<key>/<value> -> tagValues/<id>."""
        def load() -> dict[str, str]:
            values = {}
            for key in self.tag_keys().values():
                for item in self._list("resource-manager", "tags", "values", "list", f"--parent={key}"):
                    values[item["namespacedName"]] = item["name"]
            return values
        return self._cached("tag_values", load)

    def custom_constraints(self) -> dict[str, str]:
        """Constraint name (custom.x) -> organizations/<id>/customConstraints/custom.x."""
        return self._cached("custom_constraints", lambda: {
            basename(item["name"]): f"{self.parent}/customConstraints/{basename(item['name'])}"
            for item in self._list("org-policies", "list-custom-constraints", f"--organization={self.org_id}")
        })

    def custom_roles(self) -> dict[str, str]:
        """Role id -> organizations/<id>/roles/<role id>."""
        return self._cached("custom_roles", lambda: {
            basename(item["name"]): f"{self.parent}/roles/{basename(item['name'])}"
            for item in self._list("iam", "roles", "list", f"--organization={self.org_id}")
        })

    def contacts(self) -> dict[str, str]:
        """Email, lower case -> organizations/<id>/contacts/<contact id>."""
        return self._cached("contacts", lambda: {
            item["email"].lower(): f"{self.parent}/contacts/{basename(item['name'])}"
            for item in self._list("essential-contacts", "list", f"--organization={self.org_id}")
        })

    def policies(self) -> dict[str, str]:
        """Constraint -> organizations/<id>/policies/<constraint>, for each constraint with a policy set."""
        return self._cached("policies", lambda: self._policies(self.parent, f"--organization={self.org_id}"))

    def project_policies(self) -> dict[str, str]:
        """The same for the project: constraint -> projects/<id>/policies/<constraint>."""
        if self.project_parent is None:
            return {}
        parent = self.project_parent
        return self._cached("project_policies", lambda: self._policies(parent, f"--project={basename(parent)}"))

    def _policies(self, parent: str, flag: str) -> dict[str, str]:
        constraints = [basename(item.get("constraint") or item["name"])
                       for item in self._list("org-policies", "list", flag)]
        return {constraint: f"{parent}/policies/{constraint}" for constraint in constraints}

    def sinks(self) -> dict[str, str]:
        """Sink name -> organizations/<id>/sinks/<name>."""
        return self._cached("sinks", lambda: {
            basename(item["name"]): f"{self.parent}/sinks/{basename(item['name'])}"
            for item in self._list("logging", "sinks", "list", f"--organization={self.org_id}")
        })


def tag_key_short_name(change: Change, changes: list[Change]) -> str | None:
    """The short name of a tag value's key: FAST keys its tag values "<key>/<value>" after their key's index."""
    if not isinstance(change.index, str) or "/" not in change.index:
        return None
    key_index = change.index.split("/", 1)[0]
    for other in changes:
        if (other.type == "google_tags_tag_key" and other.module_address == change.module_address
                and other.index == key_index):
            return other.after.get("short_name")
    return None


def existing_id(change: Change, changes: list[Change], org: Organization) -> str | None:
    """The import id of what a planned creation would collide with, or None."""
    after = change.after
    if change.type == "google_tags_tag_key":
        if after.get("parent") != org.parent:
            return None
        return org.tag_keys().get(after.get("short_name", ""))
    if change.type == "google_tags_tag_value":
        key = tag_key_short_name(change, changes)
        if key is None or "short_name" not in after:
            return None
        return org.tag_values().get(f"{org.org_id}/{key}/{after['short_name']}")
    if change.type == "google_org_policy_custom_constraint":
        if after.get("parent") != org.parent:
            return None
        return org.custom_constraints().get(after.get("name", ""))
    if change.type == "google_organization_iam_custom_role":
        if str(after.get("org_id")) != org.org_id:
            return None
        return org.custom_roles().get(after.get("role_id", ""))
    if change.type == "google_essential_contacts_contact":
        if after.get("parent") != org.parent:
            return None
        return org.contacts().get(str(after.get("email", "")).lower())
    if change.type == "google_org_policy_policy":
        if "name" not in after:
            return None
        if after.get("parent") == org.parent:
            return org.policies().get(basename(after["name"]))
        if org.project_parent is not None and after.get("parent") == org.project_parent:
            return org.project_policies().get(basename(after["name"]))
        return None
    if change.type == "google_logging_organization_sink":
        if str(after.get("org_id")) != org.org_id:
            return None
        return org.sinks().get(after.get("name", ""))
    return None


ADOPTABLE = frozenset({
    "google_tags_tag_key", "google_tags_tag_value", "google_org_policy_custom_constraint",
    "google_organization_iam_custom_role", "google_essential_contacts_contact", "google_org_policy_policy",
    "google_logging_organization_sink",
})


def adoptions(plan: dict, org: Organization) -> list[tuple[str, str]]:
    """(address, import id) for each planned creation the organization already has, in the plan's order."""
    changes = [Change.from_json(entry) for entry in plan.get("resource_changes", [])]
    found = []
    for change in changes:
        if change.type in ADOPTABLE and change.actions == ("create",):
            import_id = existing_id(change, changes, org)
            if import_id:
                found.append((change.address, import_id))
    return found


def present(block: dict, names: dict[str, str]) -> dict:
    """The set fields of a planned block, under the API's names."""
    return {api: block[planned] for planned, api in names.items() if block.get(planned) not in (None, "")}


def policy_spec(planned: dict) -> dict:
    """The Org Policy API's spec for a planned google_org_policy_policy's."""
    rules = []
    for entry in planned.get("rules") or []:
        # The provider keeps these three as "TRUE" or "FALSE".
        rule = {api: str(value).upper() == "TRUE" for api, value in present(
            entry, {"allow_all": "allowAll", "deny_all": "denyAll", "enforce": "enforce"}).items()}
        for values in entry.get("values") or []:
            rule["values"] = present(values, {"allowed_values": "allowedValues", "denied_values": "deniedValues"})
        for condition in entry.get("condition") or []:
            rule["condition"] = present(condition, {n: n for n in ("expression", "title", "description", "location")})
        if entry.get("parameters"):
            rule["parameters"] = json.loads(entry["parameters"])
        rules.append(rule)
    spec = {"rules": rules} if rules else {}
    return spec | {api: value for api, value in present(
        planned, {"inherit_from_parent": "inheritFromParent", "reset": "reset"}).items() if value}


def missing_project_policies(plan: dict, org: Organization) -> list[Change]:
    """The planned policies of the project that it does not have yet."""
    changes = [Change.from_json(entry) for entry in plan.get("resource_changes", [])]
    return [change for change in changes
            if change.type == "google_org_policy_policy" and change.actions == ("create",)
            and org.project_parent is not None and change.after.get("parent") == org.project_parent
            and existing_id(change, changes, org) is None]


def set_policy(change: Change, billing_project: str) -> None:
    spec = (change.after.get("spec") or [None])[0]
    if not spec:
        raise AdoptError(f"the plan does not say what {change.address} sets")
    policy = {"name": change.after["name"], "spec": policy_spec(spec)}
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as file:
        json.dump(policy, file)
        file.flush()
        result = call_gcloud(["org-policies", "set-policy", file.name, f"--billing-project={billing_project}"])
    if result.returncode != 0:
        raise AdoptError(f"cannot set {policy['name']}: {result.stderr.strip()}")


def hcl_string(value: str) -> str:
    """A quoted HCL string that stands for value exactly: JSON's escapes, and no template sequences."""
    return json.dumps(value).replace("${", "$${").replace("%{", "%%{")


def import_blocks(found: Iterable[tuple[str, str]]) -> str:
    blocks = []
    for address, import_id in found:
        to = address.replace("${", "$${").replace("%{", "%%{")
        blocks.append(f"import {{\n  to = {to}\n  id = {hcl_string(import_id)}\n}}\n")
    header = ("# Written by foundation/scripts/adopt.py for one apply of foundation/scripts/fast.sh, which deletes\n"
              "# it afterwards: what the organization already has of the stage, adopted instead of created.\n\n")
    return header + "\n".join(blocks)


def call_gcloud(args: list[str]) -> subprocess.CompletedProcess[str]:
    """Runs gcloud, again while the billing project's permissions and APIs are still propagating."""
    deadline = time.monotonic() + PROPAGATION_SECONDS
    waiting = False
    while True:
        try:
            result = subprocess.run(["gcloud", *args], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                                    check=False)
        except FileNotFoundError as error:
            raise AdoptError("gcloud is not installed") from error
        propagating = result.returncode != 0 and any(reason in result.stderr for reason in PROPAGATION_REASONS)
        if not propagating or time.monotonic() >= deadline:
            return result
        if not waiting:
            print(f"Waiting up to {PROPAGATION_SECONDS // 60} minutes for the new project to be usable by "
                  f"gcloud {' '.join(arg for arg in args if not arg.startswith('--'))}.", flush=True)
            waiting = True
        time.sleep(RETRY_SECONDS)


def run_gcloud(args: list[str]) -> list[dict]:
    result = call_gcloud(args)
    if result.returncode != 0:
        raise AdoptError(f"gcloud {' '.join(args)} failed: {result.stderr.strip()}")
    try:
        listed = json.loads(result.stdout or "[]")
    except json.JSONDecodeError as error:
        raise AdoptError(f"gcloud {' '.join(args)} did not answer JSON: {error}") from error
    if not isinstance(listed, list):
        raise AdoptError(f"gcloud {' '.join(args)} did not answer a list")
    return listed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--organization", required=True)
    parser.add_argument("--billing-project", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--project")
    parser.add_argument("--wait-seconds", type=int, default=POLICY_WAIT_SECONDS)
    args = parser.parse_args(argv)
    if not args.organization.isdigit():
        parser.error(f"--organization: {args.organization!r} is not an organization id")
    try:
        plan = json.loads(args.plan.read_text())
        missing = missing_project_policies(
            plan, Organization(args.organization, args.billing_project, run_gcloud, args.project))
        for change in missing:
            print(f"Setting {basename(change.after['name'])} on project {args.project}, an exception to the "
                  "organization's policy.", flush=True)
            set_policy(change, args.billing_project)
        # Listed anew, or known to be set: the listing may lag behind what was just set.
        found = adoptions(plan, Organization(args.organization, args.billing_project, run_gcloud, args.project))
        known = {address for address, _ in found}
        found += [(change.address, change.after["name"]) for change in missing if change.address not in known]
    except (OSError, json.JSONDecodeError, KeyError, AdoptError) as error:
        print(f"error: cannot work out what to adopt: {error}", file=sys.stderr)
        return 1
    args.out.unlink(missing_ok=True)
    if not found:
        print("The organization has none of what this apply creates.")
        return 0
    args.out.write_text(import_blocks(found))
    print(f"The organization has {len(found)} of the resources this apply creates; it adopts them:")
    for address, import_id in found:
        print(f"  {address} <- {import_id}")
    if missing and args.wait_seconds > 0:
        print(f"Waiting {args.wait_seconds} seconds for Google to enforce the new exceptions.", flush=True)
        time.sleep(args.wait_seconds)
    return 0


if __name__ == "__main__":
    sys.exit(main())
