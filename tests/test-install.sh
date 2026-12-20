#!/usr/bin/env bash
# Offline checks for install.sh: syntax, shellcheck, and --dry-run against a stub oc
# (tests/fixtures/install/bin/oc) and, for --platform kubernetes, a stub kubectl (tests/fixtures/install/k8s-bin). Runs on a copy, so a real manifests/overlays/site is never touched.
set -u
cd "$(dirname "$0")/.." || exit 1
fail=0
check() { if "$@"; then echo "ok: $*"; else echo "FAIL: $*"; fail=1; fi; }
images() { sed -nE 's/^[[:space:]]*(-[[:space:]]+)?image:[[:space:]]*"?([^"[:space:]]+)"?.*/\2/p' "$1" | sort -u; }

check bash -n install.sh
if command -v shellcheck >/dev/null; then check shellcheck install.sh tests/fixtures/install/bin/oc tests/fixtures/install/k8s-bin/kubectl; fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/repo"
cp -R install.sh manifests rules dashboards "$tmp/repo/"
rm -rf "$tmp/repo/manifests/overlays/site"
run() { PATH="$PWD/tests/fixtures/install/bin:$PATH" "$tmp/repo/install.sh" --dry-run "$@" 2>"$tmp/err"; }
real_kubectl=$(command -v kubectl)
run_k8s() { REAL_KUBECTL=$real_kubectl PATH="$PWD/tests/fixtures/install/k8s-bin:$PWD/tests/fixtures/install/bin:$PATH" \
  "$tmp/repo/install.sh" --dry-run "$@" 2>"$tmp/err"; }

# Defaults: the default storage class is detected and replaces the shipped gp3-csi.
run >"$tmp/plain.yaml"; rc=$?
check test "$rc" -eq 0
check grep -q "storage class: fast-sc" "$tmp/err"
check test "$(grep -c 'storageClassName: fast-sc' "$tmp/plain.yaml")" -eq 2
check grep -q "no LokiStack" "$tmp/err"
check test "$(grep -c 'kind: CronJob' "$tmp/plain.yaml")" -eq 0
# OpenShift detected from the route API; the dcgm-exporter job follows the detected GPU Operator namespace.
check grep -q "platform: openshift" "$tmp/err"
check grep -q "kind: Route" "$tmp/plain.yaml"
check test "$(grep -c 'names: \[gpu-operator\]' "$tmp/plain.yaml")" -eq 1
# GPU namespaces without a client label: one line each with the label command; the requester is offered when it is a
# valid label value. Labelled and CPU-only namespaces are not listed.
check grep -q "team-b (requester: alice)  ->  oc label namespace team-b client=alice" "$tmp/err"
check grep -q "team-c (requester: kube:admin)  ->  oc label namespace team-c client=<team>" "$tmp/err"
check test "$(grep -c -e 'namespace without client label: team-a' -e 'label: web' "$tmp/err")" -eq 0
FAKE_ALL_LABELED=1 run >/dev/null
check grep -q "all GPU namespaces have a client" "$tmp/err"

# All overrides: no shipped PARAM default is left, every image is rewritten, the backup CronJob is in.
reg=reg.example:5000/mirror
run --registry "$reg" --alertmanager alertmanager:9093 --with-backup >"$tmp/all.yaml"; rc=$?
check test "$rc" -eq 0
check test "$(grep -c 'kind: CronJob' "$tmp/all.yaml")" -eq 1
check grep -q "SNAPSHOT_CLASS: example-vsc" "$tmp/all.yaml"
for shipped in 'targets: \[\]' 'openshift-kueue-operator' 'gp3-csi' 'csi-aws-vsc' 'kueue.x-k8s.io, version: v1beta2'; do
  check test "$(grep -c "$shipped" "$tmp/all.yaml")" -eq 0
