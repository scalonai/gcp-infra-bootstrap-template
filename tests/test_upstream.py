"""Checks on the fully rendered upstream charts (run `ci/render.py --upstream` first; skipped otherwise).

These catch what only shows up once the pinned charts are combined with this repository's values:
images that bypass Artifact Registry (and would be blocked by Binary Authorization and Kyverno),
workloads that Pod Security Admission would reject, and GKE-specific chart quirks.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from conftest import RENDER_DIR, render

pytestmark = pytest.mark.upstream

COMBINATIONS = [c.name for c in render.load_matrix()[1] if not c.expect_failure]
WORKLOAD_KINDS = {"Pod", "Deployment", "DaemonSet", "StatefulSet", "ReplicaSet", "Job", "CronJob"}


def rendered(combo: str) -> tuple[list[dict], dict[str, list[dict]]]:
    base = RENDER_DIR / combo
    if not (base / "apps" / "istiod.yaml").is_file():
        pytest.skip(f"upstream renders missing for {combo}: run ci/render.py --upstream")
    platform = list(yaml.load_all((base / "platform.yaml").read_text(), Loader=render.ManifestLoader))
    apps = {
        path.stem: [d for d in yaml.load_all(path.read_text(), Loader=render.ManifestLoader) if d]
        for path in sorted((base / "apps").glob("*.yaml"))
    }
    return [d for d in platform if d], apps


def pod_spec(doc: dict) -> dict | None:
    kind = doc.get("kind")
    if kind not in WORKLOAD_KINDS:
        return None
    if kind == "Pod":
        return doc["spec"]
    if kind == "CronJob":
        return doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    return doc["spec"]["template"]["spec"]


def is_helm_test(doc: dict) -> bool:
    return (doc["metadata"].get("annotations") or {}).get("helm.sh/hook", "").startswith("test")


def containers(spec: dict) -> list[dict]:
    return (spec.get("containers") or []) + (spec.get("initContainers") or [])


@pytest.mark.parametrize("combo", COMBINATIONS)
def test_every_image_comes_from_the_trusted_registries(combo):
    platform, apps = rendered(combo)
    injected = render.load_matrix()[0]
    collector = next(m for m in platform if m["metadata"]["name"] == "otel-collector") if any(
        m["metadata"]["name"] == "otel-collector" for m in platform) else None
    allowed = [injected["registry"]["url"] + "/"]
    if collector:
        source = next(s for s in collector["spec"]["sources"] if "chart" in s)
        allowed.append(source["helm"]["valuesObject"]["image"]["repository"] + ":")
    offenders = []
    for app, docs in apps.items():
        for doc in docs:
            spec = pod_spec(doc)
            if spec is None:
                continue
            for container in containers(spec):
                image = container.get("image", "")
                # "auto" is replaced by istiod's injector with the (rewritten) proxy image.
                if image != "auto" and not image.startswith(tuple(allowed)):
                    offenders.append(f"{app}: {doc['kind']}/{doc['metadata']['name']} {image}")
    assert not offenders, "\n".join(offenders)


def namespace_levels(platform: list[dict]) -> tuple[dict[str, str], dict[str, str]]:
    apps = {m["metadata"]["name"]: m for m in platform if m["kind"] == "Application"}
    namespaces = apps["namespaces"]["spec"]["source"]["helm"]["valuesObject"]["namespaces"]
    destinations = {name: app["spec"]["destination"]["namespace"] for name, app in apps.items()}
    return {n["name"]: n["psa"] for n in namespaces}, destinations


def psa_violations(spec: dict, level: str) -> list[str]:
    """The parts of the baseline and restricted Pod Security profiles that matter for these charts."""
    problems = []
    if level == "privileged":
        return problems
    if spec.get("hostNetwork") or spec.get("hostPID") or spec.get("hostIPC"):
        problems.append("host namespaces")
    if any("hostPath" in volume for volume in spec.get("volumes") or []):
        problems.append("hostPath volume")
    pod_sc = spec.get("securityContext") or {}
    for container in containers(spec):
        sc = container.get("securityContext") or {}
        name = container["name"]
        if sc.get("privileged"):
            problems.append(f"{name}: privileged")
        if level != "restricted":
            continue
        if not sc.get("runAsNonRoot", pod_sc.get("runAsNonRoot")):
            problems.append(f"{name}: runAsNonRoot")
        if sc.get("allowPrivilegeEscalation") is not False:
            problems.append(f"{name}: allowPrivilegeEscalation")
        if "ALL" not in ((sc.get("capabilities") or {}).get("drop") or []):
            problems.append(f"{name}: capabilities.drop ALL")
        seccomp = (sc.get("seccompProfile") or pod_sc.get("seccompProfile") or {}).get("type")
        if seccomp not in ("RuntimeDefault", "Localhost"):
            problems.append(f"{name}: seccompProfile")
    return problems


@pytest.mark.parametrize("combo", COMBINATIONS)
def test_workloads_satisfy_their_namespace_pod_security_level(combo):
    platform, apps = rendered(combo)
    levels, destinations = namespace_levels(platform)
    offenders = []
    for app, docs in apps.items():
        for doc in docs:
            spec = pod_spec(doc)
            if spec is None or is_helm_test(doc):
                continue
            namespace = doc["metadata"].get("namespace") or destinations[app]
            level = levels.get(namespace, "restricted")
            for problem in psa_violations(spec, level):
                offenders.append(f"{app}: {namespace} ({level}) {doc['kind']}/{doc['metadata']['name']}: {problem}")
    assert not offenders, "\n".join(offenders)


# VictoriaMetrics resources the operator builds pods from, and those it does not.
VM_POD_KINDS = {"VMSingle", "VMAgent", "VMAlert", "VMAlertmanager", "VMAuth"}
VM_CONFIG_KINDS = {"VMServiceScrape", "VMPodScrape", "VMNodeScrape", "VMProbe", "VMStaticScrape", "VMScrapeConfig",
                   "VMRule", "VMUser", "VMAlertmanagerConfig"}
# What the operator applies with useStrictSecurity and no securityContext.
VM_STRICT_POD = {"runAsNonRoot": True, "runAsUser": 65534, "runAsGroup": 65534, "fsGroup": 65534,
                 "seccompProfile": {"type": "RuntimeDefault"}}
VM_STRICT_CONTAINER = {"runAsNonRoot": True, "runAsUser": 65534, "runAsGroup": 65534, "privileged": False,
                       "allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                       "capabilities": {"drop": ["ALL"]}}
VM_CONTAINER_FIELDS = {"privileged", "capabilities", "readOnlyRootFilesystem", "allowPrivilegeEscalation", "procMount"}
VM_POD_FIELDS_COPIED_TO_CONTAINERS = {"runAsUser", "runAsGroup", "runAsNonRoot", "appArmorProfile", "seccompProfile"}


def vm_operator_pod(spec: dict) -> dict:
    """The security settings of the pods the VictoriaMetrics operator builds from a resource's spec.

    Mirrors internal/controller/operator/factory/build/security.go (operator v0.76): an explicit securityContext
    replaces the strict-mode defaults instead of adding to them, and every container (the component, its
    config-reloader and init containers) gets its container fields plus a few of its pod fields.
    """
    explicit = spec.get("securityContext")
    if explicit is None:
        strict = spec.get("useStrictSecurity", False)
        return {"securityContext": VM_STRICT_POD if strict else {},
                "containers": [{"name": "component", "securityContext": VM_STRICT_CONTAINER if strict else {}}]}
    container = {k: v for k, v in explicit.items() if k in VM_CONTAINER_FIELDS | VM_POD_FIELDS_COPIED_TO_CONTAINERS}
    pod = {k: v for k, v in explicit.items() if k not in VM_CONTAINER_FIELDS}
    return {"securityContext": pod, "containers": [{"name": "component", "securityContext": container}]}


@pytest.mark.parametrize("combo", COMBINATIONS)
def test_operator_built_pods_satisfy_their_namespace_pod_security_level(combo):
    """The operator creates these pods at run time, so the API server, not a render, would refuse them."""
    platform, apps = rendered(combo)
    levels, destinations = namespace_levels(platform)
    offenders = []
    for app, docs in apps.items():
        for doc in docs:
            if not doc.get("apiVersion", "").startswith("operator.victoriametrics.com/"):
                continue
            name = f"{app}: {doc['kind']}/{doc['metadata']['name']}"
            if doc["kind"] in VM_CONFIG_KINDS:
                continue
            if doc["kind"] not in VM_POD_KINDS:
                offenders.append(f"{name}: unknown kind; add it to VM_POD_KINDS or VM_CONFIG_KINDS")
                continue
            namespace = doc["metadata"].get("namespace") or destinations[app]
            level = levels.get(namespace, "restricted")
            for problem in psa_violations(vm_operator_pod(doc["spec"]), level):
                offenders.append(f"{name} in {namespace} ({level}): {problem}")
    assert not offenders, "\n".join(offenders)


def test_operator_pod_model_matches_the_operator():
    """vm_operator_pod against the cases read from the operator's source."""
    strict = vm_operator_pod({"useStrictSecurity": True})
    assert not psa_violations(strict, "restricted")
    assert psa_violations(vm_operator_pod({}), "restricted")
    pod_fields_only = vm_operator_pod({"useStrictSecurity": True, "securityContext": VM_STRICT_POD})
    assert pod_fields_only["containers"][0]["securityContext"] == {
        "runAsNonRoot": True, "runAsUser": 65534, "runAsGroup": 65534, "seccompProfile": {"type": "RuntimeDefault"}}
    assert psa_violations(pod_fields_only, "restricted") == [
        "component: allowPrivilegeEscalation", "component: capabilities.drop ALL"]
    complete = vm_operator_pod({"securityContext": {**VM_STRICT_POD, **VM_STRICT_CONTAINER}})
    assert "capabilities" not in complete["securityContext"]
    assert not psa_violations(complete, "restricted")


