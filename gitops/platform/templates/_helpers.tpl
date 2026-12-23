{{/*
Image registry for an upstream, rewritten to the matching Artifact Registry remote repository.
Usage: include "platform.registry" (list $ "docker-io")
*/}}
{{- define "platform.registry" -}}
{{- $root := index . 0 -}}
{{- $repo := index . 1 -}}
{{- $upstreams := dict "docker-io" "docker.io" "ghcr-io" "ghcr.io" "quay-io" "quay.io" "registry-k8s-io" "registry.k8s.io" -}}
{{- if not (hasKey $upstreams $repo) -}}
{{- fail (printf "platform.registry: unknown upstream %q" $repo) -}}
{{- end -}}
{{- if $root.Values.registry.url -}}
{{- printf "%s/%s" (trimSuffix "/" $root.Values.registry.url) $repo -}}
{{- else -}}
{{- index $upstreams $repo -}}
{{- end -}}
{{- end -}}

{{/* True ("true") when a namespace is GKE-managed: never labelled, never in the mesh. */}}
{{- define "platform.isSystemNamespace" -}}
{{- $root := index . 0 -}}
{{- $ns := index . 1 -}}
{{- $system := has $ns $root.Values.systemNamespaces.names -}}
{{- range $root.Values.systemNamespaces.prefixes -}}
{{- if hasPrefix . $ns -}}{{- $system = true -}}{{- end -}}
{{- end -}}
{{- if $system -}}true{{- end -}}
{{- end -}}

{{/* Every namespace this chart manages: platform namespaces plus application namespaces. */}}
{{- define "platform.managedNamespaces" -}}
{{- $all := concat (keys .Values.namespaces) .Values.apps.namespaces | uniq | sortAlpha -}}
{{- toJson $all -}}
{{- end -}}

{{/*
"true" when a managed namespace is in the mesh (§3.3). Tenant namespaces always are: apps.namespaces and
entries of `namespaces` with tier: apps. Platform namespaces are not, unless marked mesh: true.
Usage: include "platform.inMesh" (list $ "argocd")
*/}}
{{- define "platform.inMesh" -}}
{{- $root := index . 0 -}}
{{- $ns := index . 1 -}}
{{- if has $ns $root.Values.apps.namespaces -}}true
{{- else if hasKey $root.Values.namespaces $ns -}}
{{- $cfg := index $root.Values.namespaces $ns -}}
{{- if or (eq ($cfg.tier | default "platform") "apps") $cfg.mesh -}}true{{- end -}}
{{- end -}}
{{- end -}}

{{/* istio-cni excludeNamespaces: every managed namespace outside the mesh plus the fixed GKE system list,
a backstop in case a namespace is mislabelled. */}}
{{- define "platform.cniExcludeNamespaces" -}}
{{- $out := .Values.systemNamespaces.names -}}
{{- range (include "platform.managedNamespaces" . | fromJsonArray) -}}
{{- if not (include "platform.inMesh" (list $ .)) -}}{{- $out = append $out . -}}{{- end -}}
{{- end -}}
{{- $out | uniq | toJson -}}
{{- end -}}

{{/*
Platform UIs behind IAP (ui.exposure: iap), as JSON. All of them are outside the mesh, so the Istio ingress
gateway connects to the pods directly: port is the Service port the route uses, podPort the container port
NetworkPolicy opens to the gateway, tls whether the backend serves its own TLS (the gateway re-encrypts).
*/}}
{{- define "platform.uiHosts" -}}
{{- $hosts := list -}}
{{- if eq .Values.ui.exposure "iap" -}}
{{- $d := .Values.edge.domain -}}
{{- $hosts = list
      (dict "host" (printf "grafana.%s" $d) "namespace" "monitoring" "service" "vmks-grafana" "port" 80 "podPort" 3000 "tls" false "enabled" .Values.components.metrics.enabled)
      (dict "host" (printf "argocd.%s" $d) "namespace" .Values.argocd.namespace "service" "argocd-server" "port" 443 "podPort" 8080 "tls" true "enabled" .Values.components.argocd.enabled)
      (dict "host" (printf "kiali.%s" $d) "namespace" "monitoring" "service" "kiali" "port" 20001 "podPort" 20001 "tls" false "enabled" .Values.observability.kiali.enabled) -}}
{{- end -}}
{{- toJson $hosts -}}
{{- end -}}

