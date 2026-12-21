#!/usr/bin/env bash
# Extract the newest tarball in an empty dir, render manifests/overlays/openshift offline, and check that every
# rendered image is pinned by digest and listed in images.txt. Usage: check-package.sh [tarball]
set -euo pipefail
cd "$(dirname "$0")/.."
tgz=$(realpath "${1:-$(find . -maxdepth 1 -name "ai-infra-dashboard-*.tar.gz" -print -quit)}")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
[ -f "$tgz.sha256" ] || { echo "FAIL: $tgz.sha256 missing" >&2; exit 1; }
if command -v sha256sum >/dev/null 2>&1; then sum=sha256sum; else sum="shasum -a 256"; fi
(cd "$(dirname "$tgz")" && $sum -c "$(basename "$tgz").sha256" >/dev/null) || { echo "FAIL: checksum of $tgz does not match" >&2; exit 1; }
tar -xzf "$tgz" -C "$tmp"
root=$(echo "$tmp"/ai-infra-dashboard-*)

for p in install.sh manifests dashboards rules tools docs/promql-guide.md docs/runbooks.md docs/install.md docs/operations.md docs/limitations.md images.txt README.md charts/ai-platform-addons deploy/argocd; do
  [ -e "$root/$p" ] || { echo "FAIL: $p missing from tarball" >&2; exit 1; }
done
[ -x "$root/install.sh" ] || { echo "FAIL: install.sh is not executable in the tarball" >&2; exit 1; }
for p in .claude .superpowers examples fixtures tests tools/sandbox.sh tools/operators.sh tools/capture-dcgm.sh; do
  [ ! -e "$root/$p" ] || { echo "FAIL: $p must not be in the tarball" >&2; exit 1; }
done

# No network: macOS sandbox profile when available; otherwise dead proxies and an empty kubeconfig.
render=(env HOME="$tmp" KUBECONFIG=/dev/null http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9
        kubectl kustomize --load-restrictor=LoadRestrictionsNone "$root/manifests/overlays/openshift")
if command -v sandbox-exec >/dev/null 2>&1; then
  render=(sandbox-exec -p '(version 1)(allow default)(deny network*)' "${render[@]}")
fi
"${render[@]}" >"$tmp/rendered.yaml"

sed -nE 's/^[[:space:]]*(-[[:space:]]+)?image:[[:space:]]*"?([^"[:space:]]+)"?.*/\2/p' "$tmp/rendered.yaml" | sort -u >"$tmp/used"
[ -s "$tmp/used" ] || { echo "FAIL: no images rendered" >&2; exit 1; }
while read -r img; do
  [[ $img =~ @sha256:[0-9a-f]{64}$ ]] || { echo "FAIL: $img not pinned by digest" >&2; exit 1; }
  grep -qxF "$img" "$root/images.txt" || { echo "FAIL: $img not in images.txt" >&2; exit 1; }
done <"$tmp/used"

# The chart: checksum, and it renders offline with the images of images.txt.
chart=$(find . -maxdepth 1 -name "ai-infra-dashboard-*.tgz" -print -quit)
if [ -z "$chart" ] || [ ! -f "$chart.sha256" ]; then echo "FAIL: chart ai-infra-dashboard-*.tgz or its .sha256 missing" >&2; exit 1; fi
$sum -c "$chart.sha256" >/dev/null || { echo "FAIL: checksum of $chart does not match" >&2; exit 1; }
helm template aid "$chart" --set backup.enabled=true --set backup.snapshotClass=x >"$tmp/chart.yaml"
sed -nE 's/^[[:space:]]*(-[[:space:]]+)?image:[[:space:]]*"?([^"[:space:]]+)"?.*/\2/p' "$tmp/chart.yaml" | sort -u | while read -r img; do
  grep -qxF "$img" "$root/images.txt" || { echo "FAIL: chart image $img not in images.txt" >&2; exit 1; }
done
echo "package ok: $(wc -l <"$tmp/used" | tr -d ' ') rendered images, all pinned and in images.txt; chart $chart renders"
