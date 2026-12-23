"""foundation/scripts/adopt.py: which of a plan's creations the organization already has, as import blocks.

The organization is a dictionary of listings in place of gcloud; one test runs the script with a stub gcloud.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import REPO_ROOT

SCRIPT = REPO_ROOT / "foundation" / "scripts" / "adopt.py"
_spec = importlib.util.spec_from_file_location("adopt", SCRIPT)
adopt = importlib.util.module_from_spec(_spec)
sys.modules["adopt"] = adopt  # dataclasses look their module up by name
_spec.loader.exec_module(adopt)

ORG = "210987654321"
PARENT = f"organizations/{ORG}"


def change(address: str, type_: str, after: dict, index: object = None, actions=("create",),
           module: str = "module.organization[0]") -> dict:
    return {"address": address, "module_address": module, "type": type_, "index": index,
            "change": {"actions": list(actions), "after": after}}


TAG_KEY = change('module.organization[0].google_tags_tag_key.default["context"]', "google_tags_tag_key",
                 {"parent": PARENT, "short_name": "context"}, "context")
TAG_VALUE = change('module.organization[0].google_tags_tag_value.default["context/project-factory"]',
                   "google_tags_tag_value", {"short_name": "project-factory"}, "context/project-factory")
CONSTRAINT = change(
    'module.organization-iam[0].google_org_policy_custom_constraint.constraint["custom.denyBridgePerimeters"]',
    "google_org_policy_custom_constraint", {"parent": PARENT, "name": "custom.denyBridgePerimeters"},
    "custom.denyBridgePerimeters", module="module.organization-iam[0]")
ROLE = change('module.organization[0].google_organization_iam_custom_role.roles["gcveNetworkAdmin"]',
              "google_organization_iam_custom_role", {"org_id": ORG, "role_id": "gcveNetworkAdmin"},
              "gcveNetworkAdmin")
CONTACT = change(
    'module.organization[0].google_essential_contacts_contact.contact["$email_addresses:gcp-organization-admins"]',
    "google_essential_contacts_contact", {"parent": PARENT, "email": "GCP-Organization-Admins@example.com"},
    "$email_addresses:gcp-organization-admins")
POLICY = change(
    'module.organization-iam[0].google_org_policy_policy.default["iam.allowedPolicyMemberDomains"]',
    "google_org_policy_policy",
    {"parent": PARENT, "name": f"{PARENT}/policies/iam.allowedPolicyMemberDomains"},
    "iam.allowedPolicyMemberDomains", module="module.organization-iam[0]")
SINK = change('module.organization-iam[0].google_logging_organization_sink.sink["audit-logs"]',
              "google_logging_organization_sink", {"org_id": ORG, "name": "audit-logs"}, "audit-logs",
              module="module.organization-iam[0]")

# What an organization torn down with teardown.sh --all still has, as gcloud lists it.
LEFT_BEHIND = {
    "resource-manager tags keys list": [{"name": "tagKeys/281", "shortName": "context",
                                         "namespacedName": f"{ORG}/context"}],
    "resource-manager tags values list --parent=tagKeys/281": [
        {"name": "tagValues/282", "shortName": "project-factory", "namespacedName": f"{ORG}/context/project-factory"},
    ],
    "org-policies list-custom-constraints": [{"name": f"{PARENT}/customConstraints/custom.denyBridgePerimeters"}],
    "iam roles list": [{"name": f"{PARENT}/roles/gcveNetworkAdmin"}],
    "essential-contacts list": [{"name": f"{PARENT}/contacts/7", "email": "gcp-organization-admins@example.com"}],
    "org-policies list ": [{"constraint": "iam.allowedPolicyMemberDomains"}],
    "logging sinks list": [{"name": "audit-logs", "destination": "logging.googleapis.com/projects/old/..."}],
}


class FakeGcloud:
    def __init__(self, listings: dict[str, list[dict]]):
        self.listings = listings
        self.calls: list[str] = []

    def __call__(self, args: list[str]) -> list[dict]:
        command = " ".join(args)
        self.calls.append(command)
        return next((v for k, v in self.listings.items() if command.startswith(k)), [])


def found(changes: list[dict], listings: dict[str, list[dict]]) -> dict[str, str]:
    org = adopt.Organization(ORG, "bootstrap-0", FakeGcloud(listings))
    return dict(adopt.adoptions({"resource_changes": changes}, org))


def test_adopts_everything_a_torn_down_foundation_left():
    everything = [TAG_KEY, TAG_VALUE, CONSTRAINT, ROLE, CONTACT, POLICY, SINK]
    assert found(everything, LEFT_BEHIND) == {
        TAG_KEY["address"]: "tagKeys/281",
        TAG_VALUE["address"]: "tagValues/282",
        CONSTRAINT["address"]: f"{PARENT}/customConstraints/custom.denyBridgePerimeters",
        ROLE["address"]: f"{PARENT}/roles/gcveNetworkAdmin",
        CONTACT["address"]: f"{PARENT}/contacts/7",
        POLICY["address"]: f"{PARENT}/policies/iam.allowedPolicyMemberDomains",
        SINK["address"]: f"{PARENT}/sinks/audit-logs",
    }


def test_a_new_organization_adopts_nothing():
    assert found([TAG_KEY, TAG_VALUE, CONSTRAINT, ROLE, CONTACT, POLICY, SINK], {}) == {}


def test_only_creations_are_adopted():
    """What the state has already is updated or left alone, never imported again."""
    for actions in (("update",), ("no-op",), ("delete", "create")):
        updated = change(ROLE["address"], ROLE["type"], ROLE["change"]["after"], ROLE["index"], actions)
        assert found([updated], LEFT_BEHIND) == {}


def test_other_resources_are_never_adopted():
    bucket = change("google_storage_bucket.state", "google_storage_bucket", {"name": "state"})
    assert found([bucket], LEFT_BEHIND) == {}


@pytest.mark.parametrize("planned", [
    change(TAG_KEY["address"], "google_tags_tag_key", {"parent": "organizations/1", "short_name": "context"}),
    change(ROLE["address"], ROLE["type"], {"org_id": "1", "role_id": "gcveNetworkAdmin"}),
    change(POLICY["address"], POLICY["type"], {"parent": "folders/5", "name": "folders/5/policies/x"}),
])
def test_resources_of_another_parent_are_not_the_organizations(planned):
    assert found([planned], LEFT_BEHIND) == {}


def test_a_tag_value_is_found_under_its_keys_short_name():
    """The plan does not know a new key's id, so a value's key comes from the key's planned short name."""
    renamed_key = change(TAG_KEY["address"].replace('"context"', '"ctx"'), "google_tags_tag_key",
                         {"parent": PARENT, "short_name": "context"}, "ctx")
    value = change(TAG_VALUE["address"], "google_tags_tag_value", {"short_name": "project-factory"},
                   "ctx/project-factory")
    assert found([renamed_key, value], LEFT_BEHIND)[value["address"]] == "tagValues/282"


