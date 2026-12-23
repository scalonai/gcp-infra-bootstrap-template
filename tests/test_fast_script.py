"""foundation/scripts/fast.sh, run against stub gcloud and terraform binaries in a sandbox.

The script drives the one-time FAST run in a real organization, so its decisions are tested offline: which
identity it accepts, what it creates, when stage 0 moves its state, and what it refuses to do out of order.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from conftest import REPO_ROOT

SCRIPT = REPO_ROOT / "foundation" / "scripts" / "fast.sh"
STAGES = REPO_ROOT / "foundation" / "fabric" / "fast" / "stages"
DEFAULTS = yaml.safe_load((REPO_ROOT / "foundation" / "data" / "0-org-setup" / "defaults.yaml").read_text())
ORG_ID = str(DEFAULTS["global"]["organization"]["id"])
DOMAIN = DEFAULTS["global"]["organization"]["domain"]
PREFIX = DEFAULTS["projects"]["defaults"]["prefix"]
BOOTSTRAP_PROJECT = f"{PREFIX}-fast-bootstrap"
ADMIN_GROUP = DEFAULTS["context"]["email_addresses"]["gcp-organization-admins"]
ACCOUNT = f"admin@{DOMAIN}"
IAC_PROJECT = f"{PREFIX}-" + yaml.safe_load(
    (REPO_ROOT / "foundation" / "data" / "0-org-setup" / "projects" / "core" / "iac-0.yaml").read_text()
)["name"]
CLUSTER_PROJECTS = [
    f"{PREFIX}-" + yaml.safe_load(path.read_text())["name"]
    for path in sorted((REPO_ROOT / "foundation" / "data" / "2-project-factory" / "projects").glob("*.yaml"))
]
# What FAST's stages leave in its outputs bucket and in the local copy the script links from.
OUTPUT_FILES = (
    "providers/0-org-setup-providers.tf", "providers/2-networking-providers.tf",
    "providers/2-project-factory-providers.tf", "tfvars/0-globals.auto.tfvars.json",
    "tfvars/0-org-setup.auto.tfvars.json", "tfvars/2-networking.auto.tfvars.json",
)
ADOPTED_IMPORTS = "local-adopted-imports.tf"
ADC_TOKEN = "ya29.stub-adc-token"
# https://docs.cloud.google.com/resource-manager/docs/creating-managing-projects: 4-30 characters among
# letters, digits, single quotes, hyphens, spaces and "!", ending in a letter or digit.
PROJECT_DISPLAY_NAME = re.compile(r"[A-Za-z0-9' !-]{3,29}[A-Za-z0-9]")

# STUB_PARENT and STUB_STATE describe the temporary project; STUB_DELETED_PROJECTS lists other projects that
# are DELETE_REQUESTED, the others not existing. STUB_LISTED_PROJECTS are the organization's active projects as
# "<id>\t<name>" lines, and STUB_ACTIVE_PROJECTS the ids that really are active. STUB_LISTINGS maps the start of a JSON listing command to
# what it answers (adopt.py's), [] for any other.
STUB_GCLOUD = """#!/usr/bin/env bash
echo "gcloud $*" >> "${CALL_LOG}"
case "$*" in
  "projects describe ${IAC_PROJECT} --format=value(lifecycleState)")
    if [[ -n "${STUB_IAC_EXISTS:-}" || -f "${CALL_LOG}.iac" ]]; then echo ACTIVE
    elif [[ " ${STUB_DELETED_PROJECTS:-} " == *" $3 "* ]]; then echo DELETE_REQUESTED; else exit 1; fi ;;
  "projects describe ${IAC_PROJECT}") [[ -n "${STUB_IAC_EXISTS:-}" ]] || exit 1 ;;
  "storage ls gs://${OUTPUTS_BUCKET}/"*) [[ -n "${STUB_OUTPUTS_IN_BUCKET:-}" ]] || exit 1 ;;
  "storage cp "*)
    mkdir -p "${FAST_CONFIG_DIR}/providers" "${FAST_CONFIG_DIR}/tfvars"
    for f in ${OUTPUT_FILES}; do touch "${FAST_CONFIG_DIR}/$f"; done ;;
  "config get-value account") echo "${STUB_ACCOUNT:-}" ;;
  "auth print-access-token") [[ -n "${STUB_GCLOUD_CREDS:-}" ]] || exit 1; echo gcloud-token ;;
  "auth application-default print-access-token") [[ -n "${STUB_ADC:-}" ]] || exit 1; echo "${ADC_TOKEN}" ;;
  "organizations get-iam-policy "*) [[ -n "${STUB_ORG_MEMBERS:-}" ]] || exit 1; printf '%s\n' "${STUB_ORG_MEMBERS}" ;;
  "projects describe ${BOOTSTRAP_PROJECT} --format=value(parent.id)")
    [[ -n "${STUB_PARENT:-}" ]] || exit 1; echo "${STUB_PARENT}" ;;
  "projects describe ${BOOTSTRAP_PROJECT} --format=value(lifecycleState)")
    [[ -n "${STUB_PARENT:-}" ]] || exit 1; echo "${STUB_STATE:-ACTIVE}" ;;
  "billing projects describe ${STUB_BILLED:-none} "*) echo "billingAccounts/${STUB_BILLED_TO:-${BILLING_ACCOUNT}}" ;;
  "billing projects link "*)
    [[ -z "${STUB_BILLING_FULL:-}" ]] || { echo "Cloud billing quota exceeded: https://support.google.com/x" >&2; exit 1; } ;;
  "projects list "*) [[ -z "${STUB_LIST_FAILS:-}" ]] || exit 1; printf '%s\n' "${STUB_LISTED_PROJECTS:-}" ;;
  "projects describe "*" --format=value(lifecycleState)")
    [[ " ${STUB_ACTIVE_PROJECTS:-} " != *" $3 "* ]] || { echo ACTIVE; exit 0; }
    [[ " ${STUB_DELETED_PROJECTS:-} " == *" $3 "* ]] || exit 1; echo DELETE_REQUESTED ;;
  "projects describe "*" --format=value(parent.id)")
    [[ " ${STUB_ACTIVE_PROJECTS:-} " == *" $3 "* ]] || exit 1; echo "${ORG_ID}" ;;
  "projects describe "*) [[ -n "${STUB_PARENT:-}" ]] || exit 1 ;;
  *" --format=json")
    python3 -c 'import json, os, sys
