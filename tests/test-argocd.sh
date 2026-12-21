#!/usr/bin/env bash
# Render every Argo CD overlay (one Application, and one per chart) and check what each Application points at.
# Also renders the charts the Applications name, the way Argo CD does (helm template, no cluster).
set -euo pipefail
cd "$(dirname "$0")/.."
fail() { echo "test-argocd: $*" >&2; exit 1; }
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
cp -R deploy/argocd "$tmp/"
n=0
for layout in base base-split; do
  for o in "$tmp"/argocd/overlays/*/; do
    flavor=$(basename "$o")
    [ "$layout" = base ] || sed -i.bak 's#\.\./\.\./base  #../../base-split#' "$o/kustomization.yaml"
    out=$(kubectl kustomize "$o") || fail "$flavor ($layout) does not render"
    ! grep -q SET-IN-SITE-YAML <<<"$out" || fail "$flavor ($layout): a site.yaml value did not reach an Application"
    ! grep -q '^kind: ConfigMap' <<<"$out" || fail "$flavor ($layout): site.yaml is rendered, it must stay local-config"
    apps=$(grep -c '^kind: Application$' <<<"$out")
    [ "$apps" = "$([ "$layout" = base ] && echo 1 || echo 2)" ] || fail "$flavor ($layout): $apps Applications"
    has() { grep -q "$1" <<<"$out"; }
    case $flavor in
      openshift-*) if ! { has '^  namespace: openshift-gitops$' && has 'kind: ClusterRole$'; }; then
                     fail "$flavor: Applications must be in openshift-gitops with the deployer ClusterRole"; fi ;;
      kubernetes-*) if ! { has '^  namespace: argocd$' && has 'platform: kubernetes' && ! has 'kind: ClusterRole$'; }; then
                     fail "$flavor: Applications must be in argocd with platform kubernetes"; fi ;;
    esac
    case $flavor in
      *-git) if ! { has '    path: charts/' && ! has '    chart: '; }; then fail "$flavor: Git source needs path, not chart"; fi ;;
      *-oci) if ! { has '    chart: ' && ! has '    path: '; }; then fail "$flavor: OCI source needs chart, not path"; fi ;;
    esac
    if command -v kubeconform >/dev/null; then kubeconform -strict -ignore-missing-schemas -summary - <<<"$out" >/dev/null; fi
    n=$((n + 1))
    mv "$o/kustomization.yaml.bak" "$o/kustomization.yaml" 2>/dev/null || true
  done
done
# Every chart an Application names must render offline (Argo CD runs helm template; lookup is empty there).
# On a copy: helm dependency build writes into charts/<chart>/charts.
cp -R charts "$tmp/charts"
for chart in ai-infra-dashboard ai-platform-addons ai-platform; do
  c="$tmp/charts/$chart"
  if [ ! -f "$c/Chart.yaml" ]; then echo "test-argocd: charts/$chart not there yet, skipped"; continue; fi
  if grep -q '^dependencies:' "$c/Chart.yaml"; then  # file:// dependencies: update works offline too
    helm dependency build "$c" >/dev/null 2>&1 || helm dependency update "$c" >/dev/null
  fi
  for p in openshift kubernetes; do
    if [ "$chart" = ai-platform ]; then set -- --set global.platform="$p" --set ai-infra-dashboard.grafana.adminSecret=grafana-admin
    else set -- --set platform="$p" --set grafana.adminSecret=grafana-admin; fi
    helm template aid "$c" -n ai-infra-monitoring "$@" >/dev/null || fail "charts/$chart does not render ($p)"
  done
done
echo "argocd overlays render: $n"