def test_a_tag_value_of_an_unknown_key_is_not_adopted():
    assert found([TAG_VALUE], LEFT_BEHIND) == {}  # no key change in the plan to name its key


def test_each_kind_is_listed_once():
    gcloud = FakeGcloud(LEFT_BEHIND)
    policies = [change(f'x["{n}"]', "google_org_policy_policy", {"parent": PARENT, "name": f"{PARENT}/policies/{n}"})
                for n in ("a.b", "c.d", "e.f")]
    adopt.adoptions({"resource_changes": policies}, adopt.Organization(ORG, "bootstrap-0", gcloud))
    assert gcloud.calls == [f"org-policies list --organization={ORG} --billing-project=bootstrap-0 --format=json"]


@pytest.mark.parametrize("listed", ["iam.allowedPolicyMemberDomains", "constraints/iam.allowedPolicyMemberDomains",
                                    f"{PARENT}/policies/iam.allowedPolicyMemberDomains"])
def test_policies_match_however_gcloud_names_their_constraint(listed):
    assert found([POLICY], {"org-policies list ": [{"constraint": listed}]}) != {}


def test_import_blocks_are_valid_hcl_for_any_id():
    blocks = adopt.import_blocks([(CONTACT["address"], 'organizations/1/contacts/${x}"\\%{y}')])
    assert f"  to = {CONTACT['address']}\n" in blocks
    assert r'  id = "organizations/1/contacts/$${x}\"\\%%{y}"' in blocks


# --- the exceptions of the IaC project -----------------------------------------------------------------------

PROJECT = "acme-iac-0"
WIF = "iam.workloadIdentityPoolProviders"
EXCEPTION = change(
    f'module.factory.module.projects-iam["iac-0"].google_org_policy_policy.default["{WIF}"]', "google_org_policy_policy",
    {"parent": f"projects/{PROJECT}", "name": f"projects/{PROJECT}/policies/{WIF}", "dry_run_spec": [], "spec": [{
        "inherit_from_parent": None, "reset": None, "rules": [{
            "allow_all": None, "condition": [], "deny_all": None, "enforce": None, "parameters": None,
            "values": [{"allowed_values": ["https://token.actions.githubusercontent.com"], "denied_values": None}]}]}]},
    WIF, module='module.factory.module.projects-iam["iac-0"]')