command = " ".join(sys.argv[1:])
listings = json.loads(os.environ.get("STUB_LISTINGS") or "{}")
print(json.dumps(next((v for k, v in listings.items() if command.startswith(k)), [])))' "$@" ;;
esac
"""

# Google's token info endpoint: answers only for the ADC token, sent on stdin, with STUB_ADC_EMAIL's account.
STUB_CURL = """#!/usr/bin/env bash
echo "curl $*" >> "${CALL_LOG}"
[[ -z "${STUB_TOKENINFO_FAIL:-}" && "$(cat)" == "access_token=${ADC_TOKEN}" ]] || exit 22
if [[ -n "${STUB_ADC_EMAIL:-}" ]]; then
  printf '{\n  "email": "%s",\n  "email_verified": "true"\n}\n' "${STUB_ADC_EMAIL}"
else
  printf '{\n  "scope": "https://www.googleapis.com/auth/cloud-platform"\n}\n'
fi
"""

# $1 is -chdir=<stage>, $2 the subcommand. A stage-0 apply writes FAST's provider files when asked to.
# Each plan and apply records the provider's quota-project settings it ran with, each apply the import blocks
# it found in the stage (on one line), or "none". show -json answers STUB_PLAN_JSON.
STUB_TERRAFORM = """#!/usr/bin/env bash
echo "terraform $*" >> "${CALL_LOG}"
if [[ "$2" == plan ]]; then
  echo "${USER_PROJECT_OVERRIDE:-}|${GOOGLE_BILLING_PROJECT:-}" >> "${CALL_LOG}.plan-quota"
  for arg in "$@"; do [[ "${arg}" != -out=* ]] || touch "${arg#-out=}"; done
  exit "${STUB_PLAN_EXIT:-0}"
fi
if [[ "$2" == show ]]; then
  if [[ -n "${STUB_PLAN_JSON:-}" ]]; then printf '%s\n' "${STUB_PLAN_JSON}"; else echo '{"resource_changes": []}'; fi
  exit 0
fi
if [[ "$2" == apply ]]; then
  echo "${USER_PROJECT_OVERRIDE:-}|${GOOGLE_BILLING_PROJECT:-}" >> "${CALL_LOG}.quota"
  imports="${1#-chdir=}/local-adopted-imports.tf"
  if [[ -f "${imports}" ]]; then tr '\n' ' ' < "${imports}" >> "${CALL_LOG}.imports"; echo >> "${CALL_LOG}.imports"
  else echo none >> "${CALL_LOG}.imports"; fi
  # STUB_RATE_LIMITED: how many applies of the whole stage fail on a per-minute limit before one passes.
  if [[ "$*" != *" -target="* ]]; then
    applies=$(( $(cat "${CALL_LOG}.applies" 2>/dev/null || echo 0) + 1 )); echo "${applies}" > "${CALL_LOG}.applies"
    if (( applies <= ${STUB_RATE_LIMITED:-0} )); then
      echo "Error: Error creating service account: googleapi: Error 429: A quota has been reached" >&2; exit 1
    fi
  fi
  if [[ "$*" == *" -target="* ]]; then
    [[ "${STUB_APPLY_EXIT:-0}" != 0 || -n "${STUB_IAC_NOT_MADE:-}" ]] || touch "${CALL_LOG}.iac"
    exit "${STUB_APPLY_EXIT:-0}"
  fi
  if [[ -n "${STUB_WRITE_PROVIDERS:-}" ]]; then
    mkdir -p "${FAST_CONFIG_DIR}/providers" "${FAST_CONFIG_DIR}/tfvars"
    for f in ${OUTPUT_FILES}; do touch "${FAST_CONFIG_DIR}/$f"; done
  fi
  exit "${STUB_APPLY_EXIT:-0}"
