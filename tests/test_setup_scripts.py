"""foundation/scripts/setup-dns.sh, setup-github.sh and argocd-password.sh, run against stub gcloud, gh, dig
and curl binaries.

The setup scripts change live services (public DNS, a GitHub repository, Secret Manager), so what they create,
what they refuse and what they leave alone on a second run is tested offline. argocd-password.sh reads a
Secret from the cluster, so how it handles the credentials and each failure is tested the same way.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from conftest import REPO_ROOT

DOMAIN = "infra.globex.example"  # edge.domain: each cluster is served at <key>.infra.globex.example
PROJECT = "globex-prod-gke-0"
NETWORK_PROJECT = "globex-prod-net-spoke-0"  # the platform's DNS zone is there, made by FAST's 2-networking
REPOSITORY = "globex-inc/gke-platform"
PROVIDER = "projects/1/locations/global/workloadIdentityPools/default/providers/github-default"
KEY_TITLE = f"argocd ({PROJECT})"
SECRET = f"projects/{PROJECT}/secrets/argocd-repo-credentials"
NAME_SERVERS = ["ns-cloud-a1.googledomains.com.", "ns-cloud-a2.googledomains.com."]
ENDPOINT = "gke-0123456789abcdef.us-central1.gke.goog"
ADMIN_SECRET_URL = f"https://{ENDPOINT}/api/v1/namespaces/argocd/secrets/argocd-initial-admin-secret"


def admin_secret(password: str) -> str:
    """The argocd-initial-admin-secret Secret as the Kubernetes API returns it."""
    return json.dumps({"data": {"password": base64.b64encode(password.encode()).decode()}})


STUBS = {
    "gcloud": r"""#!/usr/bin/env bash
echo "gcloud $*" >> "${STATE}/calls"
case "$*" in
  "config get-value account") echo "${STUB_ACCOUNT}" ;;
  "auth print-access-token") echo token ;;
  "container clusters describe "*) [[ -z "${STUB_NO_CLUSTER:-}" ]] && echo "${STUB_ENDPOINT}" ;;
  "dns managed-zones describe "*nameServers*) printf '%s\n' ${STUB_NAME_SERVERS} ;;
  "dns managed-zones describe "*) cat "${STATE}/zone" 2>/dev/null ;;
  "iam workload-identity-pools "*) [[ -z "${STUB_NO_PROVIDER:-}" ]] && echo "${STUB_PROVIDER}" ;;
  "secrets describe "*) [[ -f "${STATE}/secret" ]] ;;
  "secrets create "*) touch "${STATE}/secret" ;;
  "secrets versions list "*) [[ ! -f "${STATE}/version" ]] || echo 1 ;;
  "secrets versions add "*) [[ -z "${STUB_SECRET_FAILS:-}" ]] && cat > "${STATE}/version" ;;
esac
""",
    "gh": r"""#!/usr/bin/env bash
echo "gh $*" >> "${STATE}/calls"
case "$*" in
  "repo view "*) echo "${STUB_PRIVATE}" ;;
  "repo deploy-key list "*) cat "${STATE}/deploy-key-title" 2>/dev/null || true ;;
  "repo deploy-key add "*) cp "$4" "${STATE}/deploy-key.pub"; echo "${@: -1}" > "${STATE}/deploy-key-title" ;;
  "variable list "*) printf '%s\n' ${STUB_VARIABLES:-} ;;
esac
""",
    "curl": r"""#!/usr/bin/env bash
echo "curl $*" >> "${STATE}/calls"
cat > "${STATE}/curl-stdin"
[[ -z "${STUB_CURL_FAILS:-}" ]] || { echo "curl: (28) Connection timed out" >&2; exit 28; }
printf '%s\n%s' "${STUB_BODY}" "${STUB_STATUS:-200}"
""",
    "dig": r"""#!/usr/bin/env bash
case "$*" in
  "+short CAA ${STUB_CAA_AT:-none}") echo "${STUB_CAA}" ;;
  "+short NS globex.example.") echo "dns1.parent.example." ;;
  "+noall +answer +authority NS infra.globex.example. @dns1.parent.example.")
    # STUB_DELEGATED_FROM_QUERY: the delegation appears at that query, as if added at the registrar meanwhile.
    queries=$(( $(cat "${STATE}/ns-queries" 2>/dev/null || echo 0) + 1 )); echo "${queries}" > "${STATE}/ns-queries"
    delegated="${STUB_DELEGATED:-}"
    (( queries >= ${STUB_DELEGATED_FROM_QUERY:-1} )) || delegated=""
    for ns in ${delegated}; do echo "infra.globex.example. 1800 IN NS ${ns}"; done
    [[ -n "${delegated}" ]] || echo "globex.example. 3601 IN SOA dns1.parent.example. x. 1 2 3 4 5" ;;
