#!/usr/bin/env bash
# Check charts/ai-infra-dashboard against the kustomize manifests it is generated from (tools/gen-chart.py):
#  1. helm lint for both platforms, with and without backup;
#  2. helm template with the default values = the kustomize render of the same overlays (minus the Namespace,
#     plus the chart's own Secret grafana-admin; ConfigMap hash suffixes ignored), so the chart cannot
#     drift from manifests/, rules/ or dashboards/;
#  3. global.imageRegistry rewrites every image, and images.txt / the oc-mirror example list exactly the images used;
#  4. non-default values (no Kueue job, an Alertmanager) still give valid Prometheus configs (tests/check-manifests.sh).
set -euo pipefail
cd "$(dirname "$0")/.."
chart=charts/ai-infra-dashboard
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
fail() { echo "check-chart: $*" >&2; echo "check-chart: regenerate with 'make chart' if manifests/, rules/ or dashboards/ changed" >&2; exit 1; }

# Canonical form of a render, independent of YAML style and of the kustomize version: helm's fromYaml | toJson turns
# each document into JSON; python drops the objects only one side has, ignores ConfigMap hash suffixes and sorts.
mkdir -p "$tmp/json/templates"
printf 'apiVersion: v2\nname: json\nversion: 0.1.0\n' >"$tmp/json/Chart.yaml"
cat >"$tmp/json/templates/out.yaml" <<'EOF'
{{- range regexSplit "(?m)^---[ \t]*$" (.Files.Get "in.yaml") -1 }}{{ if trim . }}
# {{ fromYaml . | toJson }}
{{- end }}{{ end }}
EOF
normalize() {  # file -> file.norm
  cp "$1" "$tmp/json/in.yaml"
  helm template j "$tmp/json" | sed -n 's/^# {/{/p' | python3 -I -c '
import json, re, sys
objs = []
for line in sys.stdin:
    o = json.loads(line)
    if list(o) == ["Error"]:
        sys.exit("check-chart: YAML error: " + o["Error"])
    kind, name = o.get("kind"), o.get("metadata", {}).get("name")
    if kind == "ConfigMap":  # chart-only annotation on hashed ConfigMaps (tools/gen-chart.py)
        o["metadata"].get("annotations", {}).pop("helm.sh/resource-policy", None)
        if not o["metadata"].get("annotations", 1): del o["metadata"]["annotations"]
    if not o or kind == "Namespace" or kind == "Secret" and name == "grafana-admin":
        continue  # Namespace: helm --create-namespace; the two Secrets: chart only (install.sh creates them)
    objs.append(json.dumps(o, indent=1, sort_keys=True))
if len(objs) < 30:
    sys.exit("check-chart: only %d objects parsed" % len(objs))
text = "\n---\n".join(objs)
for base in {o["metadata"]["name"][:-11] for o in map(json.loads, objs)
             if o["kind"] == "ConfigMap" and re.search(r"-[a-z0-9]{10}$", o["metadata"]["name"])}:
    text = re.sub(r"\b%s-[a-z0-9]{10}\b" % re.escape(base), base + "-HASH", text)
print("\n---\n".join(sorted(text.split("\n---\n"))))' >"$1.norm"
}

for p in openshift kubernetes; do
  for b in "" backup; do
    set=(--set "platform=$p")
    [ "$p" = kubernetes ] || set+=(--set alertmanager=none)  # the kustomize overlays send alerts nowhere
    [ -z "$b" ] || set+=(--set backup.enabled=true --set backup.snapshotClass=x)
    helm lint --strict "$chart" "${set[@]}" >"$tmp/lint" 2>&1 || { cat "$tmp/lint" >&2; fail "helm lint $p $b failed"; }

    # Defaults, except the two values with no platform-neutral default: the base's storage class and snapshot class.
    set+=(--set storageClass=gp3-csi)
    [ -z "$b" ] || set+=(--set backup.snapshotClass=csi-aws-vsc)
    helm template aid "$chart" -n ai-infra-monitoring "${set[@]}" >"$tmp/helm-$p$b.yaml"
    python3 -I tools/gen-chart.py --render $p $b >"$tmp/kust-$p$b.yaml"
    normalize "$tmp/helm-$p$b.yaml"; normalize "$tmp/kust-$p$b.yaml"
    diff -u "$tmp/kust-$p$b.yaml.norm" "$tmp/helm-$p$b.yaml.norm" | head -40 >&2 ||
      fail "helm template ($p $b) differs from the kustomize render (above: - kustomize, + helm)"
  done