fi
"""


@dataclass
class Sandbox:
    root: Path
    env: dict[str, str]

    @property
    def stages(self) -> Path:
        return self.root / "stages"

    @property
    def config(self) -> Path:
        return self.root / "config"

    def run(self, *args: str, **stub_env: str) -> subprocess.CompletedProcess[str]:
        env = {**self.env, **stub_env}
        return subprocess.run(
            ["bash", str(SCRIPT), *args], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=30
        )

    def calls(self, tool: str = "") -> list[str]:
        log = self.root / "calls.log"
        lines = log.read_text().splitlines() if log.exists() else []
        return [line for line in lines if line.startswith(tool)]

    def adopted(self) -> list[str]:
        """The import blocks each terraform apply found in its stage, on one line, or "none"."""
        log = self.root / "calls.log.imports"
        return log.read_text().splitlines() if log.exists() else []

    def plan_quota_settings(self) -> list[str]:
        """USER_PROJECT_OVERRIDE|GOOGLE_BILLING_PROJECT, as each terraform plan saw them."""
        log = self.root / "calls.log.plan-quota"
        return log.read_text().splitlines() if log.exists() else []

    def apply_quota_settings(self) -> list[str]:
        """USER_PROJECT_OVERRIDE|GOOGLE_BILLING_PROJECT, as each terraform apply saw them."""
        log = self.root / "calls.log.quota"
        return log.read_text().splitlines() if log.exists() else []

    def mutating_calls(self) -> list[str]:
        read_only = ("gcloud config get-value", "gcloud auth print-access-token",
                     "gcloud auth application-default print-access-token", "gcloud projects describe", "gcloud projects list",
                     "gcloud billing projects describe",
                     "gcloud organizations get-iam-policy", "gcloud storage ls", "curl ")
        return [c for c in self.calls() if not c.startswith(read_only) and not c.endswith(" --format=json")]

    def write_outputs(self, *names: str) -> None:
        for name in names:
            path = self.config / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

    def link_stage0(self) -> None:
        """The state of a stage 0 that has already moved to its bucket."""
        self.write_outputs("providers/0-org-setup-providers.tf")
        (self.stages / "0-org-setup" / "0-org-setup-providers.tf").symlink_to(
            self.config / "providers" / "0-org-setup-providers.tf"
        )


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    for stage in ("0-org-setup", "2-networking", "2-project-factory"):
        (tmp_path / "stages" / stage).mkdir(parents=True)
        shutil.copy(STAGES / stage / ".fast-stage.env", tmp_path / "stages" / stage)
    (tmp_path / "config").mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("gcloud", STUB_GCLOUD), ("curl", STUB_CURL), ("terraform", STUB_TERRAFORM)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    inherited = {k: v for k, v in os.environ.items() if k not in ("USER_PROJECT_OVERRIDE", "GOOGLE_BILLING_PROJECT")}
    env = {
        **inherited,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "TF": "terraform",
        "FAST_STAGES_DIR": str(tmp_path / "stages"),
        "FAST_CONFIG_DIR": str(tmp_path / "config"),
        "FAST_POLICY_WAIT_SECONDS": "0", "FAST_BILLING_WAIT_SECONDS": "0",
        "FAST_RATE_LIMIT_WAIT_SECONDS": "0",
        "CALL_LOG": str(tmp_path / "calls.log"),
        "ADC_TOKEN": ADC_TOKEN,
        "STUB_ACCOUNT": ACCOUNT,
        "STUB_GCLOUD_CREDS": "1",
        "STUB_ADC": "1",
        "STUB_ADC_EMAIL": ACCOUNT,
        "STUB_ORG_MEMBERS": f"group:{ADMIN_GROUP}\ndomain:{DOMAIN}",
        "IAC_PROJECT": IAC_PROJECT,
        "BOOTSTRAP_PROJECT": BOOTSTRAP_PROJECT,
        "ORG_ID": ORG_ID,
        "BILLING_ACCOUNT": DEFAULTS["global"]["billing_account"],
        "OUTPUTS_BUCKET": f"{IAC_PROJECT}-iac-outputs",
        "OUTPUT_FILES": " ".join(OUTPUT_FILES),
    }
    return Sandbox(tmp_path, env)


def flag(call: str, name: str) -> str:
    match = re.search(rf"{name}=(\S+)", call)
    assert match, f"{name} not in {call}"
    return match.group(1)


# --- identity --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("step", [["bootstrap-project"], ["apply", "2-networking"], ["cleanup"]])
def test_refuses_an_account_outside_the_domain(sandbox, step):
    result = sandbox.run(*step, STUB_ACCOUNT="someone@gmail.com")
    assert result.returncode != 0
    assert f"not a {DOMAIN} user" in result.stderr
    assert sandbox.mutating_calls() == []


def test_refuses_without_application_default_credentials(sandbox):
    result = sandbox.run("bootstrap-project", STUB_ADC="")
    assert result.returncode != 0
    assert "application-default login" in result.stderr
    assert sandbox.mutating_calls() == []


def test_refuses_an_account_gcloud_has_no_credentials_for(sandbox):
    result = sandbox.run("bootstrap-project", STUB_GCLOUD_CREDS="")
    assert result.returncode != 0
    assert f"gcloud auth login {ACCOUNT}" in result.stderr
    assert sandbox.mutating_calls() == []


@pytest.mark.parametrize("step", [["bootstrap-project"], ["apply", "0-org-setup"], ["cleanup"]])
def test_refuses_when_terraform_would_run_as_another_account(sandbox, step):
    """gcloud and ADC sign in separately: a leftover ADC login would make Terraform act as someone else."""
    result = sandbox.run(*step, STUB_ADC_EMAIL=f"superadmin@{DOMAIN}")
    assert result.returncode != 0
    assert f"Terraform would run as superadmin@{DOMAIN}" in result.stderr
    assert f"sign in as {ACCOUNT}" in result.stderr
    assert sandbox.mutating_calls() == []


def test_refuses_application_default_credentials_without_an_email(sandbox):
    result = sandbox.run("bootstrap-project", STUB_ADC_EMAIL="")
    assert result.returncode != 0
    assert "Terraform would run as an unknown principal" in result.stderr
    assert sandbox.mutating_calls() == []


def test_refuses_when_the_token_lookup_fails(sandbox):
    result = sandbox.run("bootstrap-project", STUB_TOKENINFO_FAIL="1")
    assert result.returncode != 0
    assert "could not look up the account behind Application Default Credentials" in result.stderr
    assert sandbox.mutating_calls() == []


def test_the_adc_token_never_appears_on_a_command_line(sandbox):
    assert sandbox.run("bootstrap-project").returncode == 0
    assert sandbox.calls("curl")
    assert not [call for call in sandbox.calls() if ADC_TOKEN in call]


def test_refuses_an_account_outside_the_admin_group(sandbox):
    result = sandbox.run("bootstrap-project", STUB_ORG_MEMBERS="")
    assert result.returncode != 0
    assert f"add it to {ADMIN_GROUP}" in result.stderr
    assert sandbox.mutating_calls() == []


@pytest.mark.parametrize("step", [["bootstrap-project"], ["apply", "0-org-setup"]])
def test_refuses_an_account_with_organization_roles_of_its_own(sandbox, step):
    """Like the super admin: stage 0 would take its direct grants away halfway through the first apply."""
    members = f"group:{ADMIN_GROUP}\nuser:{ACCOUNT}"
    result = sandbox.run(*step, STUB_ORG_MEMBERS=members)
    assert result.returncode != 0
    assert f"run every step as a member of {ADMIN_GROUP}" in result.stderr
    assert sandbox.mutating_calls() == []


def test_another_users_own_roles_do_not_matter(sandbox):
    members = f"group:{ADMIN_GROUP}\nuser:super{ACCOUNT}\nuser:{ACCOUNT}.example"
    result = sandbox.run("bootstrap-project", STUB_ORG_MEMBERS=members)
    assert result.returncode == 0, result.stderr


# --- deleted project ids ---------------------------------------------------------------------------------

@pytest.mark.parametrize("step", [["all"], ["apply", "0-org-setup"], ["apply", "2-networking"],
                                  ["apply", "2-project-factory"]])
@pytest.mark.parametrize("deleted", [IAC_PROJECT, *CLUSTER_PROJECTS])
def test_refuses_project_ids_google_will_not_give_out_again(sandbox, step, deleted):
    """After teardown.sh --all the old ids stay deleted: the foundation needs a new projects.prefix."""
    result = sandbox.run(*step, STUB_PARENT=ORG_ID, STUB_DELETED_PROJECTS=deleted)
    assert result.returncode != 0
    assert f"project {deleted} was deleted" in result.stderr and "set a new projects.prefix" in result.stderr
    assert sandbox.mutating_calls() == []


def test_checks_the_project_ids_once_per_run(sandbox):
    result = sandbox.run("all", STUB_WRITE_PROVIDERS="1", STUB_PARENT=ORG_ID)
    assert result.returncode == 0, result.stderr
    described = sandbox.calls(f"gcloud projects describe {CLUSTER_PROJECTS[0]} --format=value(lifecycleState)")
    assert len(described) == 2  # once for its id, once before the stage that creates it


# --- bootstrap-project -----------------------------------------------------------------------------------

def test_bootstrap_project_creates_a_billed_project_in_the_organization(sandbox):
    result = sandbox.run("bootstrap-project")
    assert result.returncode == 0, result.stderr

    calls = sandbox.mutating_calls()
    assert calls[0] == (
        f"gcloud projects create {BOOTSTRAP_PROJECT} --organization={ORG_ID} --name=FAST bootstrap - temporary"
    )
    assert calls[1] == (
        f"gcloud billing projects link {BOOTSTRAP_PROJECT} --billing-account={DEFAULTS['global']['billing_account']}"
    )
    assert calls[2].startswith("gcloud services enable ") and calls[2].endswith(f"--project={BOOTSTRAP_PROJECT}")
    assert calls[3:] == [
        f"gcloud config set project {BOOTSTRAP_PROJECT}",
        f"gcloud auth application-default set-quota-project {BOOTSTRAP_PROJECT}",
    ]


def test_bootstrap_project_has_a_name_and_id_google_accepts(sandbox):
    """gcloud only finds out at create time: "(temporary)" once failed with INVALID_ARGUMENT."""
    assert sandbox.run("bootstrap-project").returncode == 0
    create = sandbox.calls("gcloud projects create")[0]
    assert PROJECT_DISPLAY_NAME.fullmatch(create.split("--name=", 1)[1])
    assert re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", create.split()[3])


def test_bootstrap_project_enables_the_apis_fast_lists_and_storage(sandbox):
    readme = (STAGES / "0-org-setup" / "README.md").read_text()
    block = re.search(r"gcloud services enable(.*?)```", readme, re.DOTALL)
    assert block, "service list not found in the 0-org-setup README"
    expected = set(re.findall(r"[\w-]+\.googleapis\.com", block.group(1)))

    sandbox.run("bootstrap-project")
    enable = next(c for c in sandbox.calls("gcloud services enable"))
    # The first apply bills its bucket requests to this project too; Storage is otherwise only on by default.
    assert set(re.findall(r"[\w-]+\.googleapis\.com", enable)) == expected | {"storage.googleapis.com"}


def test_bootstrap_project_is_rerunnable(sandbox):
    result = sandbox.run("bootstrap-project", STUB_PARENT=ORG_ID)
    assert result.returncode == 0, result.stderr
    assert "already exists" in result.stdout
    assert not sandbox.calls("gcloud projects create")


def test_bootstrap_project_does_not_link_billing_twice(sandbox):
    """Google counts a second link of the same project against the account's limit, and refuses it once full."""
    result = sandbox.run("bootstrap-project", STUB_PARENT=ORG_ID, STUB_BILLED=BOOTSTRAP_PROJECT, STUB_BILLING_FULL="1")
    assert result.returncode == 0, result.stderr
    assert not sandbox.calls("gcloud billing projects link")
    assert sandbox.calls("gcloud services enable")