def test_istio_cni_uses_gke_bin_dir_and_gets_a_quota():
    _, apps = rendered("prod")
    daemonset = next(d for d in apps["istio-cni"] if d["kind"] == "DaemonSet")
    volumes = {v["name"]: v for v in daemonset["spec"]["template"]["spec"]["volumes"]}
    assert volumes["cni-bin-dir"]["hostPath"]["path"] == "/home/kubernetes/bin"
    for app in ("istio-cni", "ztunnel"):
        assert any(d["kind"] == "ResourceQuota" for d in apps[app]), f"{app}: GKE needs a ResourceQuota for system-node-critical pods"


def test_vm_operator_prefixes_operator_managed_images():
    _, apps = rendered("prod")
    deployment = next(d for d in apps["vm-operator"] if d["kind"] == "Deployment")
    env = {e["name"]: e.get("value") for e in deployment["spec"]["template"]["spec"]["containers"][0].get("env", [])}
    registry = render.load_matrix()[0]["registry"]["url"]
    assert env["VM_CONTAINERREGISTRY"] == f"{registry}/docker-io"


def test_cert_manager_keeps_its_crds_and_stays_in_its_namespace():
    _, apps = rendered("prod")
    docs = apps["cert-manager"]
    crds = [d for d in docs if d["kind"] == "CustomResourceDefinition"]
    assert {"certificates.cert-manager.io", "issuers.cert-manager.io"} <= {d["metadata"]["name"] for d in crds}
    for crd in crds:  # deleting one deletes every certificate in the cluster
        assert crd["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep", crd["metadata"]["name"]
    # The chart's default keeps leader election in kube-system.
    assert {d["metadata"]["namespace"] for d in docs if "namespace" in d["metadata"]} == {"cert-manager"}
    # The image of the pods it starts for ACME HTTP-01 challenges is an argument, not a container image.
    controller = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "cert-manager")
    args = controller["spec"]["template"]["spec"]["containers"][0]["args"]
    solver = next(a for a in args if a.startswith("--acme-http01-solver-image="))
    assert solver.split("=", 1)[1].startswith(render.load_matrix()[0]["registry"]["url"] + "/quay-io/")