done
# Every ConfigMap is named by a hash and must survive an upgrade that renames it (old pods may still mount it).
[ "$(grep -c '^kind: ConfigMap$' "$tmp/helm-kubernetesbackup.yaml")" -eq "$(grep -c 'helm.sh/resource-policy: keep' "$tmp/helm-kubernetesbackup.yaml")" ] ||
  fail "a ConfigMap lacks helm.sh/resource-policy: keep"
echo "chart: helm lint ok; helm template = kustomize render (openshift, kubernetes, with and without backup)"

# Mirror: every image moves to the mirror, and no public registry name is left anywhere in the output.
images() { sed -nE 's/^[[:space:]]*(-[[:space:]]+)?image:[[:space:]]*"?([^"[:space:]]+)"?.*/\2/p' "$@" | sort -u; }
all=(--set backup.enabled=true --set backup.snapshotClass=x --set ingress.host=grafana.test)
helm template aid "$chart" "${all[@]}" >"$tmp/all.yaml"
helm template aid "$chart" "${all[@]}" --set platform=kubernetes >>"$tmp/all.yaml"
images "$tmp/all.yaml" | diff -u "$chart/images.txt" - >&2 || fail "$chart/images.txt does not list the images the chart uses"
while read -r img; do
  repo=${img%@*}; [[ ${repo##*/} != *:* ]] || repo=${repo%:*}  # oc-mirror gets repo@digest
  grep -qxF "    - name: $repo@${img#*@}" examples/airgap/imageset-config.yaml || fail "examples/airgap/imageset-config.yaml misses $img"
done <"$chart/images.txt"
# Also the non-default paths (no Kueue job, an Alertmanager): valid Prometheus configs (tests/check-manifests.sh).
mirror=(--set global.imageRegistry=mirror.local:5000 --set kueue.enabled=false --set alertmanager=am:9093 "${all[@]}")
for p in openshift kubernetes; do
  helm template aid "$chart" "${mirror[@]}" --set platform=$p >"$tmp/mirror-$p.yaml"
  bash tests/check-manifests.sh "$tmp/mirror-$p.yaml" >/dev/null
  cat "$tmp/mirror-$p.yaml" >>"$tmp/mirror.yaml"
done
[ "$(images "$tmp/mirror.yaml" | wc -l)" -eq "$(wc -l <"$chart/images.txt")" ] || fail "mirror render lost images"
if images "$tmp/mirror.yaml" | grep -v '^mirror\.local:5000/'; then fail "images above are not on the mirror"; fi
if grep -nE 'docker\.io|quay\.io|registry\.k8s\.io|registry\.redhat\.io' "$tmp/mirror.yaml" | cut -c1-160 >&2; then
  fail "public registry names left in the mirror render (above)"
fi
echo "chart: global.imageRegistry moves all $(wc -l <"$chart/images.txt" | tr -d ' ') images; images.txt and the oc-mirror example match"

# Main chart options: namespace, SCC (openshift only) and remote write render, and the Prometheus configs stay valid.
opts=(--set namespace.create=true --set openshift.scc.create=true --set 'remoteWrite.secrets={rw}'
      --set 'remoteWrite.agg[0].url=https://central.test/api/v1/write'
      --set 'remoteWrite.raw[0].url=https://thanos.test/api/v1/receive' --set storageClass=x
      --set 'alertmanager=openshift\,am.test:9093')
helm lint --strict "$chart" "${opts[@]}" >"$tmp/lint" 2>&1 || { cat "$tmp/lint" >&2; fail "helm lint with options failed"; }
helm template aid "$chart" -n mon "${opts[@]}" >"$tmp/opts.yaml"
bash tests/check-manifests.sh "$tmp/opts.yaml" >/dev/null
grep -q '^kind: Namespace$' "$tmp/opts.yaml" || fail "namespace.create renders no Namespace"
grep -q '^kind: SecurityContextConstraints$' "$tmp/opts.yaml" || fail "openshift.scc.create renders no SCC"
grep -q 'url: https://central.test/api/v1/write' "$tmp/opts.yaml" || fail "remoteWrite.agg missing from Prometheus B"
grep -q 'url: https://thanos.test/api/v1/receive' "$tmp/opts.yaml" || fail "remoteWrite.raw missing from Prometheus A"
[ "$(grep -c 'secretName: rw$' "$tmp/opts.yaml")" -eq 2 ] || fail "remoteWrite.secrets not mounted in both Prometheus"
# alertmanager=openshift,HOST:PORT: both Prometheus send to both; Grafana gets the built-in and the external one.
[ "$(grep -c 'targets: \[am.test:9093\]$' "$tmp/opts.yaml")" -eq 2 ] || fail "alertmanager HOST:PORT not in both Prometheus"
[ "$(grep -c 'targets: \[alertmanager-main.openshift-monitoring.svc:9094\]$' "$tmp/opts.yaml")" -eq 2 ] ||
  fail "alertmanager=openshift not in both Prometheus"
grep -q '^  name: mon-prometheus-alertmanager-edit$' "$tmp/opts.yaml" || fail "alertmanager=openshift renders no RoleBinding"
[ "$(grep -c 'mountPath: /var/run/secrets/openshift-alertmanager$' "$tmp/opts.yaml")" -eq 2 ] ||
  fail "alertmanager=openshift: token volume not in both Prometheus"
for uid in openshift-monitoring alertmanager alertmanager-external; do
  grep -q "^        uid: $uid$" "$tmp/opts.yaml" || fail "Grafana data source $uid missing (openshift)"
done
grep -q '^        url: http://am.test:9093$' "$tmp/opts.yaml" || fail "external Alertmanager data source has the wrong URL"
helm template aid "$chart" "${opts[@]}" --set global.platform=kubernetes >"$tmp/opts-k8s.yaml"
if grep -qE '^kind: (SecurityContextConstraints|Route)$' "$tmp/opts-k8s.yaml"; then fail "global.platform=kubernetes still renders an SCC or Route"; fi
if grep -qE 'alertmanager-main|openshift-monitoring|alertmanager-external' "$tmp/opts-k8s.yaml"; then
  fail "global.platform=kubernetes still renders OpenShift monitoring pieces"
fi
grep -q '^        uid: alertmanager$' "$tmp/opts-k8s.yaml" || fail "Grafana data source alertmanager missing (kubernetes)"
# alertmanager defaults and forms: empty = the built-in one on OpenShift, none on Kubernetes; none = off;
# HOST -> HOST:9093, http://HOST:PORT/path -> HOST:PORT, NAMESPACE/SERVICE -> SERVICE.NAMESPACE.svc:9093.
am_targets() { helm template aid "$chart" --set storageClass=x "$@" | grep -oE -- '- targets: \[[^]]+\]$' | grep -vE 'localhost|prometheus-agg|kube-state' | sort -u | paste -sd'|' - || true; }  # Alertmanager targets only
ocp='- targets: [alertmanager-main.openshift-monitoring.svc:9094]'
[ "$(am_targets --set platform=openshift)" = "$ocp" ] || fail "alertmanager empty on OpenShift is not the built-in one"
[ -z "$(am_targets --set platform=openshift --set alertmanager=none)" ] || fail "alertmanager=none still sends"
[ -z "$(am_targets --set platform=kubernetes)" ] || fail "alertmanager empty on Kubernetes is not none"
for f in "am.corp=am.corp:9093" "http://am.corp:9095/x=am.corp:9095" "mon/am=am.mon.svc:9093" "mon/am:9094=am.mon.svc:9094"; do
  [ "$(am_targets --set platform=kubernetes --set "alertmanager=${f%%=*}")" = "- targets: [${f#*=}]" ] ||
    fail "alertmanager=${f%%=*} does not give ${f#*=}"
done
# https://HOST -> its own "scheme: https" entry, port 443 by default; Grafana's data source keeps https.
helm template aid "$chart" --set storageClass=x --set platform=kubernetes --set alertmanager=https://am.corp >"$tmp/am-tls.yaml"
[ "$(grep -c -- '- targets: \[am.corp:443\]$' "$tmp/am-tls.yaml")" -eq 2 ] || fail "alertmanager=https://am.corp is not am.corp:443 in A and B"
[ "$(grep -c -- '- scheme: https$' "$tmp/am-tls.yaml")" -eq 2 ] || fail "https Alertmanager entry has no scheme: https"
grep -q '^        url: https://am.corp:443$' "$tmp/am-tls.yaml" || fail "https Alertmanager data source URL wrong"
echo "chart: namespace, SCC, remote write, alertmanager and global.platform options render valid configs"

# Umbrella charts/ai-platform, offline (file:// dependencies): production defaults = monitoring stack + /llm bot;
# values-sandbox.yaml adds LiteLLM, Mattermost and the simulators.
umbrella=charts/ai-platform
helm dependency build "$umbrella" >/dev/null
names() { awk -v k="$2" '$0 == "kind: " k {f=1} f && /^  name:/ {print $2; f=0}' "$1" | sort -u | tr '\n' ' '; }
for p in openshift kubernetes; do
  for v in prod sandbox; do
    vals=(--set "global.platform=$p"); [ "$v" = prod ] || vals+=(-f "$umbrella/values-sandbox.yaml")
    helm lint --strict "$umbrella" "${vals[@]}" >"$tmp/lint" 2>&1 || { cat "$tmp/lint" >&2; fail "helm lint $umbrella $p $v failed"; }
    helm template aid "$umbrella" -n ai-infra-monitoring "${vals[@]}" >"$tmp/umbrella-$p-$v.yaml"
  done
  [ "$(names "$tmp/umbrella-$p-prod.yaml" Namespace)" = "ai-infra-monitoring llm-budget-bot " ] || fail "umbrella prod ($p) namespaces: $(names "$tmp/umbrella-$p-prod.yaml" Namespace)"
  [ "$(names "$tmp/umbrella-$p-prod.yaml" Deployment)" = "grafana kube-state-metrics llm-budget-bot " ] ||
    fail "umbrella prod ($p) Deployments: $(names "$tmp/umbrella-$p-prod.yaml" Deployment)"
  for ns in ai-infra-monitoring litellm mattermost; do
    [[ " $(names "$tmp/umbrella-$p-sandbox.yaml" Namespace)" == *" $ns "* ]] || fail "umbrella sandbox ($p) does not create namespace $ns"
  done
done
grep -q '^kind: Route$' "$tmp/umbrella-openshift-sandbox.yaml" || fail "umbrella openshift renders no Route"
if grep -q '^kind: Route$' "$tmp/umbrella-kubernetes-sandbox.yaml"; then fail "global.platform=kubernetes does not reach both charts"; fi
helm template aid "$umbrella" -f "$umbrella/values-sandbox.yaml" --set global.imageRegistry=mirror.local:5000 >"$tmp/umbrella-mirror.yaml"
if images "$tmp/umbrella-mirror.yaml" | grep -v '^mirror\.local:5000/'; then fail "umbrella images above are not on the mirror"; fi
echo "chart: umbrella $umbrella renders production (stack + bot) and sandbox values for openshift and kubernetes; all images mirrored"
