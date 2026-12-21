{{/* openshift or kubernetes: global.platform (set once in the ai-platform umbrella chart) wins over platform. */}}
{{- define "aid.platform" -}}
{{- (.Values.global).platform | default .Values.platform }}
{{- end }}

{{/* alertmanager, normalised: empty = openshift on OpenShift (the built-in alertmanager-main), none on Kubernetes;
     "none" = off. Each other entry may be HOST, HOST:PORT, NAMESPACE/SERVICE[:PORT] or http://HOST[:PORT][/path];
     it becomes HOST:PORT, port 9093 when none is given. Same rules as install.sh (am_norm). */}}
{{- define "aid.amList" -}}
{{- $raw := .Values.alertmanager | default "" | nospace }}
{{- if and (not $raw) (eq (include "aid.platform" .) "openshift") }}{{ $raw = "openshift" }}{{ end }}
{{- $out := list }}
{{- range splitList "," $raw }}
{{- $e := . }}
{{- if or (eq $e "openshift") (regexMatch "^https?://" $e) (contains "/" $e) (and $e (ne $e "none")) }}
{{- if regexMatch "^https://" $e }}{{ $e = regexReplaceAll "^https://([^/]+).*$" $e "${1}" }}{{- if not (contains ":" $e) }}{{ $e = printf "%s:443" $e }}{{ end }}{{ $e = printf "https://%s" $e }}
{{- else if regexMatch "^http://" $e }}{{ $e = regexReplaceAll "^http://([^/]+).*$" $e "${1}" }}
{{- else if contains "/" $e }}{{ $e = regexReplaceAll "^([^/]+)/([^/:]+)(:[0-9]+)?$" $e "${2}.${1}.svc${3}" }}{{ end }}
{{- if and (ne $e "openshift") (not (contains ":" $e)) }}{{ $e = printf "%s:9093" $e }}{{ end }}
{{- $out = append $out $e }}
{{- end }}
{{- end }}
{{- join "," $out }}
{{- end }}

{{/* The HOST:PORT entries of aid.amList, ", "-separated (empty if none). */}}
{{- define "aid.amTargets" -}}
{{- $out := list }}{{- range splitList "," (include "aid.amList" .) }}
{{- if and . (ne . "openshift") (not (hasPrefix "https://" .)) }}{{ $out = append $out . }}{{ end }}{{ end }}
{{- join ", " $out }}
{{- end }}

{{/* The https://HOST:PORT entries of aid.amList without the scheme, ", "-separated (empty if none). */}}
{{- define "aid.amTlsTargets" -}}
{{- $out := list }}{{- range splitList "," (include "aid.amList" .) }}
{{- if hasPrefix "https://" . }}{{ $out = append $out (trimPrefix "https://" .) }}{{ end }}{{ end }}
{{- join ", " $out }}
{{- end }}

{{/* URL of the first other Alertmanager for Grafana: the first http one, else the first https one. */}}
{{- define "aid.amDsUrl" -}}
{{- with include "aid.amTargets" . | splitList ", " | first }}http://{{ . }}
{{- else }}{{ with include "aid.amTlsTargets" . | splitList ", " | first }}https://{{ . }}{{ end }}{{ end }}
{{- end }}

{{/* "true" (else empty) when aid.amList has openshift, the built-in alertmanager-main, on OpenShift. */}}
{{- define "aid.amOpenShift" -}}
{{- if and (eq (include "aid.platform" .) "openshift") (has "openshift" (splitList "," (include "aid.amList" .))) }}true{{ end }}
{{- end }}

{{/* Image reference from (list $ .Values.images.<key>): global.imageRegistry replaces the registry host
     (REG/<path without the source registry>, as install.sh --registry and oc-mirror); tag and digest stay. */}}
{{- define "aid.image" -}}
{{- $root := index . 0 }}{{- $img := index . 1 }}
{{- $repo := $img.repository }}
{{- with $root.Values.global.imageRegistry }}{{- $repo = printf "%s/%s" (trimSuffix "/" .) (regexReplaceAll "^[^/]+/" $repo "") }}{{- end }}
{{- with include "aid.releaseImage" . }}{{ . }}{{- else }}
{{- $repo }}{{- with $img.tag }}:{{ . }}{{- end }}{{- with $img.digest }}@{{ . }}{{- end }}
{{- end }}
{{- end }}

{{/* openshift + releaseImages: a third list element names an openshift/ image stream tag; its release image
     (already mirrored with the cluster) wins over the pinned one. lookup is empty in helm template. */}}
{{- define "aid.releaseImage" -}}
{{- $root := index . 0 }}
{{- if and (gt (len .) 2) $root.Values.releaseImages (eq (include "aid.platform" $root) "openshift") ($root.Capabilities.APIVersions.Has "image.openshift.io/v1/ImageStreamTag") }}
{{- $ref := dig "image" "dockerImageReference" "" (lookup "image.openshift.io/v1" "ImageStreamTag" "openshift" (index . 2)) }}
{{- if contains "@sha256:" $ref }}{{ $ref }}{{ end }}
{{- end }}
{{- end }}

{{/* MaaS gateway namespace/name: maas.gateway, else maas-default-gateway, else the first Gateway named *maas*. */}}
{{- define "aid.maasGateway" -}}
{{- $gw := .Values.maas.gateway }}
{{- if and (not $gw) (.Capabilities.APIVersions.Has "gateway.networking.k8s.io/v1/Gateway") }}
{{- range (lookup "gateway.networking.k8s.io/v1" "Gateway" "" "").items }}
{{- $n := printf "%s/%s" .metadata.namespace .metadata.name }}
{{- if eq .metadata.name "maas-default-gateway" }}{{ $gw = $n }}{{ else if and (not $gw) (contains "maas" (lower .metadata.name)) }}{{ $gw = $n }}{{ end }}
{{- end }}
{{- end }}
{{- $gw | default "openshift-ingress/maas-default-gateway" }}
{{- end }}
