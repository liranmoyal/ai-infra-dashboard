#!/usr/bin/env bash
# Offline checks for install.sh: syntax, shellcheck, and --dry-run against a stub oc
# (tests/fixtures/install/bin/oc) and, for --platform kubernetes, a stub kubectl (tests/fixtures/install/k8s-bin). Runs on a copy, so a real manifests/overlays/site is never touched.
set -u
cd "$(dirname "$0")/.." || exit 1
fail=0
check() { if "$@"; then echo "ok: $*"; else echo "FAIL: $*"; fail=1; fi; }
images() { sed -nE 's/^[[:space:]]*(-[[:space:]]+)?image:[[:space:]]*"?([^"[:space:]]+)"?.*/\2/p' "$1" | sort -u; }

check bash -n install.sh
if command -v shellcheck >/dev/null; then check shellcheck -x install.sh tools/site-config.sh tools/images.sh tests/fixtures/install/bin/oc tests/fixtures/install/k8s-bin/kubectl; fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/repo"
mkdir -p "$tmp/repo/tools" "$tmp/repo/charts"
cp -R install.sh manifests rules dashboards "$tmp/repo/"
cp tools/site-config.sh "$tmp/repo/tools/"
cp -R charts/ai-platform-addons "$tmp/repo/charts/"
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

# Alertmanager: on OpenShift the built-in one by default, none = off, a host without port gets :9093,
# URL and NAMESPACE/SERVICE forms; the wizard is offered other Alertmanager Services (not the platform's).
am=alertmanager-main.openshift-monitoring.svc:9094
run >"$tmp/am.yaml"; check test "$(grep -c -- "- targets: \[$am\]" "$tmp/am.yaml")" -eq 2
run --alertmanager none >"$tmp/am.yaml"; check test "$(grep -c -- "- targets: \[$am\]" "$tmp/am.yaml")" -eq 0
check test "$(grep -c -- '- targets: \[\]' "$tmp/am.yaml")" -eq 2
run --alertmanager am.corp >"$tmp/am.yaml"; check test "$(grep -c -- '- targets: \[am.corp:9093\]' "$tmp/am.yaml")" -eq 2
check test "$(grep -c -- "- targets: \[$am\]" "$tmp/am.yaml")" -eq 0
run --alertmanager http://am.corp:9095/x >"$tmp/am.yaml"; check test "$(grep -c -- '- targets: \[am.corp:9095\]' "$tmp/am.yaml")" -eq 2
run --alertmanager https://am.corp >"$tmp/am.yaml"; check test "$(grep -c -- '- targets: \[am.corp:443\]' "$tmp/am.yaml")" -eq 2
check test "$(grep -c -- '- scheme: https$' "$tmp/am.yaml")" -eq 2
run --alertmanager openshift,mon/alertmanager >"$tmp/am.yaml"
check test "$(grep -c -- '- targets: \[alertmanager.mon.svc:9093\]' "$tmp/am.yaml")" -eq 2
check test "$(grep -c -- "- targets: \[$am\]" "$tmp/am.yaml")" -eq 2
FAKE_K8S=1 run_k8s >"$tmp/am.yaml"; check test "$(grep -c -- "- targets: \[$am\]" "$tmp/am.yaml")" -eq 0
FAKE_AM_EXTRA=1 run >/dev/null; check grep -qx 'install: other Alertmanagers (port 9093): mon/alertmanager' "$tmp/err"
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

# Wizard (--wizard: questions without a terminal, answers piped in). A bad registry is asked again; site.env (mode 600)
# and values-site.yaml are written; remote write gets the token and CA of Secret rw-token; the bot renders into chat.
answers=$'\nbad registry!\nreg.example:5000/m\n\nopenshift,am.example:9093\nhttps://lt.example/api/v1/write\nrw-token\n\ny\nn\ny\n\n\n\n\n'
printf '%s' "$answers" | PATH="$PWD/tests/fixtures/install/bin:$PATH" "$tmp/repo/install.sh" --wizard --dry-run >"$tmp/wiz.yaml" 2>"$tmp/err"; rc=$?
check test "$rc" -eq 0
check grep -q "'bad registry!' does not match" "$tmp/err"
check grep -q "Mattermost: namespace chat" "$tmp/err"
check grep -q "built-in Alertmanager: openshift-monitoring/alertmanager-main" "$tmp/err"
check test "$(stat -c %a "$tmp/repo/site.env" 2>/dev/null || stat -f %Lp "$tmp/repo/site.env")" = 600  # GNU first: GNU stat -f means filesystem
for kv in REGISTRY=reg.example:5000/m STORAGE_CLASS=fast-sc ALERTMANAGER=openshift,am.example:9093 BACKUP=y PROFILING=n \
  BOT=y BOT_NAMESPACE=chat BOT_LITELLM_URL=http://litellm.litellm-gw.svc:4000 BOT_SECRET=llm-budget-bot REMOTE_WRITE_SECRET=rw-token; do
  check grep -qx "$kv" "$tmp/repo/site.env"
