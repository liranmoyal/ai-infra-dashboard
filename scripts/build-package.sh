#!/usr/bin/env bash
# Build ai-infra-dashboard-<version>.tar.gz and the Helm chart ai-infra-dashboard-<chart version>.tgz (each with a
# .sha256) for the closed network. Makes no network calls.
# The content is `git archive` of HEAD, never the working tree, so uncommitted or untracked files cannot ship.
# images.txt = every image in the rendered base and overlays, pinned by digest; the build fails otherwise.
# The image blobs themselves are not bundled: mirror images.txt (see docs/install.md).
set -euo pipefail
cd "$(dirname "$0")/.."

version=$(git describe --tags --always)
if [ -n "$(git status --porcelain)" ]; then
  echo "build-package: uncommitted changes are NOT in the package (built from HEAD, $version)" >&2
fi
name=ai-infra-dashboard-$version
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
mkdir "$stage/$name"

# Sandbox-only developer scripts stay out (they target the sandbox cluster; the README does not use them).
git archive --format=tar HEAD -- install.sh manifests dashboards rules tools README.md LICENSE docs/promql-guide.md docs/runbooks.md \
  docs/install.md docs/operations.md docs/limitations.md docs/architecture.md docs/addons.md docs/argocd.md \
  charts/ai-platform-addons deploy/argocd \
  ':(exclude)tools/sandbox.sh' ':(exclude)tools/operators.sh' ':(exclude)tools/capture-dcgm.sh' |
  tar -x -C "$stage/$name"

images=$(for d in "$stage/$name"/manifests/base "$stage/$name"/manifests/overlays/*/; do
  kubectl kustomize --load-restrictor=LoadRestrictionsNone "$d"
done | sed -nE 's/^[[:space:]]*(-[[:space:]]+)?image:[[:space:]]*"?([^"[:space:]]+)"?.*/\2/p' | sort -u)
[ -n "$images" ] || { echo "no images found in rendered manifests" >&2; exit 1; }
unpinned=$(grep -v '@sha256:[0-9a-f]\{64\}$' <<<"$images" || true)
[ -z "$unpinned" ] || { echo "images not pinned by digest:" >&2; echo "$unpinned" >&2; exit 1; }
echo "$images" >"$stage/$name/images.txt"

rm -f ai-infra-dashboard-*.tar.gz ai-infra-dashboard-*.tar.gz.sha256
COPYFILE_DISABLE=1 tar -czf "$name.tar.gz" -C "$stage" "$name"
if command -v sha256sum >/dev/null 2>&1; then sha256sum "$name.tar.gz"; else shasum -a 256 "$name.tar.gz"; fi >"$name.tar.gz.sha256"
echo "$name.tar.gz: $(wc -l <"$stage/$name/images.txt" | tr -d ' ') images, $(du -h "$name.tar.gz" | cut -f1); checksum in $name.tar.gz.sha256"

# Helm chart, also from HEAD. Chart versions must be SemVer: v1.2.0 -> 1.2.0, untagged commit abc1234 -> 0.0.0-gabc1234.
chart_version=${version#v}
[[ $chart_version =~ ^[0-9]+\.[0-9]+\.[0-9]+ ]] || chart_version=0.0.0-g$version
git archive --format=tar HEAD -- charts/ai-infra-dashboard | tar -x -C "$stage"
rm -f ai-infra-dashboard-*.tgz ai-infra-dashboard-*.tgz.sha256
helm package "$stage/charts/ai-infra-dashboard" --version "$chart_version" --app-version "$version" >/dev/null
chart=ai-infra-dashboard-$chart_version.tgz
if command -v sha256sum >/dev/null 2>&1; then sha256sum "$chart"; else shasum -a 256 "$chart"; fi >"$chart.sha256"
echo "$chart: Helm chart, $(du -h "$chart" | cut -f1); checksum in $chart.sha256"

# Bot add-on and the umbrella (stack + add-ons from one values file); file:// dependencies, so this works offline.
git archive --format=tar HEAD -- charts/ai-platform charts/ai-platform-addons | tar -x -C "$stage"
helm dependency build "$stage/charts/ai-platform" >/dev/null
for c in ai-platform-addons ai-platform; do
  rm -f "$c"-[0-9]*.tgz "$c"-[0-9]*.tgz.sha256
  helm package "$stage/charts/$c" --version "$chart_version" --app-version "$version" >/dev/null
  pkg=$c-$chart_version.tgz
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$pkg"; else shasum -a 256 "$pkg"; fi >"$pkg.sha256"
  echo "$pkg: Helm chart, $(du -h "$pkg" | cut -f1); checksum in $pkg.sha256"
done
