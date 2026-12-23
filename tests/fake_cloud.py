"""A fake of gcloud, gh, curl, git and the scripts bootstrap.sh runs, for tests/test_lifecycle_scripts.py.

Each command is a shim that runs `python3 fake_cloud.py <program> <args>`. The fake answers from a JSON world
(FAKE_WORLD) and changes it as the real services would: a deleted Gateway lingers for a few polls before GKE
removes it, a successful destroy removes the cluster, a deleted Service takes its endpoint groups along.
Every call is appended to FAKE_LOG as one line: the program and its arguments (for curl: method and URL; for
git: without -C <root>, and not the `rev-parse --show-toplevel` of every script's start).

The cluster of the world is cluster `cluster` in project `project`; `other_clusters` maps further projects to
a cluster that runs there. The organization's projects, folders, log sinks and shared network, the org IAM
grants and the GitHub variables and deploy keys are there for teardown.sh --all.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

WORLD = Path(os.environ["FAKE_WORLD"])
LOG = Path(os.environ["FAKE_LOG"])


def log(line: str) -> None:
    with LOG.open("a") as f:
        f.write(line + "\n")


def flag(args: list[str], name: str) -> str | None:
    for arg in args:
        if arg.startswith(f"{name}="):
            return arg.split("=", 1)[1]
    return None


def broken(w: dict[str, Any], listing: str) -> bool:
    """Whether a listing fails: FAKE "breaks" names one that fails once something it lists was deleted."""
    return w.get("breaks") == listing and w.get(f"deleted_{listing}", False)


# --- gcloud ----------------------------------------------------------------------------------------------

def error(message: str) -> int:
    print(f"ERROR: (gcloud) {message}", file=sys.stderr)
    return 1


def project_in(w: dict[str, Any], args: list[str]) -> str:
    return flag(args, "--project") or w["project"]


def active_projects(w: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {pid: p for pid, p in w.get("projects", {}).items() if p["state"] == "ACTIVE"}


def organization(w: dict[str, Any], args: list[str]) -> int:
    """Projects, folders, log sinks, the shared network and org IAM: what teardown.sh --all deletes."""
    command = " ".join(args)
    projects = w.setdefault("projects", {})
    folders = w.setdefault("folders", [])
    if command.startswith("projects describe"):
        project = projects.get(args[2])
        if project is None:
            return error("PERMISSION_DENIED")
        print(project["state"])
    elif command.startswith("projects get-ancestors"):
        project = projects.get(args[2])
        if project is None:
            return error("PERMISSION_DENIED")
        print("\n".join([args[2], *project.get("folders", []), project["org"]]))
    elif command.startswith("projects delete"):
        project = projects.get(args[2])
        if project is None or project["state"] != "ACTIVE":
            return error("NOT_FOUND")
        if w.get("shared_vpc", {}).get("host") == args[2]:
            return error("FAILED_PRECONDITION: a lien prevents deletion: the project hosts a shared VPC")
        project["state"] = "DELETE_REQUESTED"
        project["listed"] = True
    elif command.startswith("projects list"):
        query = flag(args, "--filter") or ""
        parent = re.search(r"parent\.id=(\S+)", query)
        # Google's listing lags behind deletions: a project just deleted is still listed as active.
        for pid, project in projects.items():
            if project["state"] != "ACTIVE" and not project.get("listed"):
                continue
            if parent is None or (project.get("folders") or [project["org"]])[0] == parent.group(1):
                print(f"{pid}\t{project.get('name', pid)}" if "name" in (flag(args, "--format") or "") else pid)
    elif command.startswith("resource-manager folders list"):
        parent = f"organizations/{flag(args, '--organization')}" if flag(args, "--organization") \
            else f"folders/{flag(args, '--folder')}"
        named = re.fullmatch(r'displayName="(.*)"', flag(args, "--filter") or "")
        for folder in folders:
            if folder["parent"] == parent and (named is None or folder["name"] == named.group(1)):
                print(folder["id"] if "name.basename()" in (flag(args, "--format") or "") else folder["name"])
    elif command.startswith("resource-manager folders delete"):
        held = [f for f in folders if f["parent"] == f"folders/{args[3]}"] or \
            [p for p in active_projects(w).values() if (p.get("folders") or [None])[0] == args[3]]
        if held:
            return error("FAILED_PRECONDITION: the folder is not empty")
        w["folders"] = [f for f in folders if f["id"] != args[3]]
    elif command.startswith("logging sinks list"):
        for sink in w.get("sinks", []):
            print(f"{sink['name']}\t{sink['destination']}")
    elif command.startswith("logging sinks delete"):
        w["sinks"] = [s for s in w.get("sinks", []) if s["name"] != args[3]]
    elif command.startswith("compute shared-vpc list-associated-resources"):
        if w.get("shared_vpc", {}).get("host") == args[3]:
            print("\n".join(w["shared_vpc"]["attached"]))
    elif command.startswith("compute shared-vpc associated-projects remove"):
        w["shared_vpc"]["attached"].remove(args[4])
    elif command.startswith("compute project-info describe"):
        if w.get("shared_vpc", {}).get("host") == flag(args, "--project"):
            print("HOST")
    elif command.startswith("compute shared-vpc disable"):
        if w["shared_vpc"]["attached"]:
            return error("FAILED_PRECONDITION: the host still has service projects")
        w["shared_vpc"] = {}
    elif command.startswith("organizations add-iam-policy-binding"):
        w.setdefault("org_grants", []).append([flag(args, "--member"), flag(args, "--role")])
    elif command == "config unset project":
        pass
    else:
        return error(f"the fake does not know: {command}")
    return 0


def gcloud(w: dict[str, Any], args: list[str]) -> int:
    command = " ".join(args)
    if command == "config get-value account":
        print(w["account"])
    elif command == "auth print-access-token":
        print("token")
    elif command.startswith("container clusters list"):
        if w.get("breaks") == "clusters":
            return error("UNAVAILABLE")
        project = project_in(w, args)
        if project == w["project"] and w["cluster_exists"]:
            print(w["cluster"])
        elif project in w.get("other_clusters", {}):
            print(w["other_clusters"][project])
    elif command.startswith("container clusters describe"):
        project = project_in(w, args)
        if not (project == w["project"] and w["cluster_exists"]) and project not in w.get("other_clusters", {}):
            print("ERROR: (gcloud.container.clusters.describe) NOT_FOUND", file=sys.stderr)
            return 1
        print(w["endpoint"])
    elif command.startswith("container clusters delete"):
        if not w["cluster_exists"] or project_in(w, args) != w["project"]:
            return error("NOT_FOUND")
        w["cluster_exists"] = False
    elif command.startswith(("projects ", "resource-manager ", "logging ", "compute shared-vpc",
                             "compute project-info", "organizations ", "config unset")):
        return organization(w, args)
    elif command.startswith("compute machine-types describe"):
        print(w["vcpus"])
    elif command.startswith("compute regions describe"):
        print(json.dumps({"quotas": [{"metric": m, "limit": v, "usage": 0} for m, v in w["quotas"].items()]}))
    elif command.startswith("compute network-endpoint-groups list"):
        if broken(w, "negs"):
            print("ERROR: (gcloud.compute.network-endpoint-groups.list) Internal error", file=sys.stderr)
            return 1
        uid = flag(args, "--filter").removeprefix("description~")
        for neg in w["negs"]:
            if neg["uid"] == uid:
                print(f"{neg['name']}\t{neg['zone']}")
    elif command.startswith("compute network-endpoint-groups delete"):
        w["negs"] = [n for n in w["negs"] if not (n["name"] == args[3] and n["zone"] == flag(args, "--zone"))]
    elif command.startswith("compute disks list"):
        query = flag(args, "--filter")
        for disk in w["disks"]:
            labels_match = f"goog-k8s-cluster-name={disk['cluster']}" in query
            if labels_match and (disk["volume"] or "created-for/pv/name" not in query):
                print(f"{disk['name']}\t{disk['zone']}\t")
    elif command.startswith("compute disks delete"):
        w["disks"] = [d for d in w["disks"] if d["name"] != args[3]]
    return 0


# --- gh --------------------------------------------------------------------------------------------------

def gh(w: dict[str, Any], args: list[str]) -> int:
    command = " ".join(args)
    if command.startswith("auth status"):
        return 0 if w["gh_signed_in"] else 1
    if command.startswith("variable list"):
        print("\n".join(w.get("variables", [])))
        return 0
    if command.startswith("variable delete"):
        w["variables"].remove(args[2])
        return 0
    if command.startswith("repo deploy-key list"):
        print("\n".join(f"{k['id']} {k['title']}" for k in w.get("deploy_keys", [])))
        return 0
    if command.startswith("repo deploy-key delete"):
        # gh 2.108 deletes without asking, and knows no other flag than --repo.
        unknown = [a for a in args[4:] if a.startswith("-") and a not in ("--repo", "-R")]
        if unknown:
            print(f"unknown flag: {unknown[0]}", file=sys.stderr)
            return 1
        w["deploy_keys"] = [k for k in w["deploy_keys"] if str(k["id"]) != args[3]]
        return 0
    if command.startswith("workflow run"):
        workflow = args[2]
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        run = {"databaseId": 1000 + len(w["runs"]), "createdAt": now, "workflow": workflow,
               "outcome": w["workflows"].get(workflow, "success")}
        w["runs"].append(run)
        if run["outcome"] == "success":
            if workflow == "terraform-destroy.yml":
                w["cluster_exists"] = False
            if workflow == "terraform-deploy.yml":
                w["cluster_exists"] = True
        return 0
    if command.startswith("run list"):
        workflow = args[args.index("--workflow") + 1]
        runs = [{"databaseId": r["databaseId"], "createdAt": r["createdAt"]} for r in w["runs"]
                if r["workflow"] == workflow]
        print(json.dumps(runs[::-1]))
        return 0
    if command.startswith("run watch"):
        run = next(r for r in w["runs"] if str(r["databaseId"]) == args[2])
        return 0 if run["outcome"] == "success" else 1
    return 0


# --- git -------------------------------------------------------------------------------------------------

def git(w: dict[str, Any], args: list[str]) -> int:
    if args[:2] == ["rev-parse", "--show-toplevel"]:
        print(os.environ["FAKE_ROOT"])
        return 0
    if args[0] == "-C":
        args = args[2:]
    if args[0] == "--no-pager":
        args = args[1:]
    log(" ".join(["git", *args]))
    g = w["git"]
    command = " ".join(args)
    if command == "branch --show-current":
        print(g["branch"])
    elif command.startswith("fetch"):
        pass
    elif command == "rev-list --count HEAD..origin/main":
        print(g["behind"])
    elif command == "rev-list --count origin/main..HEAD":
        print(g["ahead"])
    elif command.startswith("status --porcelain --"):
        paths = args[3:]
        print(g["config_changes"] if "config.toml" in paths else g["other_changes"], end="")
    elif command == "remote get-url origin":
        print(g["origin"])
    elif command.startswith("commit"):
        g["ahead"] += 1
        g["config_changes"] = ""
    elif command.startswith("push"):
        g["ahead"] = 0
    return 0


# --- curl: the cluster's API, Backup for GKE and the edge -------------------------------------------------

def kubernetes(w: dict[str, Any], method: str, path: str) -> tuple[int, Any]:
    if method in w.get("kube_refuses", []):
        return 403, {"message": "forbidden"}
    argocd = "/apis/apps/v1/namespaces/argocd/"
    if path == "/apis/argoproj.io/v1alpha1/namespaces/argocd/applications":
        w["app_polls"] += 1
        ready = w["app_polls"] > w["apps_ready_after"]
        health = "Healthy" if ready else "Progressing"
        return 200, {"items": [{"metadata": {"name": f"app-{i}"},
                                "status": {"sync": {"status": "Synced"}, "health": {"status": health}}}
                               for i in range(w["apps"])]}
    if path.startswith(argocd):
        controller = path.removeprefix(argocd).removesuffix("/scale")
        if method == "PATCH":
            w["controllers"][controller] = 0
            return 200, {}
        return 200, {"status": {"replicas": w["controllers"][controller]}}
    if path == "/apis/gateway.networking.k8s.io/v1/gateways":
        if broken(w, "gateways"):
            return 500, {"message": "etcd timeout"}
        for gateway in w["gateways"]:
            if gateway.get("deleting"):
                gateway["linger"] -= 1
        w["gateways"] = [g for g in w["gateways"] if not g.get("deleting") or g["linger"] >= 0]
        return 200, {"items": [{"metadata": {"namespace": g["namespace"], "name": g["name"]},
                                "spec": {"gatewayClassName": g["class"]}} for g in w["gateways"]]}
    if match := re.fullmatch(r"/apis/gateway.networking.k8s.io/v1/namespaces/([^/]+)/gateways/([^/]+)", path):
        for gateway in w["gateways"]:
            if (gateway["namespace"], gateway["name"]) == match.groups():
                gateway["deleting"] = True
                w["deleted_gateways"] = True
        return 200, {}
    if path == "/api/v1/namespaces/kube-system":
        return 200, {"metadata": {"uid": w["uid"]}}
    if path == "/api/v1/services":
        return 200, {"items": [{"metadata": {"namespace": s["namespace"], "name": s["name"],
                                             **({"annotations": {"cloud.google.com/neg": "{}"}} if s["neg"] else {})}}
                               for s in w["services"]]}
    if match := re.fullmatch(r"/api/v1/namespaces/([^/]+)/services/([^/]+)", path):
        service = "/".join(match.groups())
        w["services"] = [s for s in w["services"] if f"{s['namespace']}/{s['name']}" != service]
        w["deleted_negs"] = True
        if w["neg_controller_works"]:
            w["negs"] = [n for n in w["negs"] if n["service"] != service]
        return 200, {}
    return 404, {}


def backup_for_gke(w: dict[str, Any], method: str, path: str) -> tuple[int, Any]:
    if not w["backup_plan"]:
        return 404, {}
    if method == "GET":
        if broken(w, "backups"):
            return 503, {"error": "unavailable"}
        return 200, {"backups": [{"name": b, "state": "SUCCEEDED"} for b in w["backups"]]} if w["backups"] else {}
    name = path.removeprefix("/v1/").split("?")[0]
    w["backups"] = [b for b in w["backups"] if b != name]
    w["deleted_backups"] = True
    return 200, {}


def curl(w: dict[str, Any], args: list[str]) -> int:
    method, write_out, body_to_null, url = "GET", "", False, ""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("--max-time", "--header", "--data"):
            if arg == "--header" and args[i + 1] == "@-":
                sys.stdin.read()
            i += 2
            continue
        if arg == "--request":
            method = args[i + 1]
            i += 2
            continue
        if arg == "--write-out":
            write_out = args[i + 1]
            i += 2
            continue
        if arg == "--output":
            body_to_null = args[i + 1] == "/dev/null"
            i += 2
            continue
        if not arg.startswith("--"):
            url = arg
        i += 1
    log(f"curl {method} {url}")
    host, _, path = url.removeprefix("https://").partition("/")
    path = "/" + path
    redirect = ""
    if host == w["endpoint"]:
        status, body = kubernetes(w, method, path.split("?")[0])
    elif host == "gkebackup.googleapis.com":
        status, body = backup_for_gke(w, method, path)
    elif host in w["domains"]:
        w["edge_polls"] += 1
        if w["edge_polls"] <= w["edge_ready_after"]:
            print("curl: (60) SSL certificate problem", file=sys.stderr)
            return 60
        status, body = 404, {}
    elif host.removeprefix("argocd.") in w["domains"]:
        status, body, redirect = 302, {}, "https://accounts.google.com/o/oauth2/v2/auth?client_id=x"
    else:
        print(f"curl: (6) Could not resolve host: {host}", file=sys.stderr)
        return 6
    if not body_to_null:
        print(json.dumps(body), end="")
    out = write_out.replace("\\n", "\n").replace("%{http_code}", str(status)).replace("%{redirect_url}", redirect)
    print(out, end="")
    return 0


# --- the scripts bootstrap.sh runs -----------------------------------------------------------------------

def script(w: dict[str, Any], name: str, args: list[str]) -> int:
    codes = w["scripts"].get(name, [0])
    calls = w.setdefault("script_calls", {})
    n = calls.get(name, 0)
    calls[name] = n + 1
    return codes[min(n, len(codes) - 1)]


def main() -> int:
    program, args = sys.argv[1], sys.argv[2:]
    w = json.loads(WORLD.read_text())
    if program not in ("curl", "git"):  # they log what they understood
        log(" ".join([program, *args]))
    handlers = {"gcloud": gcloud, "gh": gh, "git": git, "curl": curl}
    try:
        if program in handlers:
            return handlers[program](w, args)
        if program == "dig":
            return 0
        return script(w, program, args)
    finally:
        WORLD.write_text(json.dumps(w))


if __name__ == "__main__":
    sys.exit(main())
