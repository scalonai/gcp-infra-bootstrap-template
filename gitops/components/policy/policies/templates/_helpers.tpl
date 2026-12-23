{{/* CEL condition: true when the named object (CEL expression `obj`) is in a GKE-managed namespace. */}}
{{- define "policies.isSystemNamespace" -}}
{{- $root := index . 0 -}}
{{- $nameExpr := index . 1 -}}
({{ $nameExpr }} in {{ toJson $root.Values.systemNamespaces.names }}
{{- range $root.Values.systemNamespaces.prefixes }} || {{ $nameExpr }}.startsWith({{ toJson . }}){{ end }})
{{- end -}}

{{/* validationActions for general policies. */}}
{{- define "policies.generalActions" -}}
{{- if eq .Values.general.mode "enforce" -}}[Deny]{{- else if eq .Values.general.mode "audit" -}}[Audit]
{{- else -}}{{- fail (printf "general.mode must be audit or enforce, got %q" .Values.general.mode) -}}
{{- end -}}
{{- end -}}

{{/* failurePolicy for general policies. Audit-only policies fail open, so they never block a request,
even while Kyverno is down. */}}
{{- define "policies.generalFailurePolicy" -}}
{{- if eq .Values.general.mode "enforce" -}}Fail{{- else -}}Ignore{{- end -}}
{{- end -}}

{{- define "policies.labels" -}}
app.kubernetes.io/part-of: platform
app.kubernetes.io/managed-by: argocd
{{- end -}}

{{/* All containers of a Pod, as a CEL expression. */}}
{{- define "policies.allContainers" -}}
object.spec.containers + (has(object.spec.initContainers) ? object.spec.initContainers : []) + (has(object.spec.ephemeralContainers) ? object.spec.ephemeralContainers : [])
{{- end -}}
