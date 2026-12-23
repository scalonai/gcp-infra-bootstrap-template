"""Invariants of the platform app-of-apps chart (gitops/platform)."""

from __future__ import annotations

import pytest
import yaml

from conftest import (
    REPO_ROOT,
    apps_by_name,
    expect_render_error,
    render,
    render_platform,
    values_object,
)

PLATFORM_VALUES = yaml.safe_load((REPO_ROOT / "gitops/platform/values.yaml").read_text())

# §8 version pins. A Renovate bump changes values.yaml; this test makes the change explicit in review.
DESIGN_PINS = {
    "argocd": ("argo-cd", "10.20.12"),
    "istioBase": ("base", "1.32.2"),
    "istiod": ("istiod", "1.32.2"),
    "istioCni": ("cni", "1.32.2"),
    "ztunnel": ("ztunnel", "1.32.2"),
    "istioGateway": ("gateway", "1.32.2"),
    "kyverno": ("kyverno", "3.10.0"),
    "externalSecrets": ("external-secrets", "3.0.0"),
    "certManager": ("cert-manager", "v1.22.0"),
    "vmOperator": ("victoria-metrics-operator", "0.69.0"),
    "vmStack": ("victoria-metrics-k8s-stack", "0.100.2"),
    "otelCollector": ("opentelemetry-collector", "0.185.0"),
    "obi": ("opentelemetry-ebpf-instrumentation", "0.16.8"),
    "kiali": ("kiali-server", "2.36.1"),
    "sloth": ("sloth", "0.16.0"),
    "prometheusOperatorCrds": ("prometheus-operator-crds", "34.0.0"),
}

# (earlier, later): `later` must sync in a strictly later wave than `earlier`.
WAVE_ORDER = [
    ("namespaces", "argocd"),
    ("namespaces", "istio-base"),
    ("istio-base", "istiod"),
    ("istiod", "mesh-config"),
    ("external-secrets", "platform-secrets"),
    ("namespaces", "cert-manager"),
    ("platform-secrets", "edge"),
    ("kyverno", "kyverno-policies"),
    ("vm-operator", "metrics"),
    ("metrics", "scrapes"),
    ("metrics", "alerts"),
    ("ztunnel", "network-policies"),
]


def wave(app: dict) -> int:
    return int(app["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"])


def test_chart_pins_match_design():
    for key, (chart, version) in DESIGN_PINS.items():
        pin = PLATFORM_VALUES["charts"][key]
        assert (pin["chart"], str(pin["version"])) == (chart, version), key


def test_every_application_shares_the_sync_contract(prod_apps):
    assert prod_apps, "no Application rendered"
    for name, app in prod_apps.items():
        spec = app["spec"]
        assert spec["project"] == "platform", name
        assert spec["syncPolicy"]["automated"] == {"prune": True, "selfHeal": True}, name
        options = spec["syncPolicy"]["syncOptions"]
        for required in ("ServerSideApply=true", "CreateNamespace=false", "RespectIgnoreDifferences=true"):
            assert required in options, f"{name}: {required}"
        assert spec["syncPolicy"]["retry"]["refresh"] is True, f"{name}: a retry must pick up a fix pushed meanwhile"
        assert "resources-finalizer.argocd.argoproj.io" in app["metadata"]["finalizers"], name
        assert -2 <= wave(app) <= 3, f"{name}: wave {wave(app)} outside -2..3"


@pytest.mark.parametrize("earlier,later", WAVE_ORDER)
def test_sync_waves_respect_dependencies(prod_apps, earlier, later):
    assert wave(prod_apps[earlier]) < wave(prod_apps[later])


def test_upstream_sources_use_pinned_charts_and_existing_value_files(prod_apps):
    pinned = {(p["repoURL"], p["chart"], str(p["version"])) for p in PLATFORM_VALUES["charts"].values()}
    for name, app in prod_apps.items():
        if "sources" not in app["spec"]:
            continue
        chart_source = next(s for s in app["spec"]["sources"] if "chart" in s)
        key = (chart_source["repoURL"], chart_source["chart"], str(chart_source["targetRevision"]))
        assert key in pinned, f"{name}: {key} is not one of the pinned charts"
        for value_file in chart_source.get("helm", {}).get("valueFiles", []):
            assert value_file.startswith("$values/"), name
            assert (REPO_ROOT / value_file.removeprefix("$values/")).is_file(), f"{name}: {value_file}"
        refs = [s for s in app["spec"]["sources"] if s.get("ref") == "values"]
        assert len(refs) == 1, f"{name}: needs exactly one $values source"


