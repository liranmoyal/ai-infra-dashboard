#!/usr/bin/env bash
# Carry every image into a closed network on disk, digests unchanged. Needs only skopeo (RHEL: dnf install skopeo).
#   connected side:  tools/images.sh save ./images          (registry.redhat.io: skopeo login registry.redhat.io first;
#                    OpenShift takes oauth-proxy and oc from its release: SKIP_REDHAT=1 saves only the other 3)
#   copy ./images and this repo (or the release tarball) in, then on the closed side:
#   closed side:     tools/images.sh load ./images REGISTRY (skopeo login REGISTRY first; TLS_VERIFY=false for plain http)
# Images land as REGISTRY/<path without the source registry>:<tag>, the mapping of --registry and global.imageRegistry.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
images=${IMAGES:-$here/images.txt}
[ -f "$images" ] || images=$here/charts/ai-infra-dashboard/images.txt  # a git checkout keeps it in the chart
usage() { sed -n '2,7p' "$0" >&2; exit 2; }
cmd=${1:-}; dir=${2:-}; reg=${3:-}
[ -n "$dir" ] || usage
command -v skopeo >/dev/null || { echo "skopeo not found (RHEL: dnf install skopeo)" >&2; exit 1; }
[ "$cmd" != save ] || mkdir -p "$dir"

n=0
while read -r img; do
  [ -n "$img" ] || continue
  [[ ${SKIP_REDHAT:-} != 1 || $img != registry.redhat.io/* ]] || continue
  ref=${img%@*} digest=${img#*@}
  repo=${ref%:*} tag=${ref##*:}
  path=${repo#*/}
  case $cmd in
    save)
      skopeo copy -q --all --preserve-digests "docker://$repo@$digest" "dir:$dir/${path//\//_}" ;;
    load)
      [ -n "$reg" ] || usage
      dest=docker://$reg/$path:$tag
      skopeo copy -q --all --preserve-digests --dest-tls-verify="${TLS_VERIFY:-true}" "dir:$dir/${path//\//_}" "$dest"
      got=sha256:$(skopeo inspect --raw --tls-verify="${TLS_VERIFY:-true}" "$dest" | sha256sum | cut -d' ' -f1)
      [ "$got" = "$digest" ] || { echo "digest of $dest is $got, wanted $digest" >&2; exit 1; } ;;
    *) usage ;;
  esac
  n=$((n + 1)); echo "$cmd: $img"
done <"$images"
echo "$cmd: $n images done${reg:+, into $reg}"