done
check test "$(grep -c -- '- targets: \[alertmanager:9093\]' "$tmp/all.yaml")" -eq 2
check grep -q 'names: \[kueue-system\]' "$tmp/all.yaml"
check grep -q 'names: \[litellm-gw\] # PARAM LiteLLM namespace' "$tmp/all.yaml"
check grep -q 'names: \[maas-kuadrant\] # PARAM Kuadrant' "$tmp/all.yaml"
# images.txt names: what build-package.sh lists for the agg-backup overlay, moved under $reg.
for o in openshift agg-backup; do kubectl kustomize --load-restrictor=LoadRestrictionsNone "manifests/overlays/$o"; done >"$tmp/upstream.yaml"
images "$tmp/upstream.yaml" | while read -r img; do echo "$reg/${img#*/}"; done | sort >"$tmp/want"
images "$tmp/all.yaml" >"$tmp/got"
check test -s "$tmp/want"
check diff "$tmp/want" "$tmp/got"
check bash tests/check-manifests.sh "$tmp/all.yaml"

# --with-profiling: the metrics ConfigMap goes to the GPU Operator namespace, the ClusterPolicy patch is announced.
run --with-profiling >"$tmp/prof.yaml"; rc=$?
check test "$rc" -eq 0
check grep -q "namespace: gpu-operator" "$tmp/prof.yaml"
check grep -q "would patch ClusterPolicy gpu-cluster-policy" "$tmp/err"
# A metrics ConfigMap someone else set on the ClusterPolicy is never replaced.
FAKE_DCGM_CONFIG=site-metrics run --with-profiling >/dev/null; rc=$?
check test "$rc" -ne 0
check grep -q "already uses DCGM metrics ConfigMap 'site-metrics'" "$tmp/err"
# MaaS gateway: maas-default-gateway wins over another *maas* Gateway; its namespace and name go to the scrape job.
FAKE_MAAS_GW=1 run >"$tmp/gw.yaml"
check grep -q "MaaS gateway: gw-ns/maas-default-gateway" "$tmp/err"
check test "$(grep -c 'names: \[gw-ns\]' "$tmp/gw.yaml")" -eq 1

# Kubernetes: no OpenShift objects, Grafana's own login, kubectl in every hint, the Secret is announced.
run_k8s --platform kubernetes >"$tmp/k8s.yaml"; rc=$?
check test "$rc" -eq 0
check grep -q "platform: kubernetes" "$tmp/err"
check test "$(grep -cE 'route\.openshift\.io|service\.beta\.openshift\.io|name: oauth-proxy' "$tmp/k8s.yaml")" -eq 0
check grep -q "name: grafana-admin" "$tmp/k8s.yaml"
check test "$(grep -c 'kind: Ingress' "$tmp/k8s.yaml")" -eq 0
check grep -q "would create Secret grafana-admin" "$tmp/err"
check grep -q "team-b  ->  kubectl label namespace team-b client=<team>" "$tmp/err"
check bash tests/check-manifests.sh "$tmp/k8s.yaml"
# Detected without --platform when the route API is missing; Ingress and backup on Kubernetes.
FAKE_K8S=1 run_k8s --ingress-host grafana.example.org --with-backup >"$tmp/k8s-all.yaml"; rc=$?
check test "$rc" -eq 0
check grep -q "platform: kubernetes" "$tmp/err"
check grep -q "host: grafana.example.org" "$tmp/k8s-all.yaml"
check grep -q "runAsUser: 65534" <(sed -n '/kind: CronJob/,/^---/p' "$tmp/k8s-all.yaml")
run --ingress-host grafana.example.org >/dev/null; rc=$?
check test "$rc" -ne 0
check grep -q "is for --platform kubernetes" "$tmp/err"

# Failures: one clear line each.
FAKE_NO_DEFAULT_SC=1 run >/dev/null; rc=$?
check test "$rc" -ne 0
check grep -q -- "pass --storage-class" "$tmp/err"
FAKE_NO_DEFAULT_SC=1 run --storage-class slow-sc >/dev/null; rc=$?
check test "$rc" -eq 0
run --storage-class nope >/dev/null; rc=$?
check test "$rc" -ne 0
check grep -q "storage class 'nope' not found" "$tmp/err"
run --alertmanager 'x]; evil' >/dev/null; rc=$?
check test "$rc" -ne 0

exit "$fail"
