"""Behaviour of the local component charts (gitops/components), rendered through the platform chart."""

from __future__ import annotations

import json
import re

import pytest
import yaml

from conftest import REPO_ROOT, apps_by_name, by_kind, child, find, render_platform, values_object

EVERYTHING_ON = {
    "mesh": {"waypoints": ["apps-demo"], "accessLogs": True},
    "apps": {"namespaces": ["apps-demo"]},
    "observability": {"kiali": {"enabled": True}},
    "ui": {"exposure": "iap"},
}


def render_child(app_name: str, overrides: dict | None = None) -> list[dict]:
    return child(apps_by_name(render_platform(overrides))[app_name])


# --- namespaces --------------------------------------------------------------------------------------

def test_namespaces_carry_psa_mesh_labels_and_are_never_pruned():
    manifests = render_child("namespaces", EVERYTHING_ON)
    namespaces = {n["metadata"]["name"]: n for n in by_kind(manifests, "Namespace")}
    assert namespaces["istio-system"]["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "privileged"
    assert namespaces["istio-system"]["metadata"]["labels"]["istio.io/dataplane-mode"] == "none"
    assert namespaces["argocd"]["metadata"]["labels"]["istio.io/dataplane-mode"] == "none"
    assert namespaces["monitoring-mesh"]["metadata"]["labels"]["istio.io/dataplane-mode"] == "ambient"
    demo = namespaces["apps-demo"]["metadata"]
    assert demo["labels"]["istio.io/dataplane-mode"] == "ambient"
    assert demo["labels"]["istio.io/use-waypoint"] == "waypoint"
    assert demo["labels"]["platform.gke.io/tier"] == "apps"
    for ns in namespaces.values():
        assert ns["metadata"]["annotations"]["argocd.argoproj.io/sync-options"] == "Prune=false,Delete=false"
        assert ns["metadata"]["labels"]["platform.gke.io/managed"] == "true"


def test_platform_data_outlives_its_pvcs():
    """§7.4 rule 2: turning metrics off and on, or deleting the PVC, must not destroy the volume."""
    storage_class = by_kind(render_child("namespaces"), "StorageClass")[0]
    assert storage_class["reclaimPolicy"] == "Retain"
    vmsingle = values_object(apps_by_name(render_platform())["metrics"])["vmsingle"]["spec"]["storage"]
    assert vmsingle["storageClassName"] == storage_class["metadata"]["name"]


# --- mesh config -------------------------------------------------------------------------------------

def test_strict_default_with_onboarding_exceptions():
    manifests = render_child("mesh-config")
    pas = {(p["metadata"]["namespace"], p["spec"]["mtls"]["mode"]) for p in by_kind(manifests, "PeerAuthentication")}
    assert pas == {("istio-system", "STRICT")}
    onboarding = render_child("mesh-config", {"apps": {"namespaces": ["apps-demo"]}, "mesh": {"meshPermissive": ["apps-demo"]}})
    pas = {(p["metadata"]["namespace"], p["spec"]["mtls"]["mode"]) for p in by_kind(onboarding, "PeerAuthentication")}
    assert pas == {("istio-system", "STRICT"), ("apps-demo", "PERMISSIVE")}


def test_permissive_default_renders_no_namespace_exceptions():
    manifests = render_child("mesh-config", {"mesh": {"defaultMtls": "PERMISSIVE"}})
    pas = {(p["metadata"]["namespace"], p["spec"]["mtls"]["mode"]) for p in by_kind(manifests, "PeerAuthentication")}
    assert pas == {("istio-system", "PERMISSIVE")}


def test_waypoints_and_telemetry():
    manifests = render_child("mesh-config", EVERYTHING_ON)
    waypoint = find(manifests, "Gateway", "waypoint", "apps-demo")
    assert waypoint["spec"]["gatewayClassName"] == "istio-waypoint"
    telemetry = find(manifests, "Telemetry", "mesh-default", "istio-system")
    assert telemetry["spec"]["accessLogging"][0]["disabled"] is False
    assert telemetry["spec"]["tracing"][0]["randomSamplingPercentage"] == 10


# --- network policies --------------------------------------------------------------------------------

def test_every_managed_namespace_is_default_deny_with_mesh_exceptions():
    manifests = render_child("network-policies", EVERYTHING_ON)
    namespaces = {n["name"]: n for n in values_object(apps_by_name(render_platform(EVERYTHING_ON))["network-policies"])["namespaces"]}
    policies = {(p["metadata"]["namespace"], p["metadata"]["name"]): p for p in by_kind(manifests, "NetworkPolicy")}
    for name, ns in namespaces.items():
        deny = policies[(name, "default-deny-ingress")]
        assert deny["spec"] == {"podSelector": {}, "policyTypes": ["Ingress"]}
        if ns["ambient"]:
            ports = policies[(name, "allow-ambient")]["spec"]["ingress"][0]["ports"]
            assert {"protocol": "TCP", "port": 15008} in ports
            assert (name, "allow-monitoring-scrape") not in policies
        else:
            assert (name, "allow-monitoring-scrape") in policies
            assert (name, "allow-ambient") not in policies
    assert not [key for key in policies if key[1] == "allow-node-plaintext"]
    assert ("istio-ingress", "allow-google-front-ends") in policies

    # The collector is outside the mesh: tenants, the ingress gateway and host-network OBI send it OTLP.
    otlp = policies[("otel", "allow-otlp")]["spec"]["ingress"][0]
    assert {p["port"] for p in otlp["ports"]} == {4317, 4318}
    assert {"namespaceSelector": {"matchLabels": {"platform.gke.io/tier": "apps"}}} in otlp["from"]
    assert {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "istio-ingress"}}} in otlp["from"]
    assert {"ipBlock": {"cidr": "10.10.0.0/24"}} in otlp["from"]

    # The tenant scraper (in the mesh) writes to VictoriaMetrics (outside it).
    write = policies[("monitoring", "allow-tenant-metrics")]["spec"]["ingress"][0]
    assert write["from"] == [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "monitoring-mesh"}}}]
    assert write["ports"] == [{"protocol": "TCP", "port": 8428}]

    # UIs behind IAP: the gateway reaches the pods directly, on their container ports.
    ui = {ns: {p["port"] for p in policies[(ns, "allow-ingress-gateway")]["spec"]["ingress"][0]["ports"]}
          for ns in ("argocd", "monitoring")}
    assert ui == {"argocd": {8080}, "monitoring": {3000, 20001}}