def test_bootstrap_project_moves_to_the_configured_billing_account(sandbox):
    result = sandbox.run("bootstrap-project", STUB_PARENT=ORG_ID, STUB_BILLED=BOOTSTRAP_PROJECT, STUB_BILLED_TO="OLD")
    assert result.returncode == 0, result.stderr
    assert len(sandbox.calls("gcloud billing projects link")) == 1


def test_bootstrap_project_says_what_to_do_when_the_billing_account_is_full(sandbox):
    result = sandbox.run("bootstrap-project", STUB_PARENT=ORG_ID, STUB_BILLING_FULL="1")
    assert result.returncode != 0
    assert "Cloud billing quota exceeded" in result.stderr  # Google's own words stay
    assert "support.google.com/code/contact/billing_quota_increase" in result.stderr.split("error: ")[1]
    assert not sandbox.calls("gcloud services enable")


def test_all_deletes_the_temporary_project_before_the_next_ones_need_its_billing(sandbox):
    """A billing account links a limited number of projects: the temporary one leaves before the network's and the
    clusters' come."""
    result = sandbox.run("all", STUB_WRITE_PROVIDERS="1", STUB_PARENT=ORG_ID, STUB_BILLED=BOOTSTRAP_PROJECT)
    assert result.returncode == 0, result.stderr
    calls = sandbox.calls()
    unlinked = calls.index(f"gcloud billing projects unlink {BOOTSTRAP_PROJECT}")
    deleted = calls.index(f"gcloud projects delete {BOOTSTRAP_PROJECT}")
    networking = next(i for i, c in enumerate(calls) if c.startswith("terraform") and "2-networking init" in c)
    moved = max(i for i, c in enumerate(calls) if c.startswith("terraform") and "0-org-setup apply" in c)
    assert moved < unlinked < deleted < networking


@pytest.mark.parametrize(("stage", "linked"), [
    ("0-org-setup", BOOTSTRAP_PROJECT), ("2-networking", IAC_PROJECT), ("2-project-factory", IAC_PROJECT)])
def test_no_stage_creates_a_project_a_full_billing_account_would_refuse(sandbox, stage, linked):
    """Terraform would create it, fail to link it, then delete it to start over: its id would be gone for good."""
    if stage != "0-org-setup":
        sandbox.link_stage0()
        sandbox.write_outputs(*OUTPUT_FILES)
    result = sandbox.run("apply", stage, STUB_PARENT=ORG_ID, STUB_BILLING_FULL="1")
    assert result.returncode != 0
    assert "error: no room for " in result.stderr and "billing_quota_increase" in result.stderr
    assert "deleted in the last 30 days" in result.stderr  # the Console does not list them on the account
    assert [c.split()[4] for c in sandbox.calls("gcloud billing projects link")] == [linked]  # linked already: no change
    assert sandbox.calls("terraform") == []


def test_a_full_billing_account_does_not_matter_once_the_projects_exist(sandbox):
    sandbox.link_stage0()
    sandbox.write_outputs(*OUTPUT_FILES)
    result = sandbox.run("apply", "2-project-factory", STUB_PARENT=ORG_ID, STUB_BILLING_FULL="1",
                         STUB_ACTIVE_PROJECTS=" ".join(CLUSTER_PROJECTS))
    assert result.returncode == 0, result.stderr


def test_bootstrap_project_restores_a_deleted_project(sandbox):
    """A deleted project keeps its id for 30 days, and nothing can use it: the step restores it."""
    result = sandbox.run("bootstrap-project", STUB_PARENT=ORG_ID, STUB_STATE="DELETE_REQUESTED")
    assert result.returncode == 0, result.stderr
    calls = sandbox.mutating_calls()
    assert calls[0] == f"gcloud projects undelete {BOOTSTRAP_PROJECT}"
    assert calls[1].startswith(f"gcloud billing projects link {BOOTSTRAP_PROJECT}")
    assert not sandbox.calls("gcloud projects create")


# --- a prefix changed halfway --------------------------------------------------------------------------------
# Whether someone else's projects have the ids of a prefix only shows in stage 0's first apply. The next prefix
# goes on from there, temporary project included.

