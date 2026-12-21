#!/usr/bin/env bash
# Check the rendered platform overlays: both Prometheus configs pass promtool, every image is pinned, and each
# platform gets only its own sign-in objects.
# Usage: tests/check-manifests.sh [rendered.yaml]   (default: render manifests/overlays/openshift and kubernetes)
set -euo pipefail

if [ $# -eq 0 ]; then
  if [ ! -f manifests/base/kustomization.yaml ]; then
    echo "check-manifests: manifests/base/kustomization.yaml missing" >&2; exit 1
  fi
  # Every rule file and dashboard must be listed in the content component, or it is silently not deployed.
  content=manifests/base/content/kustomization.yaml
  grep -qxE ' *- content' manifests/base/kustomization.yaml || { echo "check-manifests: content component not enabled" >&2; exit 1; }
  for f in rules/*.rules.yaml rules/agg/*.rules.yaml dashboards/*.json; do
    [ -e "$f" ] || continue
    grep -qxF "      - ../../../$f" "$content" || { echo "check-manifests: $f not listed in $content" >&2; exit 1; }
  done
  # The OpenShift data sources are the base ones plus the service CA lines and the OpenShift-only block.
  ds_strip() { sed '/# OpenShift only/,/# PARAM external Alertmanager/d' "$1" | grep -v -e tlsAuthWithCACert -e tlsCACert -e '^ *# '; }
  diff <(ds_strip manifests/base/config/datasources.yaml) <(ds_strip manifests/overlays/openshift/datasources.yaml) >/dev/null ||
    { echo "check-manifests: overlays/openshift/datasources.yaml drifted from base/config/datasources.yaml" >&2; exit 1; }
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  for p in openshift kubernetes; do
    kubectl kustomize --load-restrictor=LoadRestrictionsNone "manifests/overlays/$p" >"$tmp/$p.yaml"
  done
  for want in 'name: oauth-proxy' 'kind: Route' 'service.beta.openshift.io/serving-cert-secret-name' 'openshift-service-ca.crt'; do
    grep -q "$want" "$tmp/openshift.yaml" || { echo "check-manifests: openshift render has no '$want'" >&2; exit 1; }
  done
  if grep -nE 'route\.openshift\.io|service\.beta\.openshift\.io|serviceaccounts\.openshift\.io|oauth-proxy|service-ca' "$tmp/kubernetes.yaml" | grep -v '^[0-9]*: *#' >&2; then
    echo "check-manifests: kubernetes render has OpenShift-only objects (above)" >&2; exit 1
  fi
  grep -q 'name: grafana-admin' "$tmp/kubernetes.yaml" || { echo "check-manifests: kubernetes Grafana does not read Secret grafana-admin" >&2; exit 1; }
  # Grafana's openshift-monitoring and alertmanager data sources: the token Secret, and the RoleBinding must stay in
  # openshift-monitoring (the overlay's namespace field would move it; a replacement moves it back).
  for want in 'uid: openshift-monitoring' 'uid: alertmanager' 'name: grafana-token' 'name: cluster-monitoring-view'; do
    grep -q "$want" "$tmp/openshift.yaml" || { echo "check-manifests: openshift render has no '$want'" >&2; exit 1; }
  done
  grep -q 'namespace: openshift-monitoring' <<<"$(grep -A1 '^  name: ai-infra-monitoring-grafana-alertmanager-view$' "$tmp/openshift.yaml")" ||
    { echo "check-manifests: RoleBinding ai-infra-monitoring-grafana-alertmanager-view is not in openshift-monitoring" >&2; exit 1; }
  for p in openshift kubernetes; do bash "$0" "$tmp/$p.yaml"; done
  exit 0
fi
render=$(cat "$1")

# Images: need a tag or a digest, and never the tag latest.
bad=0
for img in $(printf '%s\n' "$render" | sed -n 's/^[ -]*image: *//p' | tr -d "\"'" | sort -u); do
  last=${img##*/}
  if [[ $img != *@sha256:* && $last != *:* ]]; then
    echo "check-manifests: image without tag or digest: $img" >&2; bad=1
  fi
  if [[ ${last%%@*} == *:latest ]]; then
    echo "check-manifests: image uses latest: $img" >&2; bad=1
  fi
done
[ "$bad" = 0 ] || exit 1

# Print the prometheus.yml key of the ConfigMap whose name starts with $1- (kustomize puts data before metadata).
extract() {
  printf '%s\n' "$render" | awk -v want="  name: $1-" '
    function flush() { if (hit) printf "%s", body; body = ""; hit = 0; blk = 0 }
    /^---$/ { flush(); next }
    index($0, want) == 1 { hit = 1 }
    blk && /^    / { body = body substr($0, 5) "\n"; next }
    blk && /^$/ { body = body "\n"; next }
    { blk = 0 }
    $0 == "  prometheus.yml: |" { blk = 1 }
    END { flush() }'
}

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for name in prometheus-raw prometheus-agg; do
  extract "$name-config" >"$tmp/$name.yml"
  if [ ! -s "$tmp/$name.yml" ]; then
    echo "check-manifests: no prometheus.yml in ConfigMap $name-config" >&2; exit 1
  fi
  # --syntax-only: the service account token file exists only inside the pod.
  promtool check config --syntax-only "$tmp/$name.yml"
done
# Both Prometheus send alerts to the same Alertmanager: their alerting blocks (comments aside) must match.
alerting() { sed -n '/^alerting:/,/^[a-z]/p' "$1" | grep -v -e '^[a-z_]*:$' -e '^ *#' -e '^$'; }
if ! diff <(alerting "$tmp/prometheus-raw.yml") <(alerting "$tmp/prometheus-agg.yml") >/dev/null; then
  echo "check-manifests: alerting blocks of prometheus-raw.yml and prometheus-agg.yml differ" >&2; exit 1
fi
echo "${1##*/}: Prometheus configs valid, images pinned"