# --- Kyverno policies --------------------------------------------------------------------------------

# Audit-only policies must not block anything, even while Kyverno is down: their webhooks fail open.
@pytest.mark.parametrize("mode,action,failure", [("audit", "Audit", "Ignore"), ("enforce", "Deny", "Fail")])
def test_guardrails_always_deny_and_general_policies_follow_mode(mode, action, failure):
    manifests = render_child("kyverno-policies", {"policy": {"kyverno": {"mode": mode}}})
    policies = {p["metadata"]["name"]: p for p in by_kind(manifests, "ValidatingPolicy")}
    for name, policy in policies.items():
        guardrail = name.startswith("mesh-")
        assert policy["spec"]["validationActions"] == (["Deny"] if guardrail else [action]), name
        assert policy["spec"]["failurePolicy"] == ("Fail" if guardrail else failure), name
    assert {n for n in policies if n.startswith("mesh-")} == {
        "mesh-restrict-peerauthentication", "mesh-restrict-namespace-labels", "mesh-restrict-pod-opt-out"}


def test_guardrails_name_the_argocd_controller():
    manifests = render_child("kyverno-policies")
    pa = find(manifests, "ValidatingPolicy", "mesh-restrict-peerauthentication")
    assert "system:serviceaccount:argocd:argocd-application-controller" in pa["spec"]["validations"][0]["expression"]
    assert pa["spec"]["evaluation"]["background"]["enabled"] is False