@pytest.mark.parametrize(("planned", "api"), [
    (EXCEPTION["change"]["after"]["spec"][0],
     {"rules": [{"values": {"allowedValues": ["https://token.actions.githubusercontent.com"]}}]}),
    ({"rules": [{"enforce": "FALSE", "condition": [{"expression": "resource.matchTag('1/a', 'b')", "title": "t",
                                                    "description": "", "location": None}]}, {"enforce": "TRUE"}],
      "inherit_from_parent": True},
     {"rules": [{"enforce": False, "condition": {"expression": "resource.matchTag('1/a', 'b')", "title": "t"}},
                {"enforce": True}], "inheritFromParent": True}),
    ({"rules": [{"allow_all": "TRUE", "values": []}]}, {"rules": [{"allowAll": True}]}),
    ({"rules": [{"enforce": "TRUE", "parameters": '{"allowed": ["a"]}'}]},
     {"rules": [{"enforce": True, "parameters": {"allowed": ["a"]}}]}),
    ({"rules": [], "reset": True}, {"reset": True}),
])
def test_a_planned_policy_becomes_the_apis(planned, api):
    assert adopt.policy_spec(planned) == api


def test_project_policies_are_adopted_only_for_the_project_named():
    listings = {f"org-policies list --project={PROJECT} ": [{"constraint": WIF}]}
    assert found([EXCEPTION], listings) == {}  # a project that may not exist yet is never listed
    org = adopt.Organization(ORG, "bootstrap-0", FakeGcloud(listings), project=PROJECT)
    assert dict(adopt.adoptions({"resource_changes": [EXCEPTION]}, org)) == {
        EXCEPTION["address"]: f"projects/{PROJECT}/policies/{WIF}"}


STUB_GCLOUD = """#!/usr/bin/env bash
echo "gcloud $*" >> "${CALL_LOG}"
if [[ "$1 $2" == "org-policies set-policy" ]]; then
  [[ -z "${STUB_SET_FAILS:-}" ]] || { echo "INVALID_ARGUMENT" >&2; exit 1; }
  cat "$3" >> "${CALL_LOG}.policies"; exit 0
fi
[[ "$*" != "org-policies list --project="* ]] || { echo "${STUB_PROJECT_POLICIES:-[]}"; exit 0; }
[[ -z "${STUB_FAIL:-}" ]] || { echo "PERMISSION_DENIED" >&2; exit 1; }
case "$*" in
  "resource-manager tags keys list "*) echo '[{"name": "tagKeys/281", "shortName": "context"}]' ;;
  *) echo '[]' ;;
esac
"""


@pytest.fixture
def stubbed(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gcloud").write_text(STUB_GCLOUD)
    (bin_dir / "gcloud").chmod(0o755)
    (tmp_path / "plan.json").write_text(json.dumps({"resource_changes": [TAG_KEY, ROLE]}))
    return {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "CALL_LOG": str(tmp_path / "calls.log")}


def run(tmp_path: Path, env: dict[str, str], *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--plan", str(tmp_path / "plan.json"), "--organization", ORG,
         "--billing-project", "bootstrap-0", "--out", str(tmp_path / "imports.tf"), *extra],
        env=env, capture_output=True, text=True, timeout=30)


def test_writes_the_import_blocks_and_says_what_it_adopts(tmp_path, stubbed):
    result = run(tmp_path, stubbed)
    assert result.returncode == 0, result.stderr
    written = (tmp_path / "imports.tf").read_text()
    assert f'import {{\n  to = {TAG_KEY["address"]}\n  id = "tagKeys/281"\n}}' in written
    assert "custom_role" not in written
    assert f"{TAG_KEY['address']} <- tagKeys/281" in result.stdout
    calls = (tmp_path / "calls.log").read_text()
    assert f"gcloud resource-manager tags keys list --parent={PARENT} --billing-project=bootstrap-0" in calls


def test_sets_the_projects_exceptions_before_the_apply_and_adopts_them(tmp_path, stubbed):
    """The organization's policy denies identity providers, and FAST creates the project's exception only after
    the provider that needs it."""
    (tmp_path / "plan.json").write_text(json.dumps({"resource_changes": [POLICY, EXCEPTION]}))
    result = run(tmp_path, stubbed, "--project", PROJECT, "--wait-seconds", "0")
    assert result.returncode == 0, result.stderr
    assert json.loads((tmp_path / "calls.log.policies").read_text()) == {
        "name": f"projects/{PROJECT}/policies/{WIF}",
        "spec": {"rules": [{"values": {"allowedValues": ["https://token.actions.githubusercontent.com"]}}]}}
    calls = [c for c in (tmp_path / "calls.log").read_text().splitlines() if "set-policy" in c]
    assert len(calls) == 1 and calls[0].endswith(" --billing-project=bootstrap-0")
    assert f'id = "projects/{PROJECT}/policies/{WIF}"' in (tmp_path / "imports.tf").read_text()
    assert f"Setting {WIF} on project {PROJECT}" in result.stdout


