{{/*
Fail fast on invalid toggle combinations. Argo CD surfaces the message as a ComparisonError, and CI
fails the render of ci/toggle-matrix.yaml, so a bad values-<env>.yaml never reaches the cluster.
*/}}
{{- define "platform.validate" -}}
{{- $v := .Values -}}

{{- if not (has $v.mesh.defaultMtls (list "STRICT" "PERMISSIVE")) -}}
{{- fail (printf "mesh.defaultMtls must be STRICT or PERMISSIVE (DISABLE is not supported by ambient mode), got %q" $v.mesh.defaultMtls) -}}
{{- end -}}

{{- range (concat $v.mesh.meshPermissive $v.mesh.waypoints $v.apps.namespaces) -}}
{{- if include "platform.isSystemNamespace" (list $ .) -}}
{{- fail (printf "namespace %q is GKE-managed: it is always out of the mesh and cannot be listed" .) -}}
{{- end -}}
{{- end -}}

{{- range $v.mesh.meshPermissive -}}
{{- if not (include "platform.inMesh" (list $ .)) -}}
{{- fail (printf "mesh.meshPermissive namespace %q is not in the mesh: only tenant namespaces (apps.namespaces, default) can be listed" .) -}}
{{- end -}}
{{- end -}}

{{- range $v.mesh.waypoints -}}
{{- if not (include "platform.inMesh" (list $ .)) -}}
{{- fail (printf "mesh.waypoints namespace %q is not in the mesh; waypoints need an enrolled namespace" .) -}}
{{- end -}}
{{- end -}}

{{- $scraper := $v.tenantScraper.namespace -}}
{{- if not (and (hasKey $v.namespaces $scraper) (index $v.namespaces $scraper).mesh) -}}
{{- fail (printf "tenantScraper.namespace %q must be a platform namespace marked mesh: true" $scraper) -}}
{{- end -}}

{{- range $v.apps.namespaces -}}
{{- if not (hasPrefix "apps-" .) -}}
{{- fail (printf "apps.namespaces entry %q must start with apps-" .) -}}
{{- end -}}
{{- if hasKey $v.namespaces . -}}
{{- fail (printf "apps.namespaces entry %q collides with a platform namespace" .) -}}
{{- end -}}
{{- end -}}

{{- range $ns, $cfg := $v.namespaces -}}
{{- if not (has $cfg.psa (list "privileged" "baseline" "restricted")) -}}
{{- fail (printf "namespaces.%s.psa must be privileged, baseline or restricted" $ns) -}}
{{- end -}}
{{- end -}}

{{- $t := $v.observability.tracing -}}
{{- if not (has $t.mode (list "off" "sampled" "full")) -}}
{{- fail (printf "observability.tracing.mode must be off, sampled or full, got %q" $t.mode) -}}
{{- end -}}
{{- if or (lt (float64 $t.samplePercent) 0.0) (gt (float64 $t.samplePercent) 100.0) -}}
{{- fail "observability.tracing.samplePercent must be between 0 and 100" -}}
{{- end -}}
{{- if or (lt (float64 $t.collectorSamplePercent) 0.0) (gt (float64 $t.collectorSamplePercent) 100.0) -}}
{{- fail "observability.tracing.collectorSamplePercent must be between 0 and 100" -}}
{{- end -}}

{{- if not (has $v.policy.kyverno.mode (list "audit" "enforce")) -}}
{{- fail (printf "policy.kyverno.mode must be audit or enforce, got %q" $v.policy.kyverno.mode) -}}
{{- end -}}

{{- if not (has $v.ui.exposure (list "none" "iap")) -}}
{{- fail (printf "ui.exposure must be none or iap, got %q" $v.ui.exposure) -}}
{{- end -}}

{{- if not (has $v.alerting.receiver.type (list "none" "slack" "pagerduty" "webhook")) -}}
{{- fail (printf "alerting.receiver.type must be none, slack, pagerduty or webhook, got %q" $v.alerting.receiver.type) -}}
{{- end -}}

{{- /* Component dependencies */ -}}
{{- $c := $v.components -}}
{{- if and $c.ingress.enabled (not $c.istio.enabled) -}}
{{- fail "components.ingress requires components.istio" -}}
{{- end -}}
{{- if and (or $c.ingress.enabled $c.metrics.enabled) (not $c.externalSecrets.enabled) -}}
{{- fail "components.ingress and components.metrics read secrets through External Secrets: enable components.externalSecrets" -}}
{{- end -}}
{{- if and $v.alerting.enabled (not $c.metrics.enabled) -}}
{{- fail "alerting requires components.metrics" -}}
{{- end -}}
{{- if and (or $v.observability.kiali.enabled $v.observability.slo.enabled $v.observability.apiMetrics.obi.enabled) (not $c.metrics.enabled) -}}
{{- fail "observability.kiali, observability.slo and observability.apiMetrics.obi require components.metrics" -}}
{{- end -}}
{{- if and $v.observability.kiali.enabled (not $c.istio.enabled) -}}
{{- fail "observability.kiali requires components.istio" -}}
{{- end -}}
{{- if and (eq $v.ui.exposure "iap") (not $c.ingress.enabled) -}}
{{- fail "ui.exposure: iap requires components.ingress" -}}
{{- end -}}
{{- if and $c.ingress.enabled (not $v.edge.domain) $v.gitops.repoURL -}}
{{- fail "edge.domain is empty: the cluster secret must carry the domain annotation (layer 3)" -}}
{{- end -}}
{{- end -}}