def test_argocd_never_waits_for_kyverno():
    """Argo CD repairs Kyverno, so nothing Argo CD does may need Kyverno to be up: its namespace is outside
    every Kyverno webhook, and the guardrails that only let Argo CD through skip its requests before the
    API server calls Kyverno."""
    platform = yaml.safe_load((REPO_ROOT / "gitops/platform/values.yaml").read_text())
    selector = values_object(apps_by_name(render_platform())["kyverno"])["config"]["webhooks"]["namespaceSelector"]
    assert selector == {"matchExpressions": [{
        "key": "kubernetes.io/metadata.name", "operator": "NotIn",
        "values": platform["systemNamespaces"]["names"] + [platform["argocd"]["namespace"]]}]}
    controller = f'system:serviceaccount:{platform["argocd"]["namespace"]}:{platform["argocd"]["controllerServiceAccount"]}'
    policies = by_kind(render_child("kyverno-policies"), "ValidatingPolicy")
    only_argocd = [p for p in policies if controller in json.dumps(p["spec"])]
    assert {p["metadata"]["name"] for p in only_argocd} == {
        "mesh-restrict-peerauthentication", "mesh-restrict-namespace-labels"}
    for policy in only_argocd:
        conditions = [c["expression"].strip() for c in policy["spec"].get("matchConditions", [])]
        assert f"request.userInfo.username != {json.dumps(controller)}" in conditions, policy["metadata"]["name"]


def test_trusted_registries_policy_matches_registry(injected):
    manifests = render_child("kyverno-policies")
    policy = find(manifests, "ValidatingPolicy", "general-trusted-registries")
    prefixes = json.loads(next(v["expression"] for v in policy["spec"]["variables"] if v["name"] == "prefixes"))
    assert prefixes[0] == injected["registry"]["url"] + "/"


def test_otel_env_injection_is_pod_only_and_follows_tracing():
    manifests = render_child("kyverno-policies")
    policy = find(manifests, "MutatingPolicy", "otel-inject-env")
    assert policy["spec"]["autogen"]["podControllers"]["controllers"] == []
    assert policy["spec"]["failurePolicy"] == "Ignore"
    env = json.loads(next(v["expression"] for v in policy["spec"]["variables"] if v["name"] == "otelEnv"))
    assert {"name": "OTEL_TRACES_SAMPLER_ARG", "value": "0.1"} in env
    off = render_child("kyverno-policies", {"observability": {"tracing": {"sources": {"sdk": False}}}})
    assert not by_kind(off, "MutatingPolicy")


def cel_expressions(node) -> list[str]:
    if isinstance(node, dict):
        return [e for k, v in node.items() for e in ([v] if k == "expression" and isinstance(v, str) else cel_expressions(v))]
    return [e for item in node for e in cel_expressions(item)] if isinstance(node, list) else []


def test_cel_map_literals_declare_dyn_values():
    """Kyverno type-checks CEL when a policy is applied, and a map's values must share one type: a map of a
    string and a list ({'name': c.name, 'env': [...]}) is refused, which left otel-inject-env unapplied. No
    CEL type checker runs offline, so map literals here must declare their values dyn(...)."""
    offenders = []
    for policy in render_child("kyverno-policies"):
        for expression in cel_expressions(policy.get("spec", {})):
            for key, value in re.findall(r"\{\s*'(\w+)'\s*:\s*([^,}]+)", expression) + re.findall(
                    r",\s*'(\w+)'\s*:\s*([^,}]+)", expression):
                if not value.strip().startswith("dyn("):
                    offenders.append(f"{policy['metadata']['name']}: '{key}': {value.strip()[:40]}")
    assert not offenders, "\n".join(offenders)


# --- edge --------------------------------------------------------------------------------------------

def test_edge_with_backend_tls(injected):
    manifests = render_child("edge")
    edge = find(manifests, "Gateway", "edge", "istio-ingress")
    assert edge["spec"]["gatewayClassName"] == "gke-l7-global-external-managed"
    assert edge["spec"]["addresses"] == [{"type": "NamedAddress", "value": injected["edge"]["staticIpName"]}]
    assert edge["metadata"]["annotations"]["networking.gke.io/certmap"] == injected["edge"]["certMapName"]
    ingress = find(manifests, "Gateway", "ingress", "istio-ingress")
    assert ingress["spec"]["listeners"][0]["protocol"] == "HTTPS"
    assert find(manifests, "HTTPRoute", "edge-to-mesh")["spec"]["rules"][0]["backendRefs"][0]["port"] == 443
    secret = find(manifests, "ExternalSecret", "edge-backend-tls", "istio-ingress")
    assert secret["spec"]["dataFrom"][0]["extract"]["key"] == injected["edge"]["backendTlsSecret"]
    policy = find(manifests, "GCPBackendPolicy", "istio-ingressgateway")
    assert policy["spec"]["default"]["securityPolicy"] == injected["edge"]["cloudArmorPolicyName"]