def test_otel_collector_config_is_the_platform_pipeline():
    _, apps = rendered("prod")
    config_map = next(d for d in apps["otel-collector"] if d["kind"] == "ConfigMap")
    config = yaml.safe_load(next(iter(config_map["data"].values())))
    assert config["exporters"]["otlp_http"]["endpoint"] == "https://telemetry.googleapis.com"
    assert "batch" not in config.get("processors", {}), "batching happens in the exporter's sending_queue"
    assert set(config["receivers"]) == {"otlp"}


@pytest.mark.parametrize("combo", COMBINATIONS)
def test_only_the_platform_writes_network_policies(combo):
    """Risk R3: in the ambient mesh, traffic arrives on HBONE (15008) and kubelet probes come from
    169.254.7.127, so a chart's port-based policies cut its own pods off (Argo CD did, in prod).
    The network-policies app covers every managed namespace with rules that allow for the mesh."""
    _, apps = rendered(combo)
    offenders = [f"{app}: {doc['metadata'].get('namespace')}/{doc['metadata']['name']}"
                 for app, docs in apps.items() if app != "network-policies"
                 for doc in docs if doc["kind"] == "NetworkPolicy"]
    assert not offenders, "\n".join(offenders)


def selects(selector: dict | None, labels: dict) -> bool:
    """Kubernetes label selector semantics (matchLabels plus In/NotIn/Exists/DoesNotExist)."""
    selector = selector or {}
    if any(labels.get(k) != v for k, v in (selector.get("matchLabels") or {}).items()):
        return False
    for expr in selector.get("matchExpressions") or []:
        key, op, values = expr["key"], expr["operator"], expr.get("values") or []
        if (op == "In" and labels.get(key) not in values) or (op == "NotIn" and labels.get(key) in values) \
                or (op == "Exists" and key not in labels) or (op == "DoesNotExist" and key in labels):
            return False
    return True


