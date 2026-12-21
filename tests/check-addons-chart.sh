#!/usr/bin/env bash
# Check charts/ai-platform-addons:
#  1. the embedded scripts in files/ are the ones in examples/ (cp examples/<dir>/<name>.py into files/ to sync);
#  2. helm lint and helm template: prod defaults (bot only), values-sandbox.yaml on OpenShift, everything on Kubernetes;
#  3. every rendered image is pinned and listed in images.txt; global.imageRegistry rewrites them all;
#  4. LiteLLM prices stay YAML floats (1.0e-06, not 1e-06, which Python's YAML reads as a string);
#  5. kubeconform validates the renders when it is installed.
set -euo pipefail
cd "$(dirname "$0")/.."
chart=charts/ai-platform-addons
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
fail() { echo "check-addons-chart: $*" >&2; exit 1; }

for f in mattermost/llm-budget-bot llm-sim/sim lifecycle/lifecycle; do
  cmp -s "examples/$f.py" "$chart/files/${f#*/}.py" || fail "$chart/files/${f#*/}.py differs from examples/$f.py"
done

prod=(--set bot.litellmUrl=https://litellm.internal)
all=(-f "$chart/values-sandbox.yaml" --set global.platform=kubernetes --set global.imageRegistry=mirror.local:5000
  --set bot.caBundle.configMap=ca --set bot.expose.enabled=true --set bot.expose.host=bot.example.com)
helm lint --quiet "$chart" "${prod[@]}" >/dev/null
helm lint --quiet "$chart" -f "$chart/values-sandbox.yaml" >/dev/null
helm lint --quiet "$chart" "${all[@]}" >/dev/null
helm template t "$chart" "${prod[@]}" >"$tmp/prod.yaml"
helm template t "$chart" -f "$chart/values-sandbox.yaml" >"$tmp/sandbox.yaml"
helm template t "$chart" "${all[@]}" >"$tmp/all.yaml"
helm template t "$chart" >/dev/null  # Argo CD and charts/ai-platform render the defaults

kinds=$(grep '^kind:' "$tmp/prod.yaml" | sort | tr '\n' ' ')
[ "$kinds" = "kind: ConfigMap kind: Deployment kind: Namespace kind: Service " ] || fail "prod defaults render: $kinds"
grep -q 'name: LITELLM_URL, value: "https://litellm.internal"' "$tmp/prod.yaml" || fail "bot.litellmUrl not used"
! grep -q '^kind: Secret' "$tmp/prod.yaml" || fail "the bot Secret must never be generated"
grep -q '^kind: Route' "$tmp/sandbox.yaml" || fail "openshift render has no Route"
! grep -q 'runAsUser' "$tmp/sandbox.yaml" || fail "openshift render sets runAsUser (the restricted SCC picks it)"
grep -q '^kind: Ingress' "$tmp/all.yaml" || fail "kubernetes render has no Ingress"
grep -q 'fsGroup: 26' "$tmp/all.yaml" || fail "kubernetes render has no fsGroup"
grep -q 'SSL_CERT_FILE' "$tmp/all.yaml" || fail "bot.caBundle sets no SSL_CERT_FILE"

images() { grep -ohE '(image|value): "?[a-z0-9.-]+(:[0-9]+)?/[^ "]+@sha256:[0-9a-f]{64}' "$@" | sed -E 's/^[a-z]+: "?//' | sort -u; }
images "$tmp/sandbox.yaml" "$tmp/prod.yaml" >"$tmp/used"
! grep -v '@sha256:' <(grep 'image:' "$tmp/sandbox.yaml") >/dev/null || fail "an image is not pinned by digest"
diff "$tmp/used" <(sort -u "$chart/images.txt") >/dev/null || fail "images.txt differs from the rendered images:
$(diff "$tmp/used" <(sort -u "$chart/images.txt"))"
! grep -v 'mirror.local:5000/' <(grep 'image:' "$tmp/all.yaml") >/dev/null || fail "global.imageRegistry did not rewrite every image"
sed 's#^[a-z0-9.-]*/#mirror.local:5000/#' "$tmp/used" | sort | diff - <(images "$tmp/all.yaml") >/dev/null ||
  fail "global.imageRegistry changed a path, tag or digest"

grep -qE 'input_cost_per_token: 1\.0e-0?6' "$tmp/sandbox.yaml" || fail "LiteLLM price is not a float"
! grep -qE '_per_token: -?[0-9]+e' "$tmp/sandbox.yaml" || fail "LiteLLM price renders as 1e-06 (a string to Python)"

if command -v kubeconform >/dev/null; then
  kubeconform -strict -ignore-missing-schemas -summary "$tmp"/*.yaml
fi
echo "check-addons-chart: ok"
