{{/* Image reference from (list $ .Values.images.<key>): global.imageRegistry replaces the registry host
     (REG/<path without the source registry>, as tools/images.sh load); tag and digest stay. */}}
{{- define "addons.platform" -}}{{ .Values.global.platform | default .Values.platform | default "openshift" }}{{- end }}

{{- define "addons.image" -}}
{{- $root := index . 0 }}{{- $img := index . 1 }}
{{- $repo := $img.repository }}
{{- with $root.Values.global.imageRegistry }}{{- $repo = printf "%s/%s" (trimSuffix "/" .) (regexReplaceAll "^[^/]+/" $repo "") }}{{- end }}
{{- $repo }}{{- with $img.tag }}:{{ . }}{{- end }}{{- with $img.digest }}@{{ . }}{{- end }}
{{- end }}

{{/* A Secret value, base64: kept from the live Secret on upgrade, else generated. (list $ namespace name key generated) */}}
{{- define "addons.secretValue" -}}
{{- $s := lookup "v1" "Secret" (index . 1) (index . 2) }}
{{- if and $s $s.data (hasKey $s.data (index . 3)) }}{{ index $s.data (index . 3) }}{{- else }}{{ index . 4 | b64enc }}{{- end }}
{{- end }}

{{/* Pod-level: imagePullSecrets, and on Kubernetes the image's user and fsGroup. (list $ podSecurityContextKey) */}}
{{- define "addons.podSpec" -}}
{{- $root := index . 0 }}
{{- with $root.Values.global.imagePullSecrets | default $root.Values.imagePullSecrets }}
imagePullSecrets: {{ toYaml . | nindent 2 }}
{{- end }}
{{- if eq (include "addons.platform" $root) "kubernetes" }}
securityContext: {{ toYaml (index $root.Values.podSecurityContext (index . 1)) | nindent 2 }}
{{- end }}
{{- end }}

{{/* Container securityContext that passes the OpenShift restricted SCC and Kubernetes "restricted". */}}
{{- define "addons.containerSecurity" -}}
securityContext:
  allowPrivilegeEscalation: false
  capabilities: {drop: [ALL]}
  runAsNonRoot: true
  seccompProfile: {type: RuntimeDefault}
{{- end }}

{{/* Namespace kept on uninstall when create is true. (list $ namespaceValue labels) */}}
{{- define "addons.namespace" -}}
{{- if (index . 1).create }}
apiVersion: v1
kind: Namespace
metadata:
  name: {{ (index . 1).name }}
  annotations: {helm.sh/resource-policy: keep}
{{- with index . 2 }}
  labels: {{ toYaml . | nindent 4 }}
{{- end }}
---
{{- end }}
{{- end }}

{{/* PVC kept on uninstall. (list $ namespace name size) */}}
{{- define "addons.pvc" -}}
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: {{ index . 2 }}
  namespace: {{ index . 1 }}
  annotations: {helm.sh/resource-policy: keep}
spec:
  accessModes: [ReadWriteOnce]
  {{- with (index . 0).Values.storageClass }}
  storageClassName: {{ . }}
  {{- end }}
  resources:
    requests:
      storage: {{ index . 3 }}
{{- end }}

{{/* Postgres for one component. (list $ namespace secretName database) */}}
{{- define "addons.postgres" -}}
{{- $root := index . 0 }}{{- $ns := index . 1 }}
{{ include "addons.pvc" (list $root $ns "postgres" "1Gi") }}
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
  namespace: {{ $ns }}
spec:
  replicas: 1
  strategy: {type: Recreate}
  selector:
    matchLabels: {app: postgres}
  template:
    metadata:
      labels: {app: postgres}
    spec:
      {{- include "addons.podSpec" (list $root "postgres") | nindent 6 }}
      containers:
        - name: postgres
          image: {{ include "addons.image" (list $root $root.Values.images.postgres) }}
          env:
            - {name: POSTGRESQL_USER, value: {{ index . 3 }}}
            - {name: POSTGRESQL_DATABASE, value: {{ index . 3 }}}
            - name: POSTGRESQL_PASSWORD
              valueFrom: {secretKeyRef: {name: {{ index . 2 }}, key: db-password}}
          ports: [{containerPort: 5432}]
          readinessProbe:
            exec: {command: [/usr/libexec/check-container]}
          resources:
            requests: {cpu: 50m, memory: 128Mi}
            limits: {memory: 512Mi}
          {{- include "addons.containerSecurity" . | nindent 10 }}
          volumeMounts: [{name: data, mountPath: /var/lib/pgsql/data}]
      volumes:
        - name: data
          persistentVolumeClaim: {claimName: postgres}
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: {{ $ns }}
spec:
  selector: {app: postgres}
  ports: [{port: 5432}]
{{- end }}

{{/* Route (openshift) or Ingress (kubernetes) for a Service port named http. (list $ namespace service port host) */}}
{{- define "addons.expose" -}}
{{- $root := index . 0 }}{{- $host := index . 4 }}
{{- if eq (include "addons.platform" $root) "openshift" }}
apiVersion: route.openshift.io/v1
kind: Route
metadata:
  name: {{ index . 2 }}
  namespace: {{ index . 1 }}
spec:
  {{- with $host }}
  host: {{ . }}
  {{- end }}
  to: {kind: Service, name: {{ index . 2 }}}
  port: {targetPort: http}
  tls: {termination: edge, insecureEdgeTerminationPolicy: Redirect}
{{- else }}
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: {{ index . 2 }}
  namespace: {{ index . 1 }}
spec:
  {{- with $root.Values.ingress.className }}
  ingressClassName: {{ . }}
  {{- end }}
  {{- with $root.Values.ingress.tlsSecret }}
  tls: [{secretName: {{ . }}{{ with $host }}, hosts: [{{ . }}]{{ end }}}]
  {{- end }}
  rules:
    - {{- with $host }}
      host: {{ . }}
      {{- end }}
      http:
        paths:
          - path: /
            pathType: Prefix
            backend: {service: {name: {{ index . 2 }}, port: {number: {{ index . 3 }}}}}
{{- end }}
{{- end }}
