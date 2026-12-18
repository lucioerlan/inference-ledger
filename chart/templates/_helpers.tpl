{{- define "ledger.name" -}}
{{- printf "%s-inference-ledger" .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- define "ledger.labels" -}}
app.kubernetes.io/name: inference-ledger
app.kubernetes.io/instance: {{ .Release.Name | quote }}
{{- end -}}