EARLIER = "earlier-fast-bootstrap"
UNDER_AN_EARLIER_PREFIX = {
    "STUB_LISTED_PROJECTS": f"someone-elses-0\tShop\nmy-fast-bootstrap\tMine\n{EARLIER}\tFAST bootstrap - temporary",
    "STUB_ACTIVE_PROJECTS": f"someone-elses-0 my-fast-bootstrap {EARLIER}",
}


def test_all_goes_on_with_the_temporary_project_of_an_earlier_prefix(sandbox):
    result = sandbox.run("all", STUB_WRITE_PROVIDERS="1", **UNDER_AN_EARLIER_PREFIX)
    assert result.returncode == 0, result.stderr
    assert f"Using temporary project {EARLIER}" in result.stdout
    assert not sandbox.calls("gcloud projects create")
    assert sandbox.apply_quota_settings()[0] == f"true|{EARLIER}"
    assert sandbox.calls("gcloud projects delete") == [f"gcloud projects delete {EARLIER}"]


def test_a_temporary_project_only_a_lagging_list_still_has_is_not_used(sandbox):
    result = sandbox.run("bootstrap-project", **{**UNDER_AN_EARLIER_PREFIX, "STUB_ACTIVE_PROJECTS": ""})
    assert result.returncode == 0, result.stderr
    assert [c.split()[3] for c in sandbox.calls("gcloud projects create")] == [BOOTSTRAP_PROJECT]


def test_stops_when_it_cannot_tell_whether_there_is_a_temporary_project(sandbox):
    result = sandbox.run("bootstrap-project", STUB_LIST_FAILS="1")
    assert result.returncode != 0 and "cannot list the projects of organization" in result.stderr
    assert sandbox.mutating_calls() == []


def test_a_named_temporary_project_is_never_replaced(sandbox):
    result = sandbox.run("bootstrap-project", FAST_BOOTSTRAP_PROJECT="named-0", **UNDER_AN_EARLIER_PREFIX)
    assert result.returncode == 0, result.stderr
    assert [c.split()[3] for c in sandbox.calls("gcloud projects create")] == ["named-0"]


@pytest.mark.parametrize(("stage", "setting"), [
    ("0-org-setup", "projects.prefix"), ("2-networking", "projects.network"),
    ("2-project-factory", "[clusters.<key>]"),
])
def test_a_failed_apply_says_what_to_change_when_a_project_id_is_taken(sandbox, stage, setting):
    if stage != "0-org-setup":
        sandbox.link_stage0()
        sandbox.write_outputs(*OUTPUT_FILES)
    result = sandbox.run("apply", stage, STUB_PARENT=ORG_ID, STUB_APPLY_EXIT="1")
    assert result.returncode != 0
    hint = result.stderr.split("already exists", 1)[1]
    assert setting in hint and "bootstrap.sh" in hint


def test_first_org_setup_run_refuses_a_deleted_bootstrap_project(sandbox):
    result = sandbox.run("apply", "0-org-setup", STUB_PARENT=ORG_ID, STUB_STATE="DELETE_REQUESTED")
    assert result.returncode != 0 and "bootstrap-project first" in result.stderr
    assert sandbox.calls("terraform") == []


def test_bootstrap_project_refuses_a_project_outside_the_organization(sandbox):
    result = sandbox.run("bootstrap-project", STUB_PARENT="999")
    assert result.returncode != 0
    assert "FAST_BOOTSTRAP_PROJECT" in result.stderr
    assert sandbox.mutating_calls() == []


# --- apply 0-org-setup -----------------------------------------------------------------------------------

BILL_TO_BOOTSTRAP = f"true|{BOOTSTRAP_PROJECT}"


def plan_file(calls: list[str]) -> str:
    return next(flag(c, "-out") for c in calls if c.split()[2] == "plan")


def test_first_org_setup_run_applies_locally_then_moves_the_state(sandbox):
    result = sandbox.run("apply", "0-org-setup", STUB_WRITE_PROVIDERS="1", STUB_PARENT=ORG_ID)
    assert result.returncode == 0, result.stderr

    stage = sandbox.stages / "0-org-setup"
    calls = [c.replace(f"-chdir={stage} ", "") for c in sandbox.calls("terraform")]
    plans = [flag(c, "-out") for c in calls if c.split()[1] == "plan"]
    tfvars = REPO_ROOT / "foundation" / "tfvars" / "0-org-setup.tfvars"
    assert calls == [
        "terraform init -input=false",
        f"terraform plan -input=false -var-file={tfvars} -out={plans[0]}",  # what to adopt
        f"terraform show -json {plans[0]}",
        # The IaC project first: its exceptions must be in force before the rest.
        f'terraform apply -var-file={tfvars} -target=module.factory.module.projects["iac-0"].google_project.project[0]',
        f"terraform plan -input=false -var-file={tfvars} -out={plans[1]}",
        f"terraform show -json {plans[1]}",
        f"terraform apply -var-file={tfvars}",
        "terraform init -migrate-state",
        f"terraform apply -var-file={tfvars}",
    ]
    assert not any(Path(plan).parent.exists() for plan in plans)  # a plan holds the stage's values
    link = stage / "0-org-setup-providers.tf"
    assert link.is_symlink() and link.resolve() == (sandbox.config / "providers" / "0-org-setup-providers.tf")


def test_first_org_setup_run_bills_quota_to_the_bootstrap_project_until_the_state_moves(sandbox):
    """The provider ignores the ADC quota project; FAST's service account cannot use the bootstrap one."""
    assert sandbox.run("apply", "0-org-setup", STUB_WRITE_PROVIDERS="1", STUB_PARENT=ORG_ID).returncode == 0
    assert sandbox.apply_quota_settings() == [BILL_TO_BOOTSTRAP, BILL_TO_BOOTSTRAP, "|"]
    assert sandbox.plan_quota_settings() == [BILL_TO_BOOTSTRAP, BILL_TO_BOOTSTRAP]

    calls = [re.sub(r"^terraform -chdir=\S+ (\w+).*", r"terraform \1", c) for c in sandbox.mutating_calls()]
    assert calls == [
        f"gcloud billing projects link {BOOTSTRAP_PROJECT} --billing-account={DEFAULTS['global']['billing_account']}",
        "terraform init", "terraform plan", "terraform show", "terraform apply",
        "terraform plan", "terraform show", "terraform apply",
        f"gcloud config set project {IAC_PROJECT}",
        f"gcloud auth application-default set-quota-project {IAC_PROJECT}",
        "terraform init", "terraform apply",
    ]