esac
""",
}


@dataclass
class Sandbox:
    root: Path
    state: Path
    env: dict[str, str]

    def run(self, script: str, *args: str, **stub_env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(self.root / "foundation" / "scripts" / script), *args],
                              cwd=self.root, env={**self.env, **stub_env},
                              capture_output=True, text=True, timeout=30)

    def calls(self, *prefixes: str) -> list[str]:
        log = self.state / "calls"
        return [c for c in log.read_text().splitlines() if c.startswith(prefixes)] if log.exists() else []

    def changes(self) -> list[str]:
        return self.calls("gcloud dns managed-zones create", "gcloud secrets create", "gcloud secrets versions add",
                          "gh repo deploy-key add", "gh variable set", "gh variable delete")

    def variables(self) -> dict[str, str]:
        words = [c.split() for c in self.calls("gh variable set")]
        assert all(w[4:6] == ["--repo", REPOSITORY] for w in words)
        return {w[3]: w[7] for w in words}


@pytest.fixture
def sandbox(configured_repo: Path, tmp_path: Path) -> Sandbox:
    bin_dir, state, tmp = tmp_path / "bin", tmp_path / "state", tmp_path / "tmp"
    for path in (bin_dir, state, tmp):
        path.mkdir()
    for name, body in STUBS.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    (state / "zone").write_text(f"{DOMAIN}.\tpublic\n")  # fast.sh apply 2-networking made it
    return Sandbox(configured_repo, state, {
        **{k: v for k, v in os.environ.items() if k != "PLATFORM_CONFIG"},
        "PATH": f"{bin_dir}:{os.environ['PATH']}", "STATE": str(state), "TMPDIR": str(tmp),
        "STUB_ACCOUNT": "admin@globex.example", "STUB_NAME_SERVERS": " ".join(NAME_SERVERS),
        "STUB_PROVIDER": PROVIDER, "STUB_PRIVATE": "true",
        "STUB_ENDPOINT": ENDPOINT, "STUB_BODY": admin_secret("generated password"),
    })


@pytest.mark.parametrize("script", ["setup-dns.sh", "setup-github.sh", "argocd-password.sh"])
def test_refuses_an_account_outside_the_domain(sandbox, script):
    result = sandbox.run(script, STUB_ACCOUNT="someone@gmail.com")
    assert result.returncode != 0 and "not a globex.example user" in result.stderr
    assert sandbox.changes() == []


def test_dry_run_changes_nothing(sandbox):
    result = sandbox.run("setup-github.sh", "--dry-run", STUB_VARIABLES="ARGOCD_REPOSITORY_CREDENTIALS_SECRET")
    assert result.returncode == 0, result.stderr
    assert "+ " in result.stdout
    assert sandbox.changes() == []


# --- setup-dns.sh ----------------------------------------------------------------------------------------

def test_dns_prints_the_delegation_of_the_foundations_zone(sandbox):
    result = sandbox.run("setup-dns.sh")
    assert result.returncode == 3 and result.stderr == ""  # not delegated yet
    assert sandbox.changes() == []  # the zone is the foundation's: this script only checks
    assert sandbox.calls(f"gcloud dns managed-zones describe platform-edge --project={NETWORK_PROJECT}")
    for server in NAME_SERVERS:
        assert f"type NS   host infra   value {server}" in result.stdout


def test_dns_needs_the_zone_the_foundation_makes(sandbox):
    (sandbox.state / "zone").unlink()
    result = sandbox.run("setup-dns.sh")
    assert result.returncode == 1
    assert f"zone platform-edge not found in {NETWORK_PROJECT}" in result.stderr
    assert "fast.sh apply 2-networking first" in result.stderr


def test_dns_is_ready_once_delegated(sandbox):
    result = sandbox.run("setup-dns.sh", STUB_DELEGATED=" ".join(reversed(NAME_SERVERS)))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "DNS is ready" in result.stdout
    assert sandbox.changes() == []


def test_dns_reports_a_partial_delegation(sandbox):
    result = sandbox.run("setup-dns.sh", STUB_DELEGATED=NAME_SERVERS[0])
    assert result.returncode == 3
    assert "only in part" in result.stdout


def test_dns_waits_for_the_delegation_when_asked(sandbox):
    result = sandbox.run("setup-dns.sh", "--wait", STUB_DELEGATED=" ".join(NAME_SERVERS),
                         STUB_DELEGATED_FROM_QUERY="3", SETUP_DNS_POLL_SECONDS="0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Waiting for them" in result.stdout and "DNS is ready" in result.stdout
    assert (sandbox.state / "ns-queries").read_text().strip() == "3"


@pytest.mark.parametrize("args", [["--wait", "--wait"], ["--dry-run"], ["--other"]])
def test_dns_refuses_unknown_or_combined_options(sandbox, args):
    result = sandbox.run("setup-dns.sh", *args)
    assert result.returncode == 2 and "Usage:" in result.stderr
    assert sandbox.changes() == []


@pytest.mark.parametrize("zone", ["other.example.\tpublic", f"{DOMAIN}.\tprivate"])
def test_dns_refuses_an_unsuitable_zone(sandbox, zone):
    (sandbox.state / "zone").write_text(zone + "\n")
    result = sandbox.run("setup-dns.sh")
    assert result.returncode != 0 and "is not a public zone for" in result.stderr


@pytest.mark.parametrize("caa, allowed", [('0 issue "letsencrypt.org"', False), ('0 issue "pki.goog"', True)])
def test_dns_checks_inherited_caa_records(sandbox, caa, allowed):
    result = sandbox.run("setup-dns.sh", STUB_CAA_AT="globex.example", STUB_CAA=caa,
                         STUB_DELEGATED=" ".join(NAME_SERVERS))
    assert (result.returncode == 0) == allowed
    assert ("do not allow pki.goog" in result.stderr) != allowed


# --- setup-github.sh -------------------------------------------------------------------------------------

def test_github_stores_a_matching_deploy_key_and_sets_the_variables(sandbox, tmp_path):
    result = sandbox.run("setup-github.sh")
    assert result.returncode == 0, result.stderr

    fields = json.loads((sandbox.state / "version").read_text())
    assert list(fields) == ["sshPrivateKey"]
    private = tmp_path / "private"
    private.write_text(fields["sshPrivateKey"])
    private.chmod(0o600)
    derived = subprocess.run(["ssh-keygen", "-y", "-f", private], capture_output=True, text=True, check=True).stdout
    assert derived.split()[:2] == (sandbox.state / "deploy-key.pub").read_text().split()[:2]

    assert (sandbox.state / "deploy-key-title").read_text().strip() == KEY_TITLE
    assert "--allow-write" not in " ".join(sandbox.calls("gh repo deploy-key add"))
    assert not list((tmp_path / "tmp").rglob("key*")), "the private key was left on disk"
    account = "iac-gke-cicd-{}@globex-prod-iac-core-0.iam.gserviceaccount.com"
    assert sandbox.calls("gcloud secrets versions add") == [
        f"gcloud secrets versions add argocd-repo-credentials --project={PROJECT} --data-file=-"
    ]
    assert sandbox.variables() == {
        "GCP_PLAN_SERVICE_ACCOUNT": account.format("ro"),
        "GCP_APPLY_SERVICE_ACCOUNT": account.format("rw"),
        "GCP_APPLY_ON_MERGE": "false",
        "GCP_WORKLOAD_IDENTITY_PROVIDER": PROVIDER,
    }
    assert list(sandbox.variables())[-1] == "GCP_WORKLOAD_IDENTITY_PROVIDER"  # what switches the workflow on


def test_github_removes_the_variable_layer_3_no_longer_reads(sandbox):
    """Each cluster's layer 3 reads its secret from its layer 2 now, not from one repository variable."""
    result = sandbox.run("setup-github.sh", STUB_VARIABLES="GCP_APPLY_ON_MERGE ARGOCD_REPOSITORY_CREDENTIALS_SECRET")
    assert result.returncode == 0, result.stderr
    assert sandbox.calls("gh variable delete") == [
        f"gh variable delete ARGOCD_REPOSITORY_CREDENTIALS_SECRET --repo {REPOSITORY}"
    ]


