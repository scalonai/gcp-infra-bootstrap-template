{{/* Port the load balancer uses to reach the Istio ingress gateway pods. */}}
{{- define "edge.backendPort" -}}
{{- if .Values.backendTls.enabled }}443{{ else }}80{{ end -}}
{{- end -}}

{{/* Gateway port of the platform UIs. Only the IAP backend service sends traffic to it (ui.yaml). */}}
{{- define "edge.uiPort" -}}
{{- if .Values.backendTls.enabled }}8443{{ else }}8080{{ end -}}
{{- end -}}

{{- define "edge.uiHosts" -}}
{{- $hosts := list -}}
{{- range .Values.ui.hosts -}}
{{- if .enabled -}}{{- $hosts = append $hosts . -}}{{- end -}}
{{- end -}}
{{- toJson $hosts -}}
{{- end -}}