done
check grep -q 'credentials_file: /etc/prometheus/remote-write/rw-token/token' "$tmp/wiz.yaml"
check grep -q 'ca_file: /etc/prometheus/remote-write/rw-token/ca.crt' "$tmp/wiz.yaml"
check grep -q 'secretName: rw-token' "$tmp/wiz.yaml"
check grep -q 'reg.example:5000/m/ubi9/python-312' "$tmp/wiz.yaml"
check grep -q 'value: "http://litellm.litellm-gw.svc:4000"' "$tmp/wiz.yaml"
check grep -q 'imageRegistry: "reg.example:5000/m"' "$tmp/repo/values-site.yaml"
check grep -q 'existingSecret: llm-budget-bot' "$tmp/repo/values-site.yaml"
check grep -q 'secrets: \[rw-token\]' "$tmp/repo/values-site.yaml"
check grep -q 'backup: {enabled: true, snapshotClass: example-vsc}' "$tmp/repo/values-site.yaml"
helm dependency build charts/ai-platform >/dev/null
helm template aid charts/ai-platform -n ai-infra-monitoring -f "$tmp/repo/values-site.yaml" --set ai-infra-dashboard.releaseImages=false >"$tmp/umbrella.yaml"
check grep -q 'lt.example/api/v1/write' "$tmp/umbrella.yaml"
check grep -q 'mountPath: /etc/prometheus/remote-write/rw-token' "$tmp/umbrella.yaml"
# --config: the same render with no questions (stdin closed).
PATH="$PWD/tests/fixtures/install/bin:$PATH" "$tmp/repo/install.sh" --config "$tmp/repo/site.env" --dry-run >"$tmp/conf.yaml" 2>"$tmp/err" </dev/null; rc=$?
check test "$rc" -eq 0
check diff "$tmp/wiz.yaml" "$tmp/conf.yaml"
# site.env is parsed, never sourced: a value off its regex stops with the line number.
# shellcheck disable=SC2016  # the literal $( ) is the point
printf 'REGISTRY=$(touch %s/pwned)\n' "$tmp" >"$tmp/bad.env"
run --config "$tmp/bad.env" >/dev/null; rc=$?
check test "$rc" -ne 0
check grep -q "bad.env:1: REGISTRY=" "$tmp/err"
check test ! -e "$tmp/pwned"
# --non-interactive: a missing required value or Secret fails with one clear line.
FAKE_NO_DEFAULT_SC=1 run --non-interactive >/dev/null; rc=$?
check test "$rc" -ne 0
check grep -q "set STORAGE_CLASS" "$tmp/err"
printf 'BOT=y\nBOT_NAMESPACE=chat\nBOT_SECRET=nope\n' >"$tmp/bot.env"
PATH="$PWD/tests/fixtures/install/bin:$PATH" "$tmp/repo/install.sh" --config "$tmp/bot.env" --non-interactive --yes >/dev/null 2>"$tmp/err" </dev/null; rc=$?
check test "$rc" -ne 0
check grep -q "Secret chat/nope not found" "$tmp/err"
# The wizard re-asks when a Secret is missing and stops when input ends; nothing is written.
rm -f "$tmp/repo/site.env"
printf '\n\n\n\nhttps://lt.example/w\nmissing\n' | PATH="$PWD/tests/fixtures/install/bin:$PATH" "$tmp/repo/install.sh" --wizard --dry-run >/dev/null 2>"$tmp/err"; rc=$?
check test "$rc" -ne 0
check grep -q "Secret ai-infra-monitoring/missing not found" "$tmp/err"
check test ! -e "$tmp/repo/site.env"
# A version other than 4.20.x is a warning.
FAKE_OCP_VERSION=4.18.9 run >/dev/null
check grep -q "WARNING: tested on OpenShift 4.20.x, this cluster is 4.18.9" "$tmp/err"