def test_an_exception_already_set_is_only_adopted(tmp_path, stubbed):
    (tmp_path / "plan.json").write_text(json.dumps({"resource_changes": [EXCEPTION]}))
    result = run(tmp_path, {**stubbed, "STUB_PROJECT_POLICIES": json.dumps([{"constraint": WIF}])},
                 "--project", PROJECT)  # the default wait would time out: nothing new, nothing to wait for
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "calls.log.policies").exists()
    assert f'id = "projects/{PROJECT}/policies/{WIF}"' in (tmp_path / "imports.tf").read_text()


def test_fails_when_an_exception_cannot_be_set(tmp_path, stubbed):
    (tmp_path / "plan.json").write_text(json.dumps({"resource_changes": [EXCEPTION]}))
    result = run(tmp_path, {**stubbed, "STUB_SET_FAILS": "1"}, "--project", PROJECT)
    assert result.returncode != 0 and "INVALID_ARGUMENT" in result.stderr
    assert not (tmp_path / "imports.tf").exists()


def test_writes_no_file_without_anything_to_adopt(tmp_path, stubbed):
    (tmp_path / "imports.tf").write_text("import { stale }")
    (tmp_path / "plan.json").write_text(json.dumps({"resource_changes": [ROLE]}))
    result = run(tmp_path, stubbed)
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "imports.tf").exists()


def test_fails_when_a_listing_fails(tmp_path, stubbed):
    result = run(tmp_path, {**stubbed, "STUB_FAIL": "1"})
    assert result.returncode != 0
    assert "PERMISSION_DENIED" in result.stderr
    assert not (tmp_path / "imports.tf").exists()


def test_refuses_an_organization_that_is_not_an_id(tmp_path, stubbed):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--plan", str(tmp_path / "plan.json"), "--organization", "example.com",
         "--billing-project", "bootstrap-0", "--out", str(tmp_path / "imports.tf")],
        env=stubbed, capture_output=True, text=True, timeout=30)
    assert result.returncode == 2 and "not an organization id" in result.stderr


@pytest.fixture
def gcloud_answers(monkeypatch):
    """Answers gcloud calls from a list, the last one for good, on a clock that only sleeping moves."""
    clock = {"now": 0.0, "calls": 0}

    def install(*answers: tuple[int, str, str]) -> dict:
        def run(command, **_):
            answer = answers[min(clock["calls"], len(answers) - 1)]
            clock["calls"] += 1
            return subprocess.CompletedProcess(command, answer[0], stdout=answer[1], stderr=answer[2])
        monkeypatch.setattr(adopt.subprocess, "run", run)
        return clock

    monkeypatch.setattr(adopt.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(adopt.time, "sleep", lambda seconds: clock.update(now=clock["now"] + seconds))
    return install


@pytest.mark.parametrize("reason", ["USER_PROJECT_DENIED", "SERVICE_DISABLED"])
def test_waits_for_a_new_billing_project_to_reach_every_service(gcloud_answers, capsys, reason):
    refused = (1, "", f"ERROR: Caller does not have required permission\n  reason: {reason}\n")
    clock = gcloud_answers(refused, refused, (0, '[{"name": "x"}]', ""))
    assert adopt.run_gcloud(["essential-contacts", "list"]) == [{"name": "x"}]
    assert clock["calls"] == 3 and clock["now"] == 2 * adopt.RETRY_SECONDS
    assert capsys.readouterr().out.count("Waiting") == 1  # said once, not at each try


def test_gives_up_on_a_billing_project_that_stays_refused(gcloud_answers):
    clock = gcloud_answers((1, "", "reason: USER_PROJECT_DENIED"))
    with pytest.raises(adopt.AdoptError, match="USER_PROJECT_DENIED"):
        adopt.run_gcloud(["essential-contacts", "list"])
    assert adopt.PROPAGATION_SECONDS <= clock["now"] <= adopt.PROPAGATION_SECONDS + adopt.RETRY_SECONDS


def test_any_other_failure_is_final(gcloud_answers):
    clock = gcloud_answers((1, "", "ERROR: PERMISSION_DENIED"))
    with pytest.raises(adopt.AdoptError, match="PERMISSION_DENIED"):
        adopt.run_gcloud(["iam", "roles", "list"])
    assert clock == {"now": 0.0, "calls": 1}