def test_github_keeps_an_existing_deploy_key(sandbox):
    assert sandbox.run("setup-github.sh").returncode == 0
    before = (sandbox.state / "version").read_text()
    result = sandbox.run("setup-github.sh")
    assert result.returncode == 0 and "already has a deploy key" in result.stdout
    assert (sandbox.state / "version").read_text() == before
    assert len(sandbox.calls("gh repo deploy-key add")) == 1


def test_github_adds_no_deploy_key_when_the_secret_cannot_be_stored(sandbox, tmp_path):
    result = sandbox.run("setup-github.sh", STUB_SECRET_FAILS="1")
    assert result.returncode != 0
    assert sandbox.calls("gh repo deploy-key add", "gh variable set") == []
    assert not list((tmp_path / "tmp").rglob("key*"))


def test_github_refuses_a_deploy_key_without_its_secret(sandbox):
    (sandbox.state / "deploy-key-title").write_text(KEY_TITLE + "\n")
    result = sandbox.run("setup-github.sh")
    assert result.returncode != 0 and "delete the key" in result.stderr
    assert sandbox.changes() == []


def test_github_refuses_a_visibility_that_differs_from_the_config(sandbox):
    """Argo CD's clone address and credentials both depend on it."""
    result = sandbox.run("setup-github.sh", STUB_PRIVATE="false")
    assert result.returncode != 0 and "github.private = true" in result.stderr
    assert sandbox.changes() == []