# Bundled binaries: no oc on PATH, so bin/<os>-<arch> next to install.sh is appended and used.
os=$(uname -s | tr '[:upper:]' '[:lower:]') arch=$(uname -m)
case $arch in x86_64) arch=amd64 ;; aarch64) arch=arm64 ;; esac
mkdir -p "$tmp/sys" "$tmp/repo/bin/$os-$arch"
for t in bash python3 kubectl; do ln -s "$(command -v "$t")" "$tmp/sys/$t"; done
printf '#!/bin/sh\nexec %s/tests/fixtures/install/bin/oc "$@"\n' "$PWD" >"$tmp/repo/bin/$os-$arch/oc"
chmod +x "$tmp/repo/bin/$os-$arch/oc"
PATH="$tmp/sys:/usr/bin:/bin" "$tmp/repo/install.sh" --dry-run >/dev/null 2>"$tmp/err"; rc=$?
check test "$rc" -eq 0
check grep -q "not on PATH: oc helm: using the bundled $tmp/repo/bin/$os-$arch" "$tmp/err"
rm -rf "$tmp/repo/bin"

# tools/images.sh without skopeo: oc image mirror to disk and back, with the digest check.
mkdir -p "$tmp/img-tools" "$tmp/imgrepo/tools"
cp tools/images.sh "$tmp/imgrepo/tools/"
d=sha256:$(printf x | shasum -a 256 | cut -d' ' -f1)
echo "quay.io/org/app:1.0@$d" >"$tmp/imgrepo/images.txt"
ln -s "$(command -v bash)" "$tmp/img-tools/bash"
# system tools without skopeo (CI runners ship it in /usr/bin)
mkdir -p "$tmp/nosk"
for f in /usr/bin/* /bin/*; do n=${f##*/}; [ "$n" = skopeo ] || [ -e "$tmp/nosk/$n" ] || ln -s "$f" "$tmp/nosk/$n"; done
printf '#!/bin/sh\necho "$*" >>%s/oc.log\ncase "$*" in "image info"*) echo "  \\"listDigest\\": \\"%s\\"," ;; esac\n' "$tmp" "$d" >"$tmp/img-tools/oc"
chmod +x "$tmp/img-tools/oc"
PATH="$tmp/img-tools:$tmp/nosk" bash "$tmp/imgrepo/tools/images.sh" save "$tmp/images" >/dev/null 2>&1; rc=$?
check test "$rc" -eq 0
check grep -q "image mirror --keep-manifest-list=true --filter-by-os=.\* --dir $tmp/images quay.io/org/app@$d file://org/app:1.0" "$tmp/oc.log"
mkdir -p "$tmp/images/v2"
PATH="$tmp/img-tools:$tmp/nosk" TLS_VERIFY=false bash "$tmp/imgrepo/tools/images.sh" load "$tmp/images" mirror.local:5000 >/dev/null 2>&1; rc=$?
check test "$rc" -eq 0
check grep -q -- "--insecure=true --from-dir $tmp/images file://org/app:1.0 mirror.local:5000/org/app:1.0" "$tmp/oc.log"
# saved with SKIP_REDHAT=1: the Red Hat image is not on disk and load skips it instead of failing
echo "registry.redhat.io/openshift4/rh:1@$d" >>"$tmp/imgrepo/images.txt"
PATH="$tmp/img-tools:$tmp/nosk" TLS_VERIFY=false bash "$tmp/imgrepo/tools/images.sh" load "$tmp/images" mirror.local:5000 >/dev/null 2>"$tmp/err"; rc=$?
check test "$rc" -eq 0
check grep -q "skipped registry.redhat.io/openshift4/rh:1" "$tmp/err"
sed -i.bak "s/$d/sha256:0000/" "$tmp/img-tools/oc"
PATH="$tmp/img-tools:$tmp/nosk" bash "$tmp/imgrepo/tools/images.sh" load "$tmp/images" mirror.local:5000 >/dev/null 2>"$tmp/err"; rc=$?
check test "$rc" -ne 0
check grep -q "wanted $d" "$tmp/err"
rm -f "$tmp/img-tools/oc"
PATH="$tmp/img-tools:$tmp/nosk" bash "$tmp/imgrepo/tools/images.sh" save "$tmp/images2" >/dev/null 2>"$tmp/err"; rc=$?
check test "$rc" -ne 0
check grep -q "install skopeo" "$tmp/err"

exit "$fail"