@pytest.mark.parametrize("combo", COMBINATIONS)
def test_platform_scraper_may_reach_every_platform_target(combo):
    """The platform scraper (monitoring) is outside the mesh, so each port it scrapes in another platform
    namespace must be in network.metricsPorts: a missing port silently loses that component's metrics."""
    platform, apps = rendered(combo)
    _, destinations = namespace_levels(platform)
    np_app = next((m for m in platform if m["kind"] == "Application" and m["metadata"]["name"] == "network-policies"), None)
    if np_app is None:
        pytest.skip("network policies are off in this combination")
    np_values = np_app["spec"]["source"]["helm"]["valuesObject"]
    outside = {n["name"] for n in np_values["namespaces"] if not n["ambient"]} - {"monitoring"}
    allowed = set(np_values["metricsPorts"])

    pods, services, scrapes = [], [], []
    for app, docs in apps.items():
        for doc in docs:
            ns = doc["metadata"].get("namespace") or destinations[app]
            spec = pod_spec(doc)
            if spec is not None and doc["kind"] != "Pod" and not is_helm_test(doc):
                labels = doc["spec"].get("template", {}).get("metadata", {}).get("labels") or {}
                ports = {p["name"]: p["containerPort"] for c in containers(spec) for p in c.get("ports") or [] if "name" in p}
                pods.append((ns, labels, ports, spec.get("hostNetwork", False)))
            elif doc["kind"] == "Service":
                services.append((ns, doc))
            elif doc["kind"] in ("VMServiceScrape", "VMPodScrape"):
                scrapes.append((app, ns, doc))

    def container_port(ns: str, selector: dict, port) -> list[int]:
        if isinstance(port, int):
            return [port]
        return [p[port] for pns, labels, p, host in pods if pns == ns and not host and selects(selector, labels) and port in p]

    problems, checked = [], 0
    for app, ns, scrape in scrapes:
        spec = scrape["spec"]
        targets = (spec.get("namespaceSelector") or {}).get("matchNames") or [ns]
        for target in set(targets) & outside:
            name = f"{app}: {scrape['kind']} {ns}/{scrape['metadata']['name']}"
            numbers = []
            if scrape["kind"] == "VMServiceScrape":
                matched = [s for sns, s in services if sns == target and selects(spec.get("selector"), s["metadata"].get("labels") or {})]
                if not matched:
                    problems.append(f"{name} selects no Service in {target}")
                for svc in matched:
                    for endpoint in spec.get("endpoints") or []:
                        for p in svc["spec"].get("ports") or []:
                            if endpoint.get("port") in (p.get("name"), None):
                                target_port = endpoint.get("targetPort", p.get("targetPort", p["port"]))
                                numbers += container_port(target, {"matchLabels": svc["spec"].get("selector") or {}}, target_port)
            else:
                for endpoint in spec.get("podMetricsEndpoints") or []:
                    numbers += container_port(target, spec.get("selector"), endpoint.get("portNumber") or endpoint.get("port"))
            checked += len(numbers)
            problems += [f"{name} scrapes {target} on {n}, not in metricsPorts {sorted(allowed)}" for n in sorted(set(numbers) - allowed)]
    assert checked, "no platform scrape targets were resolved: the test is not checking anything"
    assert not problems, "\n".join(problems)
