#!/usr/bin/env bash
# Carry every image into a closed network on disk, digests unchanged. Needs skopeo (RHEL: dnf install skopeo), or
# else oc (`oc image mirror`, also the bundled bin/<os>-<arch>/oc); load with the tool that saved (it is detected).
#   connected side:  tools/images.sh save ./images          (registry.redhat.io: skopeo login registry.redhat.io first;
#                    OpenShift takes oauth-proxy and oc from its release: SKIP_REDHAT=1 saves only the other 3)
#   copy ./images and this repo (or the release tarball) in, then on the closed side:
#   closed side:     tools/images.sh load ./images REGISTRY (skopeo login REGISTRY, or for oc: podman login /
#                    oc registry login --registry REGISTRY, first; TLS_VERIFY=false for plain http)
# Images land as REGISTRY/<path without the source registry>:<tag>, the mapping of --registry and global.imageRegistry.
# Add-ons chart (charts/ai-platform-addons): ADDONS=bot adds the budget bot's image, ADDONS=1 all add-on images;
# load takes whatever was saved and skips Red Hat and add-on images that are not there.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
images=${IMAGES:-$here/images.txt}
[ -f "$images" ] || images=$here/charts/ai-infra-dashboard/images.txt  # a git checkout keeps it in the chart
usage() { sed -n '2,11p' "$0" >&2; exit 2; }
cmd=${1:-}; dir=${2:-}; reg=${3:-}
[ -n "$dir" ] || usage
# The bundled binaries next to the repo (prod folder: bin/ beside the unpacked tarball), after the system ones.
os=$(uname -s | tr '[:upper:]' '[:lower:]') arch=$(uname -m)
case $arch in x86_64) arch=amd64 ;; aarch64) arch=arm64 ;; esac
for b in "$here/bin/$os-$arch" "$here/../bin/$os-$arch"; do [ ! -d "$b" ] || PATH="$PATH:$b"; done
# skopeo keeps one dir: per image; oc image mirror keeps a registry tree (v2/) under the directory.
if [ "$cmd" = load ] && [ -d "$dir/v2" ]; then tool=oc
elif [ "$cmd" = load ] && [ -n "$(ls -A "$dir" 2>/dev/null)" ]; then tool=skopeo
elif command -v skopeo >/dev/null; then tool=skopeo
else tool=oc; fi
command -v "$tool" >/dev/null || { echo "$tool not found: install skopeo (RHEL: dnf install skopeo) or put oc on PATH (or in bin/$os-$arch)" >&2; exit 1; }
echo "$cmd: with $tool" >&2
[ "$cmd" != save ] || mkdir -p "$dir"
insecure=false; [ "${TLS_VERIFY:-true}" != false ] || insecure=true

addons=$here/charts/ai-platform-addons/images.txt
[[ ${ADDONS:-0} == 0 || -f $addons ]] || { echo "ADDONS: $addons not found" >&2; exit 1; }
case ${ADDONS:-} in
  0) list() { cat "$images"; } ;;
  # load: the add-on images too; those not saved are skipped below
  '') if [ "$cmd" = load ] && [ -f "$addons" ]; then list() { cat "$images" "$addons"; }; else list() { cat "$images"; }; fi ;;
  bot) list() { cat "$images"; grep '/ubi9/python-' "$addons"; } ;;
  *) list() { cat "$images" "$addons"; } ;;
esac

n=0
while read -r img; do
  [ -n "$img" ] || continue
  [[ ${SKIP_REDHAT:-} != 1 || $img != registry.redhat.io/* ]] || continue
  ref=${img%@*} digest=${img#*@}
  repo=${ref%:*} tag=${ref##*:}
  path=${repo#*/}
  case $cmd in
    save)
      if [ "$tool" = skopeo ]; then skopeo copy -q --all --preserve-digests "docker://$repo@$digest" "dir:$dir/${path//\//_}"
      else oc image mirror --keep-manifest-list=true --filter-by-os='.*' --dir "$dir" "$repo@$digest" "file://$path:$tag"; fi ;;
    load)
      [ -n "$reg" ] || usage
      saved=$dir/${path//\//_}; [ "$tool" = skopeo ] || saved=$dir/v2/$path
      # not saved on purpose: SKIP_REDHAT=1 (OpenShift takes them from its release) or an add-on left out
      if [ ! -e "$saved" ] && { [[ $img == registry.redhat.io/* ]] || ! grep -qxF "$img" "$images"; }; then
        echo "load: skipped $img (not in $dir)" >&2; continue
      fi
      if [ "$tool" = skopeo ]; then
        dest=docker://$reg/$path:$tag
        skopeo copy -q --all --preserve-digests --dest-tls-verify="${TLS_VERIFY:-true}" "dir:$dir/${path//\//_}" "$dest"
        got=sha256:$(skopeo inspect --raw --tls-verify="${TLS_VERIFY:-true}" "$dest" | sha256sum | cut -d' ' -f1)
      else
        dest=$reg/$path:$tag
        oc image mirror --keep-manifest-list=true --filter-by-os='.*' --insecure="$insecure" --from-dir "$dir" "file://$path:$tag" "$dest"
        # the manifest list digest (listDigest) of a multi-arch image, else the image digest
        got=$(oc image info --filter-by-os=linux/amd64 --insecure="$insecure" -o json "$dest" |
          grep -oE "\"(listDigest|digest)\": \"$digest\"" | grep -oE 'sha256:[0-9a-f]+' | head -n1 || true)
      fi
      [ "$got" = "$digest" ] || { echo "digest of $dest is ${got:-different}, wanted $digest" >&2; exit 1; } ;;
    *) usage ;;
  esac
  n=$((n + 1)); echo "$cmd: $img"
done < <(list | sort -u)
echo "$cmd: $n images done${reg:+, into $reg}"