@pytest.mark.parametrize("stub, message", [
    ({"STUB_PRIVATE": "no-admin"}, "does not administer"), ({"STUB_NO_PROVIDER": "1"}, "apply 0-org-setup first"),
])
def test_github_refuses_before_changing_anything(sandbox, stub, message):
    result = sandbox.run("setup-github.sh", **stub)
    assert result.returncode != 0 and message in result.stderr
    assert sandbox.changes() == []


# --- the workflow the variables switch on ----------------------------------------------------------------

def test_merges_do_not_apply_unless_opted_in():
    """A private repository on GitHub's Free plan has no approvals, so a merge alone must not build a cluster."""
    workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "terraform-deploy.yml").read_text())
    condition = " ".join(workflow["jobs"]["apply"]["if"].split())
    assert condition == (
        "github.ref == 'refs/heads/main' && vars.GCP_WORKLOAD_IDENTITY_PROVIDER != '' && "
        "(github.event_name == 'workflow_dispatch' || "
        "(github.event_name == 'push' && vars.GCP_APPLY_ON_MERGE == 'true'))"
    )


# --- argocd-password.sh ----------------------------------------------------------------------------------

def test_password_is_read_from_the_cluster_without_exposing_the_token(sandbox):
    result = sandbox.run("argocd-password.sh", STUB_BODY=admin_secret("pa$$ word"))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "pa$$ word"
    assert sandbox.calls("gcloud container") == [
        f"gcloud container clusters describe gke-prod --project={PROJECT} --region=us-central1 "
        "--format=value(controlPlaneEndpointsConfig.dnsEndpointConfig.endpoint)"
    ]
    [request] = sandbox.calls("curl")
    assert request.endswith(ADMIN_SECRET_URL)
    assert "Bearer" not in request  # the token is on stdin, out of the process list
    assert (sandbox.state / "curl-stdin").read_text() == "Authorization: Bearer token\n"


@pytest.mark.parametrize("stub, message", [
    ({"STUB_STATUS": "404"}, "Argo CD is not installed yet"),
    ({"STUB_STATUS": "403"}, "admin@globex.example may not read Secrets in the argocd namespace (HTTP 403)"),
    ({"STUB_STATUS": "500"}, "answered HTTP 500"),
    ({"STUB_CURL_FAILS": "1"}, f"cannot reach cluster gke-prod at {ENDPOINT}"),
    ({"STUB_NO_CLUSTER": "1"}, "cannot read cluster gke-prod in globex-prod-gke-0"),
    ({"STUB_ENDPOINT": ""}, "cluster gke-prod has no DNS endpoint"),
    ({"STUB_BODY": "{}"}, "has no readable password"),
])
def test_password_explains_why_it_cannot_be_read(sandbox, stub, message):
    result = sandbox.run("argocd-password.sh", **stub)
    assert result.returncode == 1 and message in result.stderr, result.stderr
    assert result.stdout == ""


def test_password_reads_the_named_cluster(sandbox):
    result = sandbox.run("argocd-password.sh", "--cluster", "prod")
    assert result.returncode == 0, result.stderr
    assert f"https://argocd.prod.{DOMAIN}" in result.stdout


def test_password_refuses_a_cluster_config_toml_lacks(sandbox):
    result = sandbox.run("argocd-password.sh", "--cluster", "nope")
    assert result.returncode == 1 and "config.toml has no cluster 'nope'; its clusters are: prod" in result.stderr
    assert sandbox.calls("curl") == []


@pytest.mark.parametrize("args", [["--namespace=other"], ["--cluster"], ["--cluster", ""], ["prod"]])
def test_password_takes_only_a_cluster(sandbox, args):
    result = sandbox.run("argocd-password.sh", *args)
    assert result.returncode == 2 and "Usage: foundation/scripts/argocd-password.sh" in result.stderr
    assert sandbox.calls("curl") == []