def test_edge_publishes_no_ui_unless_asked():
    manifests = render_child("edge", {"ui": {"exposure": "none"}})
    assert not [m for m in manifests if m["metadata"]["name"].startswith(("platform-ui", "ui"))]


def test_edge_without_backend_tls():
    manifests = render_child("edge", {"edge": {"backendTlsSecret": ""}})
    assert find(manifests, "Gateway", "ingress")["spec"]["listeners"][0]["protocol"] == "HTTP"
    assert find(manifests, "HTTPRoute", "edge-to-mesh")["spec"]["rules"][0]["backendRefs"][0]["port"] == 80
    assert not by_kind(manifests, "ExternalSecret")


def test_ui_behind_iap_only_for_enabled_uis():
    manifests = render_child("edge", {"ui": {"exposure": "iap"}})
    policy = find(manifests, "GCPBackendPolicy", "platform-ui")
    assert policy["spec"]["default"]["iap"] == {"enabled": True}
    hosts = find(manifests, "HTTPRoute", "ui", "istio-ingress")["spec"]["hostnames"]
    assert hosts == ["grafana.platform.example.com", "argocd.platform.example.com"]  # kiali is off
    assert find(manifests, "HTTPRoute", "ui-vmks-grafana", "monitoring")["spec"]["parentRefs"][0]["name"] == "ingress"
    # Argo CD is outside the mesh: the gateway re-encrypts to argocd-server's own TLS.
    assert find(manifests, "HTTPRoute", "ui-argocd-server", "argocd")["spec"]["rules"][0]["backendRefs"][0]["port"] == 443
    tls = find(manifests, "DestinationRule", "ui-argocd-server", "istio-ingress")["spec"]
    assert tls["host"] == "argocd-server.argocd.svc.cluster.local"
    assert tls["trafficPolicy"]["tls"]["mode"] == "SIMPLE"
    assert find(manifests, "HTTPRoute", "ui-vmks-grafana", "monitoring")["spec"]["rules"][0]["backendRefs"][0]["port"] == 80
    assert len(by_kind(manifests, "DestinationRule")) == 1
    custom = render_child("edge", {"ui": {"exposure": "iap", "iap": {"oauthClientId": "id.apps.googleusercontent.com"}}})
    iap = find(custom, "GCPBackendPolicy", "platform-ui")["spec"]["default"]["iap"]
    assert iap["clientID"] == "id.apps.googleusercontent.com"
    assert find(custom, "ExternalSecret", "iap-oauth-client")


@pytest.mark.parametrize("backend_tls", [True, False])
def test_ui_listener_is_reachable_only_through_iap(backend_tls):
    """The UIs get their own gateway listener, and only the IAP backend service sends traffic to its port. So
    the UIs cannot be reached without IAP, however the load balancer routes a request, even while it is still
    applying a change (the cluster side takes effect first)."""
    overrides = {"ui": {"exposure": "iap"}} | ({} if backend_tls else {"edge": {"backendTlsSecret": ""}})
    manifests = render_child("edge", overrides)
    listeners = {listener["name"]: listener for listener in find(manifests, "Gateway", "ingress", "istio-ingress")["spec"]["listeners"]}
    main, ui = listeners["https" if backend_tls else "http"], listeners["ui"]
    assert ui["protocol"] == main["protocol"] and ui.get("tls") == main.get("tls")
    assert ui["port"] != main["port"]
    # Only the UI routes attach to the UI listener, and they attach to nothing else.
    hosts = find(manifests, "HTTPRoute", "ui", "istio-ingress")["spec"]["hostnames"]
    ui_routes = [r for r in by_kind(manifests, "HTTPRoute") if r["metadata"]["name"].startswith("ui-")]
    assert sorted(h for r in ui_routes for h in r["spec"]["hostnames"]) == sorted(hosts)
    for route in ui_routes:
        assert route["spec"]["parentRefs"] == [{"name": "ingress", "namespace": "istio-ingress", "sectionName": "ui"}]
    assert ui["allowedRoutes"]["namespaces"] == {"from": "Selector", "selector": {"matchExpressions": [{
        "key": "kubernetes.io/metadata.name", "operator": "In",
        "values": sorted({r["metadata"]["namespace"] for r in ui_routes})}]}}
    # The IAP backend reaches the UI port only; the other backend reaches the main port only.
    assert find(manifests, "HTTPRoute", "ui", "istio-ingress")["spec"]["rules"][0]["backendRefs"] == [
        {"name": "platform-ui", "port": ui["port"]}]
    assert {p["targetPort"] for p in find(manifests, "Service", "platform-ui")["spec"]["ports"]} == {15021, ui["port"]}
    assert find(manifests, "HTTPRoute", "edge-to-mesh")["spec"]["rules"][0]["backendRefs"][0]["port"] == main["port"]
    # Istio binds only ports its gateway's Service declares, and the load balancer's ranges must reach them.
    gateway = yaml.safe_load((REPO_ROOT / "gitops/components/ingress/gateway-values.yaml").read_text())
    assert {main["port"], ui["port"]} <= {p["port"] for p in gateway["service"]["ports"]}
    front_ends = find(render_child("network-policies"), "NetworkPolicy", "allow-google-front-ends", "istio-ingress")
    assert {main["port"], ui["port"]} <= {p["port"] for p in front_ends["spec"]["ingress"][0]["ports"]}