def test_first_org_setup_run_needs_the_bootstrap_project(sandbox):
    result = sandbox.run("apply", "0-org-setup", STUB_PARENT="")
    assert result.returncode != 0
    assert "bootstrap-project first" in result.stderr
    assert sandbox.mutating_calls() == []


def test_first_org_setup_dry_run_shows_the_quota_settings(sandbox):
    result = sandbox.run("apply", "0-org-setup", "--dry-run", STUB_PARENT=ORG_ID)
    assert result.returncode == 0, result.stderr
    assert (f"+ env USER_PROJECT_OVERRIDE=true GOOGLE_BILLING_PROJECT={BOOTSTRAP_PROJECT} "
            f"{sandbox.env['TF']} -chdir=") in result.stdout
    assert " -target=module.factory" in result.stdout
    assert f"import blocks into {sandbox.stages / '0-org-setup' / ADOPTED_IMPORTS}" in result.stdout
    assert sandbox.calls("terraform") == []


def test_first_org_setup_run_sets_the_exceptions_fast_creates_too_late(sandbox):
    """The organization's policy denies identity providers, and FAST creates the IaC project's exception after the
    provider: with the policy already enforced, only an exception set before the apply lets it pass."""
    name = f"projects/{IAC_PROJECT}/policies/iam.workloadIdentityPoolProviders"
    exception = {
        "address": 'module.factory.module.projects-iam["iac-0"].google_org_policy_policy.default["x"]',
        "type": "google_org_policy_policy", "index": "x", "change": {"actions": ["create"], "after": {
            "parent": f"projects/{IAC_PROJECT}", "name": name,
            "spec": [{"rules": [{"values": [{"allowed_values": ["https://token.actions.githubusercontent.com"]}]}]}]}}}
    result = sandbox.run("apply", "0-org-setup", STUB_WRITE_PROVIDERS="1", STUB_PARENT=ORG_ID,
                         STUB_PLAN_JSON=json.dumps({"resource_changes": [exception]}))
    assert result.returncode == 0, result.stderr
    calls = [c for c in sandbox.calls() if "set-policy" in c or c.startswith("terraform") and " apply " in c]
    assert ["-target=" in c for c in calls] == [True, False, False, False]  # the project, then its exception
    assert calls[1].startswith("gcloud org-policies set-policy ")
    project_only, full, _ = sandbox.adopted()
    assert project_only == "none" and f'id = "{name}"' in full


def test_an_apply_goes_on_after_a_per_minute_limit(sandbox):
    """Stage 0 creates more service accounts than Google allows in a minute."""
    result = sandbox.run("apply", "0-org-setup", STUB_WRITE_PROVIDERS="1", STUB_PARENT=ORG_ID, STUB_RATE_LIMITED="2")
    assert result.returncode == 0, result.stderr
    assert result.stderr.count("Error 429") == 2  # Terraform's errors still show
    assert result.stdout.count("confirm the plan again") == 2
    assert len(applied_stages(sandbox)) == 1 + 3 + 1  # the project, the stage until it passes, then from its bucket


def test_an_apply_gives_up_on_a_limit_that_stays(sandbox):
    result = sandbox.run("apply", "0-org-setup", STUB_PARENT=ORG_ID, STUB_RATE_LIMITED="9")
    assert result.returncode != 0 and "error: the first apply failed" in result.stderr
    assert len(applied_stages(sandbox)) == 1 + 3
    assert not (sandbox.stages / "0-org-setup" / ADOPTED_IMPORTS).exists()


def test_first_org_setup_run_stops_when_the_iac_project_is_not_there(sandbox):
    result = sandbox.run("apply", "0-org-setup", STUB_PARENT=ORG_ID, STUB_IAC_NOT_MADE="1")
    assert result.returncode != 0 and f"project {IAC_PROJECT} was not created" in result.stderr
    assert len(applied_stages(sandbox)) == 1


@pytest.mark.parametrize("project", [{}, {"STUB_IAC_EXISTS": "1"}], ids=["before the project", "after it"])
def test_failed_first_org_setup_run_does_not_move_the_state(sandbox, project):
    if project:
        (sandbox.stages / "0-org-setup" / "terraform.tfstate").write_text('{"version": 4}')
    result = sandbox.run("apply", "0-org-setup", STUB_APPLY_EXIT="1", STUB_PARENT=ORG_ID, **project)
    assert result.returncode != 0
    assert "run this step again" in result.stderr
    assert not (sandbox.stages / "0-org-setup" / "0-org-setup-providers.tf").is_symlink()
    assert [c.split()[2] for c in sandbox.calls("terraform")] == ["init", "plan", "show", "apply"]  # no migration
    assert not sandbox.calls("gcloud auth application-default set-quota-project")


def test_later_org_setup_runs_use_the_bucket(sandbox):
    sandbox.link_stage0()
    result = sandbox.run("apply", "0-org-setup")
    assert result.returncode == 0, result.stderr
    assert [c.split()[2] for c in sandbox.calls("terraform")] == ["init", "apply"]
    assert "-migrate-state" in sandbox.calls("terraform")[0]  # resumes an interrupted migration
    assert sandbox.apply_quota_settings() == ["|"]
    assert sandbox.mutating_calls()[1] == f"gcloud auth application-default set-quota-project {IAC_PROJECT}"


# What stage 0 plans at the organization's level, as `terraform show -json` gives it.
TAG_KEY = {
    "address": 'module.organization[0].google_tags_tag_key.default["context"]',
    "module_address": "module.organization[0]", "type": "google_tags_tag_key", "index": "context",
    "change": {"actions": ["create"], "after": {"parent": f"organizations/{ORG_ID}", "short_name": "context"}},
}
POLICY = {
    "address": 'module.organization-iam[0].google_org_policy_policy.default["compute.skipDefaultNetworkCreation"]',
    "module_address": "module.organization-iam[0]", "type": "google_org_policy_policy",
    "index": "compute.skipDefaultNetworkCreation",
    "change": {"actions": ["create"], "after": {
        "parent": f"organizations/{ORG_ID}",
        "name": f"organizations/{ORG_ID}/policies/compute.skipDefaultNetworkCreation",
    }},
}
ROLE = {
    "address": 'module.organization[0].google_organization_iam_custom_role.roles["gcveNetworkAdmin"]',
    "module_address": "module.organization[0]", "type": "google_organization_iam_custom_role",
    "index": "gcveNetworkAdmin",
    "change": {"actions": ["create"], "after": {"org_id": ORG_ID, "role_id": "gcveNetworkAdmin"}},
}