def test_local_sources_are_charts(prod_apps):
    for name, app in prod_apps.items():
        if "source" in app["spec"]:
            assert (REPO_ROOT / app["spec"]["source"]["path"] / "Chart.yaml").is_file(), name


def test_registry_is_rewritten_in_every_image_value(prod_apps, injected):
    """No upstream registry hostname may appear in an image setting the platform chart passes down."""
    registry = injected["registry"]["url"]
    upstream_hosts = ("docker.io", "quay.io", "ghcr.io", "registry.k8s.io", "reg.kyverno.io")

    def walk(node, path=""):
        if isinstance(node, dict):
            for key, value in node.items():
                yield from walk(value, f"{path}.{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                yield from walk(value, f"{path}[{index}]")
        elif isinstance(node, str):
            yield path, node

    for name, app in prod_apps.items():
        for path, value in walk(values_object(app)):
            if any(word in path.lower() for word in ("image", "registry", "hub", "repository")):
                if value.startswith(upstream_hosts):
                    pytest.fail(f"{name}{path} = {value} bypasses {registry}")


def test_operator_components_are_out_of_the_mesh_and_tenants_are_in():
    """§3.3: operator-managed components never depend on the mesh they install and repair; tenant
    namespaces are always in it, STRICT. The only platform namespace in the mesh holds the scraper for
    tenant workloads, which accept nothing but mTLS. Enrolling another one must be a deliberate change."""
    apps = apps_by_name(render_platform({"apps": {"namespaces": ["apps-demo"]}}))
    namespaces = {n["name"]: n for n in values_object(apps["namespaces"])["namespaces"]}
    assert {name for name, ns in namespaces.items() if ns["ambient"]} == {"apps-demo", "default", "monitoring-mesh"}
    assert {name for name, ns in namespaces.items() if ns["tier"] == "apps"} == {"apps-demo", "default"}
    for ns in namespaces:
        assert not ns.startswith(("kube-", "gke-", "gmp-")), f"{ns} is GKE-managed and must not be managed here"


def test_istio_cni_skips_every_namespace_outside_the_mesh(prod_apps):
    namespaces = values_object(prod_apps["namespaces"])["namespaces"]
    excluded = set(values_object(prod_apps["istio-cni"])["excludeNamespaces"])
    assert {"kube-system"} | {n["name"] for n in namespaces if not n["ambient"]} <= excluded
    assert not {n["name"] for n in namespaces if n["ambient"]} & excluded


@pytest.mark.parametrize(
    "component,apps",
    [
        ("istio", {"istio-base", "istiod", "istio-cni", "ztunnel", "mesh-config"}),
        ("kyverno", {"kyverno", "kyverno-policies"}),
        ("otelCollector", {"otel-collector"}),
        ("networkPolicies", {"network-policies"}),
        ("argocd", {"argocd"}),
        ("certManager", {"cert-manager"}),
    ],
)
def test_switching_a_component_off_removes_its_applications(component, apps):
    overrides = {"components": {component: {"enabled": False}}}
    if component == "istio":
        overrides["components"]["ingress"] = {"enabled": False}
        overrides["observability"] = {"kiali": {"enabled": False}}
        overrides["ui"] = {"exposure": "none"}  # the UIs are published through the ingress
    rendered = set(apps_by_name(render_platform(overrides)))
    assert not apps & rendered, f"still rendered: {apps & rendered}"


def test_tracing_off_disables_every_source():
    apps = apps_by_name(render_platform({"observability": {"tracing": {"mode": "off", "sources": {"obi": True}}}}))
    collector = values_object(apps["otel-collector"])["alternateConfig"]["service"]["pipelines"]["traces"]
    assert collector["exporters"] == ["nop"]
    assert values_object(apps["kyverno-policies"])["otelEnv"]["sampler"] == "always_off"
    assert values_object(apps["mesh-config"])["tracing"]["enabled"] is False
    obi = values_object(apps["obi"])["config"]["data"]["tracer_provider"]
    assert obi["sampler"] == {"always_off": {}}


@pytest.mark.parametrize("mode,sampler,ratio", [("sampled", "parentbased_traceidratio", "0.1"), ("full", "parentbased_always_on", "1")])
def test_tracing_modes_set_sdk_sampler(mode, sampler, ratio):
    apps = apps_by_name(render_platform({"observability": {"tracing": {"mode": mode}}}))
    env = values_object(apps["kyverno-policies"])["otelEnv"]
    assert (env["sampler"], env["samplerArg"]) == (sampler, ratio)
    assert values_object(apps["otel-collector"])["alternateConfig"]["service"]["pipelines"]["traces"]["exporters"] == ["otlp_http"]


def test_obi_spans_follow_their_source_toggle(prod_apps):
    assert values_object(prod_apps["obi"])["config"]["data"]["tracer_provider"]["sampler"] == {"always_off": {}}
    apps = apps_by_name(render_platform({"observability": {"tracing": {"sources": {"obi": True}}}}))
    sampler = values_object(apps["obi"])["config"]["data"]["tracer_provider"]["sampler"]
    assert sampler["parent_based"]["root"]["trace_id_ratio_based"]["ratio"] == pytest.approx(0.1)


def test_collector_sampler_only_below_100_percent(prod_apps):
    processors = values_object(prod_apps["otel-collector"])["alternateConfig"]["service"]["pipelines"]["traces"]["processors"]
    assert "probabilistic_sampler" not in processors
    apps = apps_by_name(render_platform({"observability": {"tracing": {"collectorSamplePercent": 20}}}))
    config = values_object(apps["otel-collector"])["alternateConfig"]
    assert "probabilistic_sampler" in config["service"]["pipelines"]["traces"]["processors"]
    assert config["processors"]["probabilistic_sampler"]["sampling_percentage"] == 20


def test_obi_metrics_only_pull(prod_apps):
    readers = values_object(prod_apps["obi"])["config"]["data"]["meter_provider"]["readers"]
    assert readers == [{"pull": {"exporter": {"prometheus/development": {"port": 9090}}}}]


def test_apps_applicationset_only_with_namespaces(prod):
    assert not [m for m in prod if m["kind"] == "ApplicationSet"]
    rendered = render_platform({"apps": {"namespaces": ["apps-demo"]}})
    appset = next(m for m in rendered if m["kind"] == "ApplicationSet")
    assert appset["spec"]["generators"][0]["list"]["elements"] == [{"namespace": "apps-demo"}]
    assert appset["spec"]["template"]["spec"]["project"] == "apps"


def test_apps_project_cannot_touch_mesh_or_cluster_scope(prod):
    project = next(m for m in prod if m["kind"] == "AppProject" and m["metadata"]["name"] == "apps")
    assert project["spec"]["clusterResourceWhitelist"] == []
    blacklisted = {(r["group"], r["kind"]) for r in project["spec"]["namespaceResourceBlacklist"]}
    assert ("security.istio.io", "PeerAuthentication") in blacklisted
    assert ("gateway.networking.k8s.io", "Gateway") in blacklisted
    assert project["spec"]["destinations"] == [{"server": "https://kubernetes.default.svc", "namespace": "apps-*"}]


_, COMBINATIONS = render.load_matrix()


@pytest.mark.parametrize("combo", [c for c in COMBINATIONS if c.expect_failure], ids=lambda c: c.name)
def test_invalid_combinations_are_rejected(combo):
    expect_render_error(combo.overrides, combo.expect_failure)


@pytest.mark.parametrize("combo", [c for c in COMBINATIONS if not c.expect_failure], ids=lambda c: c.name)
def test_valid_combinations_render(combo):
    assert apps_by_name(render_platform(combo.overrides, combo.env))


@pytest.mark.parametrize(
    "overrides,message",
    [
        ({"mesh": {"waypoints": ["kyverno"]}}, "waypoints need an enrolled namespace"),
        ({"mesh": {"meshPermissive": ["argocd"]}}, 'mesh.meshPermissive namespace "argocd" is not in the mesh'),
        ({"alerting": {"receiver": {"type": "email"}}}, "alerting.receiver.type must be"),
        ({"ui": {"exposure": "public"}}, "ui.exposure must be none or iap"),
        ({"policy": {"kyverno": {"mode": "warn"}}}, "policy.kyverno.mode must be audit or enforce"),
        ({"observability": {"tracing": {"samplePercent": 150}}}, "samplePercent must be between 0 and 100"),
        ({"components": {"metrics": {"enabled": False}}}, "alerting requires components.metrics"),
        ({"apps": {"namespaces": ["apps-argocd", "monitoring"]}}, 'entry "monitoring" must start with apps-'),
    ],
)
def test_more_invalid_toggles(overrides, message):
    expect_render_error(overrides, message)