# --- metrics -----------------------------------------------------------------------------------------

def test_tenant_workloads_have_their_own_scraper_in_the_mesh():
    """Tenant pods accept only mTLS, so the scraper that reads them sits in the mesh (monitoring-mesh).
    Everything else is scraped from outside it, so platform metrics survive a broken mesh (§3.3)."""
    apps = apps_by_name(render_platform(EVERYTHING_ON))
    platform_agent = values_object(apps["metrics"])["vmagent"]["spec"]
    tenant_agent = find(child(apps["scrapes"]), "VMAgent", "tenants", "monitoring-mesh")["spec"]
    outside = {"matchExpressions": [{"key": "istio.io/dataplane-mode", "operator": "NotIn", "values": ["ambient"]}]}
    inside = {"matchLabels": {"istio.io/dataplane-mode": "ambient"}}
    for kind in ("serviceScrape", "podScrape", "probe", "staticScrape", "scrapeConfig"):
        assert platform_agent[f"{kind}NamespaceSelector"] == outside, kind
        assert tenant_agent[f"{kind}NamespaceSelector"] == inside, kind
    assert platform_agent["nodeScrapeNamespaceSelector"] == outside
    assert "nodeScrapeNamespaceSelector" not in tenant_agent
    assert tenant_agent["selectAllByDefault"] is False
    assert tenant_agent["remoteWrite"] == [{"url": "http://vmsingle-vmks.monitoring.svc.cluster.local:8428/api/v1/write"}]
    assert tenant_agent["scrapeInterval"] == platform_agent["scrapeInterval"]
    assert tenant_agent["externalLabels"] == platform_agent["externalLabels"]


# --- secrets and alerting ----------------------------------------------------------------------------

def alertmanager_config(overrides: dict | None = None) -> dict:
    manifests = render_child("platform-secrets", overrides)
    secret = find(manifests, "ExternalSecret", "alertmanager-config", "monitoring")
    template = secret["spec"]["target"]["template"]["data"]["alertmanager.yaml"]
    # ESO fills {{ .key }} from the secret's JSON keys; substitute placeholders and parse the result.
    filled = re.sub(r"\{\{ \.(\w+) \}\}", lambda m: f"https://example.invalid/{m.group(1)}", template)
    assert "{{" not in filled, "unexpected template syntax left in the Alertmanager configuration"
    return yaml.safe_load(filled)


def test_alertmanager_heartbeat_and_blackhole_by_default():
    config = alertmanager_config()
    assert config["route"]["receiver"] == "blackhole"
    watchdog = config["route"]["routes"][0]
    assert watchdog["matchers"] == ['alertname="Watchdog"'] and watchdog["receiver"] == "heartbeat"
    receivers = {r["name"]: r for r in config["receivers"]}
    assert receivers["heartbeat"]["webhook_configs"][0]["url"] == "https://example.invalid/heartbeat_url"


@pytest.mark.parametrize("kind,key", [("slack", "slack_configs"), ("pagerduty", "pagerduty_configs"), ("webhook", "webhook_configs")])
def test_alertmanager_receivers(kind, key):
    config = alertmanager_config({"alerting": {"receiver": {"type": kind}}})
    assert config["route"]["receiver"] == "default"
    default = next(r for r in config["receivers"] if r["name"] == "default")
    assert key in default