def test_first_org_setup_run_adopts_what_the_organization_already_has(sandbox):
    """Org policies Google preset, and what an earlier foundation left: creating them would fail with 409."""
    listings = {
        "resource-manager tags keys list": [{"name": "tagKeys/123", "shortName": "context"}],
        "org-policies list ": [{"constraint": "compute.skipDefaultNetworkCreation"}],
    }
    result = sandbox.run("apply", "0-org-setup", STUB_WRITE_PROVIDERS="1", STUB_PARENT=ORG_ID,
                         STUB_PLAN_JSON=json.dumps({"resource_changes": [TAG_KEY, POLICY, ROLE]}),
                         STUB_LISTINGS=json.dumps(listings))
    assert result.returncode == 0, result.stderr
    project_only, first, later = sandbox.adopted()
    assert project_only == first  # the project's own dependencies are among them
    assert f'to = {TAG_KEY["address"]}   id = "tagKeys/123"' in first
    assert (f'to = {POLICY["address"]}   id = "organizations/{ORG_ID}/policies/compute.skipDefaultNetworkCreation"'
            in first)
    assert "custom_role" not in first  # the organization has no such role: the apply creates it
    assert later == "none"  # in the state after the first apply
    assert not (sandbox.stages / "0-org-setup" / ADOPTED_IMPORTS).exists()
    listed = [c for c in sandbox.calls("gcloud") if c.endswith("--format=json")]
    assert listed and all(f"--billing-project={BOOTSTRAP_PROJECT}" in c for c in listed)


def test_first_org_setup_run_stops_when_it_cannot_tell_what_exists(sandbox):
    result = sandbox.run("apply", "0-org-setup", STUB_PARENT=ORG_ID, STUB_PLAN_EXIT="1")
    assert result.returncode != 0
    assert "could not work out what the organization already has" in result.stderr
    assert [c.split()[2] for c in sandbox.calls("terraform")] == ["init", "plan"]


def test_failed_first_org_setup_run_leaves_no_import_blocks_behind(sandbox):
    listings = {"resource-manager tags keys list": [{"name": "tagKeys/123", "shortName": "context"}]}
    result = sandbox.run("apply", "0-org-setup", STUB_PARENT=ORG_ID, STUB_APPLY_EXIT="1",
                         STUB_PLAN_JSON=json.dumps({"resource_changes": [TAG_KEY]}),
                         STUB_LISTINGS=json.dumps(listings))
    assert result.returncode != 0
    assert "tagKeys/123" in sandbox.adopted()[0]
    assert not (sandbox.stages / "0-org-setup" / ADOPTED_IMPORTS).exists()


def test_org_setup_tfvars_leave_the_imports_to_the_script():
    """FAST's import variables would import the same resources as the adopted import blocks, which fails."""
    tfvars = (REPO_ROOT / "foundation" / "tfvars" / "0-org-setup.tfvars").read_text()
    assert not re.search(r"^\s*(org_policies|custom_roles|contacts)_imports\s*=", tfvars, re.MULTILINE)


def test_org_setup_on_a_new_machine_fetches_the_outputs_instead_of_starting_over(sandbox):
    """Stage 0 applied elsewhere: its outputs bucket has the provider file this machine lacks."""
    result = sandbox.run("apply", "0-org-setup", STUB_OUTPUTS_IN_BUCKET="1", STUB_IAC_EXISTS="1")
    assert result.returncode == 0, result.stderr
    [copy] = sandbox.calls("gcloud storage cp")
    bucket = sandbox.env["OUTPUTS_BUCKET"]
    assert copy == f"gcloud storage cp --recursive gs://{bucket}/providers gs://{bucket}/tfvars {sandbox.config}/"
    link = sandbox.stages / "0-org-setup" / "0-org-setup-providers.tf"
    assert link.is_symlink() and link.resolve() == sandbox.config / "providers" / "0-org-setup-providers.tf"
    assert [c.split()[2] for c in sandbox.calls("terraform")] == ["init", "apply"]  # no first run
    assert sandbox.adopted() == ["none"]


def test_org_setup_refuses_a_first_run_where_the_foundation_already_exists(sandbox):
    """The IaC project exists, yet neither local state nor readable outputs: a first apply would start over."""
    result = sandbox.run("apply", "0-org-setup", STUB_IAC_EXISTS="1", STUB_PARENT=ORG_ID)
    assert result.returncode != 0
    assert f"project {IAC_PROJECT} exists" in result.stderr and "check that you can read that bucket" in result.stderr
    assert sandbox.calls("terraform") == []


def test_org_setup_retries_a_failed_first_run_from_its_local_state(sandbox):
    """The failed first apply created the IaC project; its local state says it is still the first run."""
    (sandbox.stages / "0-org-setup" / "terraform.tfstate").write_text('{"version": 4}')
    result = sandbox.run("apply", "0-org-setup", STUB_WRITE_PROVIDERS="1", STUB_IAC_EXISTS="1", STUB_PARENT=ORG_ID)
    assert result.returncode == 0, result.stderr
    assert sandbox.apply_quota_settings() == [BILL_TO_BOOTSTRAP, "|"]


def test_dangling_provider_link_never_restarts_a_first_run(sandbox):
    sandbox.link_stage0()
    (sandbox.config / "providers" / "0-org-setup-providers.tf").unlink()
    result = sandbox.run("apply", "0-org-setup")
    assert result.returncode != 0
    assert "links to a missing file" in result.stderr
    assert sandbox.calls("terraform") == []


# --- apply 2-networking / 2-project-factory --------------------------------------------------------------

def test_networking_needs_stage_0_outputs(sandbox):
    result = sandbox.run("apply", "2-networking")
    assert result.returncode != 0
    assert "apply 0-org-setup first" in result.stderr
    assert sandbox.calls("terraform") == []


def test_networking_on_a_new_machine_fetches_the_outputs(sandbox):
    result = sandbox.run("apply", "2-networking", STUB_OUTPUTS_IN_BUCKET="1")
    assert result.returncode == 0, result.stderr
    assert (sandbox.stages / "2-networking" / "0-org-setup.auto.tfvars.json").is_symlink()


def test_networking_links_its_inputs_and_applies(sandbox):
    sandbox.write_outputs(
        "providers/2-networking-providers.tf", "tfvars/0-globals.auto.tfvars.json", "tfvars/0-org-setup.auto.tfvars.json"
    )
    result = sandbox.run("apply", "2-networking")
    assert result.returncode == 0, result.stderr

    stage = sandbox.stages / "2-networking"
    linked = sorted(p.name for p in stage.iterdir() if p.is_symlink())
    assert linked == ["0-globals.auto.tfvars.json", "0-org-setup.auto.tfvars.json", "2-networking-providers.tf"]
    apply = sandbox.calls("terraform")[-1]
    assert flag(apply, "-var-file") == str(REPO_ROOT / "foundation" / "tfvars" / "2-networking.tfvars")