{{/* Head-sampling ratio for the current tracing mode, as a string ("0", "0.1", "1"). */}}
{{- define "platform.tracing.ratio" -}}
{{- $t := .Values.observability.tracing -}}
{{- if eq $t.mode "off" -}}0
{{- else if eq $t.mode "full" -}}1
{{- else -}}{{- divf $t.samplePercent 100 -}}
{{- end -}}
{{- end -}}

{{/* Percentage Istio's Telemetry resource samples at, for the current tracing mode. */}}
{{- define "platform.tracing.istioPercent" -}}
{{- $t := .Values.observability.tracing -}}
{{- if or (eq $t.mode "off") (not $t.sources.istioWaypoints) -}}0
{{- else if eq $t.mode "full" -}}100
{{- else -}}{{- $t.samplePercent -}}
{{- end -}}
{{- end -}}

{{- define "platform.otelCollector.host" -}}otel-collector.otel.svc.cluster.local{{- end -}}

{{/*
One Argo CD Application with the settings every platform component shares (§6.4):
ServerSideApply, CreateNamespace=false, RespectIgnoreDifferences, and ignoreDifferences for webhook
configurations that istiod, Kyverno and the VictoriaMetrics operator patch at runtime.

Usage: include "platform.application" (dict "root" $ "app" (dict
  "name" "istiod" "namespace" "istio-system" "wave" 0
  "chart" .Values.charts.istiod            # upstream chart, or:
  "path" "gitops/components/foo"           # local chart in this repository
  "valueFiles" (list "gitops/components/istio/istiod-values.yaml")
  "values" (dict ...)                      # rendered into helm.valuesObject
  "ignoreDifferences" (list ...)           # extra entries
))
*/}}
{{- define "platform.application" -}}
{{- $root := .root -}}
{{- $app := .app -}}
{{- if and (not $app.chart) (not $app.path) -}}
{{- fail (printf "application %s needs a chart or a path" $app.name) -}}
{{- end }}
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: {{ $app.name }}
  namespace: {{ $root.Values.argocd.namespace }}
  annotations:
    argocd.argoproj.io/sync-wave: {{ $app.wave | quote }}
  labels:
    app.kubernetes.io/part-of: platform
    platform.gke.io/component: {{ $app.component | default $app.name }}
  finalizers:
    - resources-finalizer.argocd.argoproj.io
spec:
  project: platform
  destination:
    server: https://kubernetes.default.svc
    namespace: {{ $app.namespace }}
  {{- if $app.chart }}
  sources:
    - repoURL: {{ $app.chart.repoURL }}
      chart: {{ $app.chart.chart }}
      targetRevision: {{ $app.chart.version | quote }}
      helm:
        releaseName: {{ $app.releaseName | default $app.name }}
        {{- with $app.valueFiles }}
        valueFiles:
          {{- range . }}
          - $values/{{ . }}
          {{- end }}
        {{- end }}
        {{- with $app.values }}
        valuesObject:
          {{- toYaml . | nindent 10 }}
        {{- end }}
    - repoURL: {{ required "gitops.repoURL is injected by the root ApplicationSet" $root.Values.gitops.repoURL }}
      targetRevision: {{ $root.Values.gitops.targetRevision }}
      ref: values
  {{- else }}
  source:
    repoURL: {{ required "gitops.repoURL is injected by the root ApplicationSet" $root.Values.gitops.repoURL }}
    targetRevision: {{ $root.Values.gitops.targetRevision }}
    path: {{ $app.path }}
    helm:
      releaseName: {{ $app.releaseName | default $app.name }}
      {{- with $app.values }}
      valuesObject:
        {{- toYaml . | nindent 8 }}
      {{- end }}
  {{- end }}
  syncPolicy:
    automated:
      prune: true
      selfHeal: true
    syncOptions:
      - ServerSideApply=true
      - CreateNamespace=false
      - RespectIgnoreDifferences=true
      {{- range $app.syncOptions }}
      - {{ . }}
      {{- end }}
    retry:
      limit: 10
      # A retry syncs the latest commit, so a fix pushed during a failing sync applies at the next retry.
      refresh: true
      backoff:
        duration: 10s
        factor: 2
        maxDuration: 5m
  ignoreDifferences:
    - group: admissionregistration.k8s.io
      kind: ValidatingWebhookConfiguration
      jqPathExpressions:
        - .webhooks[]?.clientConfig.caBundle
        - .webhooks[]?.failurePolicy
    - group: admissionregistration.k8s.io
      kind: MutatingWebhookConfiguration
      jqPathExpressions:
        - .webhooks[]?.clientConfig.caBundle
    {{- with $app.ignoreDifferences }}
    {{- toYaml . | nindent 4 }}
    {{- end }}
{{- end -}}