def test_alertmanager_without_heartbeat():
    config = alertmanager_config({"alerting": {"heartbeat": {"enabled": False}}})
    assert config["route"]["routes"][0]["receiver"] == "blackhole"
    assert "heartbeat" not in {r["name"] for r in config["receivers"]}


def test_secret_store_is_limited_to_platform_namespaces(injected):
    store = find(render_child("platform-secrets"), "ClusterSecretStore", "gcpsm")
    assert store["spec"]["provider"]["gcpsm"] == {"projectID": injected["gcp"]["projectId"]}
    assert store["spec"]["conditions"] == [{"namespaceSelector": {"matchLabels": {"platform.gke.io/tier": "platform"}}}]


# --- observability -----------------------------------------------------------------------------------

def test_alert_rules_cover_istio_kubernetes_support_window():
    rule = find(render_child("alerts"), "VMRule", "platform")
    alerts = {r["alert"]: r for g in rule["spec"]["groups"] for r in g["rules"]}
    assert {"IstiodUnavailable", "ZtunnelNotReady", "KubernetesVersionUnsupportedByIstio", "ExternalSecretNotReady"} <= set(alerts)
    assert 'v1\\\\.(33|34|35|36|37)\\\\.' in alerts["KubernetesVersionUnsupportedByIstio"]["expr"]


def test_scrapes_follow_toggles():
    names = {m["metadata"]["name"] for m in render_child("scrapes", EVERYTHING_ON)}
    assert {"ztunnel", "istiod", "obi", "otel-collector", "waypoint"} <= names
    minimal = {"observability": {"apiMetrics": {"obi": {"enabled": False}, "ztunnel": {"enabled": False}}}}
    names = {m["metadata"]["name"] for m in render_child("scrapes", minimal)}
    assert not {"ztunnel", "obi"} & names


def test_cert_manager_is_scraped_and_alerted_on_only_while_it_runs():
    scrape = find(render_child("scrapes"), "VMServiceScrape", "cert-manager", "cert-manager")
    # The certificate metrics carry the certificate's own namespace, which the target's must not replace.
    assert scrape["spec"]["endpoints"] and all(e["honorLabels"] for e in scrape["spec"]["endpoints"])
    alerts = {"CertificateNotReady", "CertificateRenewalOverdue"}
    assert alerts <= platform_alerts()
    off = {"components": {"certManager": {"enabled": False}}}
    assert "cert-manager" not in {m["metadata"]["name"] for m in render_child("scrapes", off)}
    assert not alerts & platform_alerts(off)


def platform_alerts(overrides: dict | None = None) -> set[str]:
    rule = find(render_child("alerts", overrides), "VMRule", "platform")
    return {r["alert"] for g in rule["spec"]["groups"] for r in g["rules"]}


def test_obi_dashboard_is_valid_grafana_json():
    manifests = render_child("dashboards")
    config_map = find(manifests, "ConfigMap", "dashboard-obi-red", "monitoring")
    assert config_map["metadata"]["labels"]["grafana_dashboard"] == "1"
    dashboard = json.loads(config_map["data"]["obi-red.json"])
    assert dashboard["uid"] == "platform-obi-red"
    exprs = [t["expr"] for p in dashboard["panels"] for t in p.get("targets", [])]
    assert exprs and all("http_" in e or "rpc_" in e for e in exprs)


def test_istio_dashboards_have_pinned_revisions():
    values = values_object(apps_by_name(render_platform())["metrics"])
    dashboards = values["grafana"]["dashboards"]["istio"]
    assert all(d["revision"] > 1 for d in dashboards.values())
    no_ztunnel = values_object(apps_by_name(render_platform({"observability": {"apiMetrics": {"ztunnel": {"enabled": False}}}}))["metrics"])
    assert "istio-ztunnel" not in no_ztunnel["grafana"]["dashboards"]["istio"]


def test_argocd_builds_kustomizations_that_use_helm_charts():
    """Applications outside this repository patch upstream charts through Kustomize's helmCharts."""
    values = yaml.safe_load((REPO_ROOT / "gitops/components/argocd/values.yaml").read_text())
    assert values["configs"]["cm"]["kustomize.buildOptions"] == "--enable-helm"


def test_component_values_files_parse():
    for path in (REPO_ROOT / "gitops/components").rglob("*values*.yaml"):
        assert isinstance(yaml.safe_load(path.read_text()), dict), path