def test_project_factory_needs_networking_outputs(sandbox):
    sandbox.write_outputs(
        "providers/2-project-factory-providers.tf",
        "tfvars/0-globals.auto.tfvars.json",
        "tfvars/0-org-setup.auto.tfvars.json",
    )
    result = sandbox.run("apply", "2-project-factory")
    assert result.returncode != 0
    assert "apply 2-networking first" in result.stderr
    assert sandbox.calls("terraform") == []


def test_stages_write_their_outputs_where_the_script_reads_them():
    """FAST's sample comments local_path out for 2-networking, which sends its outputs to the bucket only."""
    networking = yaml.safe_load((REPO_ROOT / "foundation" / "data" / "2-networking" / "defaults.yaml").read_text())
    local_path = DEFAULTS["output_files"]["local_path"]
    assert networking["output_files"].get("local_path") == local_path
    lib = (REPO_ROOT / "foundation" / "scripts" / "lib.sh").read_text()
    assert f'${{HOME}}/{local_path.removeprefix("~/")}}}' in lib


def test_project_factory_links_the_networking_outputs(sandbox):
    sandbox.write_outputs(
        "providers/2-project-factory-providers.tf",
        "tfvars/0-globals.auto.tfvars.json",
        "tfvars/0-org-setup.auto.tfvars.json",
        "tfvars/2-networking.auto.tfvars.json",
    )
    result = sandbox.run("apply", "2-project-factory")
    assert result.returncode == 0, result.stderr
    assert (sandbox.stages / "2-project-factory" / "2-networking.auto.tfvars.json").is_symlink()


def test_dry_run_changes_nothing(sandbox):
    sandbox.write_outputs(
        "providers/2-networking-providers.tf", "tfvars/0-globals.auto.tfvars.json", "tfvars/0-org-setup.auto.tfvars.json"
    )
    result = sandbox.run("apply", "2-networking", "--dry-run")
    assert result.returncode == 0, result.stderr
    assert sandbox.calls("terraform") == []
    assert not any(p.is_symlink() for p in (sandbox.stages / "2-networking").iterdir())
    printed = [line for line in result.stdout.splitlines() if line.startswith("+ ")]
    assert [line.split()[1] for line in printed] == ["ln", "ln", "ln", "terraform", "terraform"]


def test_rejects_unknown_stages(sandbox):
    result = sandbox.run("apply", "1-vpcsc")
    assert result.returncode != 0
    assert "unknown stage" in result.stderr


# --- cleanup ---------------------------------------------------------------------------------------------

def test_cleanup_keeps_the_project_until_the_state_has_moved(sandbox):
    result = sandbox.run("cleanup", STUB_PARENT=ORG_ID)
    assert result.returncode != 0
    assert "local state" in result.stderr
    assert sandbox.mutating_calls() == []


def test_cleanup_leaves_a_deleted_project_alone(sandbox):
    sandbox.link_stage0()
    result = sandbox.run("cleanup", STUB_PARENT=ORG_ID, STUB_STATE="DELETE_REQUESTED")
    assert result.returncode == 0, result.stderr
    assert "already gone" in result.stdout and not sandbox.calls("gcloud projects delete")


def test_cleanup_points_gcloud_at_fast_and_deletes_the_project(sandbox):
    sandbox.link_stage0()
    result = sandbox.run("cleanup", STUB_PARENT=ORG_ID)
    assert result.returncode == 0, result.stderr
    iac_project = f"{PREFIX}-prod-iac-core-0"
    assert sandbox.mutating_calls() == [
        f"gcloud config set project {iac_project}",
        f"gcloud auth application-default set-quota-project {iac_project}",
        f"gcloud billing projects unlink {BOOTSTRAP_PROJECT}",
        f"gcloud projects delete {BOOTSTRAP_PROJECT}",
    ]


# --- all ------------------------------------------------------------------------------------------------

def applied_stages(sandbox: Sandbox) -> list[str]:
    return [Path(flag(c, "-chdir")).name for c in sandbox.calls("terraform") if c.split()[2] == "apply"]


def test_all_builds_a_new_foundation_step_by_step(sandbox):
    result = sandbox.run("all", STUB_WRITE_PROVIDERS="1", STUB_PARENT=ORG_ID)
    assert result.returncode == 0, result.stderr
    assert sandbox.calls(f"gcloud billing projects link {BOOTSTRAP_PROJECT}")  # bootstrap-project ran
    assert applied_stages(sandbox) == ["0-org-setup"] * 3 + ["2-networking", "2-project-factory"]
    assert len(sandbox.calls(f"gcloud projects delete {BOOTSTRAP_PROJECT}")) == 1
    assert "Next:" not in result.stdout


def test_all_reapplies_an_existing_foundation_without_its_first_steps(sandbox):
    sandbox.link_stage0()
    sandbox.write_outputs(*OUTPUT_FILES)
    result = sandbox.run("all", STUB_IAC_EXISTS="1")  # the temporary project is gone
    assert result.returncode == 0, result.stderr
    assert not sandbox.calls("gcloud projects create")
    assert applied_stages(sandbox) == ["0-org-setup", "2-networking", "2-project-factory"]
    assert not sandbox.calls("gcloud projects delete")


def test_all_leaves_a_deleted_temporary_project_alone(sandbox):
    """A deleted project stays DELETE_REQUESTED, and readable, for 30 days."""
    sandbox.link_stage0()
    sandbox.write_outputs(*OUTPUT_FILES)
    result = sandbox.run("all", STUB_PARENT=ORG_ID, STUB_STATE="DELETE_REQUESTED")
    assert result.returncode == 0, result.stderr
    assert not sandbox.calls("gcloud projects delete")


def test_all_stops_at_the_first_failed_stage(sandbox):
    sandbox.link_stage0()
    sandbox.write_outputs(*OUTPUT_FILES)
    result = sandbox.run("all", STUB_APPLY_EXIT="1")
    assert result.returncode != 0
    assert applied_stages(sandbox) == ["0-org-setup"]


# --- data the script relies on ---------------------------------------------------------------------------

def test_fast_writes_provider_files_for_every_stage_the_script_runs():
    providers = DEFAULTS["output_files"]["providers"]
    assert {"0-org-setup", "2-networking", "2-project-factory"} <= set(providers)
