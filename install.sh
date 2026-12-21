#!/usr/bin/env bash
# Install or re-install the whole stack on the cluster `oc` (OpenShift) or `kubectl` (any Kubernetes) points at.
#
#   ./install.sh [--config site.env | --wizard] [--non-interactive] [--yes] [--platform openshift|kubernetes] [--ingress-host HOST] [--registry REG] [--storage-class SC]
#                [--alertmanager LIST|none] [--with-profiling] [--with-backup] [--dry-run]
#
#   --config FILE           settings from FILE (KEY=value, as the wizard writes site.env): no questions; flags win
#   --wizard                ask the questions even when stdin is not a terminal (answers piped in)
#   --non-interactive       never ask (also when stdin is not a terminal): a missing required value is an error
#   --yes                   apply without the "Apply? [y/N]" question
#   --platform P            openshift or kubernetes (default: openshift when the route.openshift.io API exists)
#   --ingress-host HOST     kubernetes only: also create an Ingress for Grafana on HOST (default: none, use port-forward)
#   --registry REG          pull the images from REG (mirrored as REG/<path without the source registry>, see images.txt)
#   --storage-class SC      storage class of the Prometheus volumes (default: the cluster's default class)
#   --alertmanager LIST     Alertmanagers that Prometheus A and B send alerts to, comma-separated. Default: on OpenShift
#                           the built-in alertmanager-main (openshift), on Kubernetes none; "none" turns alerts off.
#                           Entries: openshift, HOST (port 9093), HOST:PORT, NAMESPACE/SERVICE[:PORT], http(s)://HOST[:PORT] (https: port 443, system CAs).
#                           Grafana gets a data source for the first one that is not openshift (OpenShift always has the built-in one).
#   --with-profiling        also enable DCGM profiling fields: PATCHES the GPU Operator ClusterPolicy (DCGM exporter restarts)
#   --with-backup           also install the daily VolumeSnapshot CronJob of Prometheus B (manifests/overlays/agg-backup)
#   --dry-run               detect and render to stdout, apply nothing
#
# In a terminal, without --config or --non-interactive, a wizard asks for each setting with the detected value as
# default ([Enter] keeps it), checks each answer against a regex, saves site.env (mode 600) and values-site.yaml (the
# same settings for charts/ai-platform: Helm, Argo CD) next to install.sh, prints a summary and asks before applying.
# Only names of existing Secrets are asked for, never a secret. tools/site-config.sh has the settings and regexes.
# Missing oc, kubectl or helm: the bundled bin/<os>-<arch> next to install.sh (or one folder up) is used.
# Detected: platform, OpenShift version, the built-in Alertmanager, Thanos querier, Mattermost, LiteLLM URL, default storage class, GPU Operator namespace, Kueue namespace and API version, the LokiStack
# gateway, the LiteLLM namespace, the VolumeSnapshotClass, the Kuadrant namespace of OpenShift AI Models-as-a-Service (Limitador).
# Shipped files are never edited: each run regenerates manifests/overlays/site/ from these flags, so pass the
# same flags on every re-run (without --registry, the images point back at the public registries).
set -euo pipefail
cd "$(dirname "$0")"

NS=ai-infra-monitoring
SITE=manifests/overlays/site
REG="" SC="" AM="" PROFILING="" BACKUP="" DRY="" PLATFORM="" ING=""
CONFIG="" WIZ="" NONINT="" YES="" RW_URLS="" RW_SECRET="" BOT="" BOT_NS="" BOT_URL="" BOT_SECRET="" BOT_MODEL=""
gpu_ns="" kueue_ns="" litellm_ns=""

log() { echo "install: $*" >&2; }
die() { echo "install: ERROR: $*" >&2; exit 1; }
# shellcheck source=tools/site-config.sh
. tools/site-config.sh

# Bundled binaries (prod folder: bin/ next to install.sh or next to the unpacked tarball), after the system ones.
os=$(uname -s | tr '[:upper:]' '[:lower:]') arch=$(uname -m)
case $arch in x86_64) arch=amd64 ;; aarch64) arch=arm64 ;; esac
for b in "bin/$os-$arch" "../bin/$os-$arch"; do
  [ -d "$b" ] || continue
  missing=""; for t in oc kubectl helm; do command -v "$t" >/dev/null || missing+=" $t"; done
  [ -z "$missing" ] || { PATH="$PATH:$(cd "$b" && pwd)"; log "not on PATH:$missing: using the bundled $(cd "$b" && pwd)"; }
  break
done

while [ $# -gt 0 ]; do
  case "$1" in
    --platform) PLATFORM=${2:?--platform needs a value}; shift ;;
    --ingress-host) ING=${2:?--ingress-host needs a value}; shift ;;
    --registry) REG=${2:?--registry needs a value}; shift ;;
    --storage-class) SC=${2:?--storage-class needs a value}; shift ;;
    --alertmanager) AM=${2:?--alertmanager needs a value}; shift ;;
    --with-profiling) PROFILING=1 ;;
    --with-backup) BACKUP=1 ;;
    --dry-run) DRY=1 ;;
    --config) CONFIG=${2:?--config needs a file}; shift ;;
    --wizard) WIZ=1 ;;
    --non-interactive) NONINT=1 ;;
    --yes) YES=1 ;;
    -h | --help) sed -n '2,/^set -euo/s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) die "unknown argument '$1' (see --help)" ;;
  esac
  shift
done
[ -z "$WIZ" ] || [ -z "$NONINT" ] || die "--wizard and --non-interactive exclude each other"
[ -n "$WIZ$CONFIG$NONINT" ] || [ ! -t 0 ] || WIZ=1
[ -z "$CONFIG" ] || site_load "$CONFIG"
[ -z "$WIZ" ] || [ -n "$CONFIG" ] || [ ! -f site.env ] || { site_load site.env; log "defaults from $PWD/site.env"; }
# Values end up in YAML: allow only plain names.
[[ -z $REG || $REG =~ ^[A-Za-z0-9.:/_-]+$ ]] || die "--registry '$REG' is not a registry host[/path]"
[[ -z $SC || $SC =~ ^[a-z0-9.-]+$ ]] || die "--storage-class '$SC' is not a storage class name"
[[ -z $AM || $AM =~ ^$AM_RE(,$AM_RE)*$ ]] ||
  die "--alertmanager '$AM' is not a comma-separated list of openshift, none, HOST[:PORT], NAMESPACE/SERVICE[:PORT], http(s)://HOST[:PORT]"
# Alertmanager list -> what Prometheus needs: openshift kept, none dropped, the rest HOST:PORT (port 9093 by default).
# Same rules as the chart's aid.amList.
am_norm() {
  local e am=() IFS=,
  for e in $1; do
    case $e in
      '' | none) continue ;;
      openshift) am+=(openshift); continue ;;
      http://*) e=${e#http://}; e=${e%%/*} ;;
      https://*) e=${e#https://}; e=${e%%/*}; [[ $e == *:* ]] || e+=:443; am+=("https://$e"); continue ;;
      */*) local svc=${e#*/}; e=${svc%%:*}.${e%%/*}.svc; [[ $svc != *:* ]] || e+=:${svc#*:} ;;
    esac
    [[ $e == *:* ]] || e+=:9093
    am+=("$e")
  done
  echo "${am[*]}"
}
[[ -z $PLATFORM || $PLATFORM =~ ^(openshift|kubernetes)$ ]] || die "--platform must be openshift or kubernetes"
[[ -z $ING || $ING =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] || die "--ingress-host '$ING' is not a host name"
REG=${REG%/}

# --- Preflight -------------------------------------------------------------------------------------
if [ -z "$PLATFORM" ]; then
  probe=oc; command -v oc >/dev/null || probe=kubectl
  command -v "$probe" >/dev/null || die "neither oc nor kubectl found on PATH"
  apis=$("$probe" api-versions 2>/dev/null) || die "$probe cannot reach the cluster: log in (or set the kubeconfig context) first"
  if grep -q '^route\.openshift\.io/' <<<"$apis"; then PLATFORM=openshift; else PLATFORM=kubernetes; fi
fi
C=oc; [ "$PLATFORM" = openshift ] || C=kubectl  # the cluster CLI
log "platform: $PLATFORM (override with --platform)"
command -v "$C" >/dev/null || die "$C not found on PATH"
command -v python3 >/dev/null || die "python3 not found on PATH (used by the health check)"
if command -v kubectl >/dev/null; then K=kubectl
elif grep -q -- --load-restrictor <<<"$(oc kustomize --help 2>&1)"; then K=oc
else die "need kubectl, or an oc whose 'oc kustomize' supports --load-restrictor (this oc is too old)"; fi
render() { "$K" kustomize --load-restrictor=LoadRestrictionsNone "$1"; }

if [ "$PLATFORM" = openshift ]; then
  oc whoami >/dev/null 2>&1 || die "oc is not logged in: run 'oc login <api-url>' first"
else
  kubectl api-versions >/dev/null 2>&1 || die "kubectl cannot reach the cluster: check the kubeconfig context"
fi
"$C" auth can-i create clusterrole >/dev/null 2>&1 || die "this user cannot create ClusterRoles: the install needs cluster-admin"

# shellcheck disable=SC2034  # det_* are read by site_summary
det_PLATFORM=$PLATFORM
if [ "$PLATFORM" = openshift ]; then
  ver=$("$C" get clusterversion version -o jsonpath='{.status.desired.version}' 2>/dev/null || true)
  log "OpenShift ${ver:-version unknown}"
  [[ $ver == 4.20.* ]] || log "WARNING: tested on OpenShift 4.20.x, this cluster is ${ver:-unknown}"
  mon=$("$C" -n openshift-monitoring get svc -o name 2>/dev/null || true)
  det_ALERTMANAGER=""
  if grep -qx service/alertmanager-main <<<"$mon"; then det_ALERTMANAGER=openshift; log "built-in Alertmanager: openshift-monitoring/alertmanager-main (--alertmanager openshift)"; fi
  ! grep -qx service/thanos-querier <<<"$mon" || log "Thanos querier: openshift-monitoring/thanos-querier (Grafana data source of the cluster metrics)"
fi
# Other Alertmanagers: Services with port 9093 outside the platform monitoring (the wizard offers them).
det_AM_EXTRA=$("$C" get svc -A -o jsonpath='{range .items[*]}{.metadata.namespace}/{.metadata.name} {.spec.ports[*].port}{"\n"}{end}' 2>/dev/null |
  awk '{for (i = 2; i <= NF; i++) if ($i == 9093) { print $1; break }}' |
  grep -vE '^openshift-(user-workload-)?monitoring/|-operated$' | paste -sd, - || true)
[ -z "$det_AM_EXTRA" ] || log "other Alertmanagers (port 9093): $det_AM_EXTRA"

det_GPU_OPERATOR_NAMESPACE=$("$C" get pods -A -l app=nvidia-dcgm-exporter --field-selector=status.phase=Running \
  -o jsonpath='{.items[*].metadata.namespace}' | awk '{print $1}')
gpu_ns=${gpu_ns:-$det_GPU_OPERATOR_NAMESPACE}
if [ -n "$gpu_ns" ]; then log "GPU Operator (dcgm-exporter): namespace $gpu_ns"
else log "WARNING: no running dcgm-exporter pod (label app=nvidia-dcgm-exporter): the GPU panels will be empty"; fi

existing_sc=$("$C" -n "$NS" get sts prometheus-raw --ignore-not-found \
  -o jsonpath='{.spec.volumeClaimTemplates[0].spec.storageClassName}')
det_STORAGE_CLASS=${existing_sc:-$("$C" get sc -o jsonpath='{range .items[?(@.metadata.annotations.storageclass\.kubernetes\.io/is-default-class=="true")]}{.metadata.name}{"\n"}{end}' | head -n1)}
SC=${SC:-$det_STORAGE_CLASS}

# --- Detect ----------------------------------------------------------------------------------------
det_KUEUE_NAMESPACE=$("$C" get deploy -A --field-selector metadata.name=kueue-controller-manager \
  -o jsonpath='{.items[*].metadata.namespace}' | awk '{print $1}')
kueue_ns=${kueue_ns:-$det_KUEUE_NAMESPACE}
kueue_api=$("$C" api-versions | grep -xE 'kueue\.x-k8s\.io/v1beta[12]' | sort | tail -n1 | cut -d/ -f2 || true)
if [ -n "$kueue_ns" ] && [ -n "$kueue_api" ]; then log "Kueue: namespace $kueue_ns, API kueue.x-k8s.io/$kueue_api"
else log "Kueue not found: the quota panels stay empty"; fi

# MaaS rate limiting: the namespace of the Limitador deployment (shipped: kuadrant-system and rh-connectivity-link).
maas_ns=$("$C" get deploy -A -l app=limitador -o jsonpath='{.items[*].metadata.namespace}' 2>/dev/null | awk '{print $1}' || true)
if [ -n "$maas_ns" ]; then log "MaaS rate limiting (Limitador): namespace $maas_ns"
else log "no Limitador found: the MaaS panels stay empty"; fi
# MaaS gateway: maas-default-gateway if present, else the first Gateway whose name has "maas" (namespace/name).
gws=$("$C" get gateway.gateway.networking.k8s.io -A -o jsonpath='{range .items[*]}{.metadata.namespace}/{.metadata.name}{"\n"}{end}' 2>/dev/null || true)
maas_gw=$(grep -m1 '/maas-default-gateway$' <<<"$gws" || grep -m1 -i '/[^/]*maas' <<<"$gws" || true)
if [ -n "$maas_gw" ]; then log "MaaS gateway: $maas_gw"
else log "no MaaS gateway (Gateway named *maas*): the MaaS gateway panel stays empty"; fi

loki_svc=$("$C" -n openshift-logging get svc -l app.kubernetes.io/component=lokistack-gateway \
  -o jsonpath='{.items[*].metadata.name}' 2>/dev/null | awk '{print $1}')
if [ -n "$loki_svc" ]; then log "LokiStack gateway: openshift-logging/$loki_svc"
else log "no LokiStack gateway in openshift-logging: the log panels stay empty"; fi

# LiteLLM: a Deployment labelled app.kubernetes.io/name=litellm, else one named litellm; Service litellm = the bot's URL.
det_LITELLM_NAMESPACE=$("$C" get deploy -A -l app.kubernetes.io/name=litellm \
  -o jsonpath='{.items[*].metadata.namespace}' | awk '{print $1}')
[ -n "$det_LITELLM_NAMESPACE" ] || det_LITELLM_NAMESPACE=$("$C" get deploy -A --field-selector metadata.name=litellm \
  -o jsonpath='{.items[*].metadata.namespace}' 2>/dev/null | awk '{print $1}' || true)
det_BOT_LITELLM_URL=""
if [ -n "$det_LITELLM_NAMESPACE" ]; then
  port=$("$C" -n "$det_LITELLM_NAMESPACE" get svc litellm -o jsonpath='{.spec.ports[0].port}' 2>/dev/null || true)
  [ -z "$port" ] || det_BOT_LITELLM_URL=http://litellm.$det_LITELLM_NAMESPACE.svc:$port
fi
litellm_ns=${litellm_ns:-$det_LITELLM_NAMESPACE}
if [ -n "$litellm_ns" ]; then log "LiteLLM: namespace $litellm_ns${det_BOT_LITELLM_URL:+, $det_BOT_LITELLM_URL} (scrape key: Secret litellm-metrics-token, docs/operations.md)"
else log "LiteLLM not found: the gateway panels stay empty"; fi
det_BOT_NAMESPACE=$("$C" get deploy -A --field-selector metadata.name=mattermost \
  -o jsonpath='{.items[*].metadata.namespace}' 2>/dev/null | awk '{print $1}' || true)
[ -z "$det_BOT_NAMESPACE" ] || log "Mattermost: namespace $det_BOT_NAMESPACE (the /llm bot goes there by default)"
has_backup=$("$C" -n "$NS" get cronjob prometheus-agg-backup --ignore-not-found -o name)
# shellcheck disable=SC2034
det_BACKUP=$([ -n "$has_backup" ] && echo y || echo n)

# --- Settings: wizard, then checks for every source (flags, --config, answers) ---------------------
if [ -n "$WIZ" ]; then
  [ -n "$AM" ] || AM=$(printf '%s\n' "${det_ALERTMANAGER:-}" "$det_AM_EXTRA" | grep . | paste -sd, - || true)
  [ -n "$BACKUP" ] || [ -z "$has_backup" ] || BACKUP=1
  site_wizard
fi
[ -n "$AM" ] || AM=${det_ALERTMANAGER:-}  # OpenShift: the built-in Alertmanager unless told otherwise (none = off)
AM=$(am_norm "$AM")
AM_OCP=""; [[ ,$AM, != *,openshift,* ]] || AM_OCP=1
AM_EXT=$(tr ',' '\n' <<<"$AM" | grep -vx openshift | grep -v '^https://' | paste -sd, - || true)  # the HOST:PORT ones (http)
AM_TLS=$(tr ',' '\n' <<<"$AM" | sed -n 's#^https://##p' | paste -sd, - || true)  # https://HOST:PORT ones, scheme stripped
[ -z "$ING" ] || [ "$PLATFORM" = kubernetes ] || die "--ingress-host is for --platform kubernetes; OpenShift gets the Route"
[ -z "$AM_OCP" ] || [ "$PLATFORM" = openshift ] || die "--alertmanager openshift needs --platform openshift"
[ -n "$SC" ] || die "no default storage class (annotation storageclass.kubernetes.io/is-default-class): pass --storage-class or set STORAGE_CLASS ($C get sc)"
[ -z "$existing_sc" ] || [ "$SC" = "$existing_sc" ] ||
  die "Prometheus volumes already use storage class '$existing_sc'; volume claims are immutable, so --storage-class must stay '$existing_sc'"
provisioner=$("$C" get sc "$SC" -o jsonpath='{.provisioner}' 2>/dev/null) || die "storage class '$SC' not found ($C get sc)"
log "storage class: $SC"
[ -n "$kueue_ns" ] && [ -n "$kueue_api" ] || kueue_ns="" kueue_api=""
[ -z "$RW_SECRET" ] || [ -n "$RW_URLS" ] || die "REMOTE_WRITE_SECRET is set without REMOTE_WRITE_URLS"
bot_ns_create=false
if [ -n "$BOT" ]; then
  BOT_NS=${BOT_NS:-${det_BOT_NAMESPACE:-llm-budget-bot}} BOT_URL=${BOT_URL:-$det_BOT_LITELLM_URL} BOT_SECRET=${BOT_SECRET:-llm-budget-bot}
  [ -n "$BOT_URL" ] || die "BOT=y needs BOT_LITELLM_URL: no LiteLLM found in this cluster (set it in site.env or answer the wizard)"
  command -v helm >/dev/null || die "BOT=y needs helm on PATH (or bundled in bin/$os-$arch)"
  [ -d charts/ai-platform-addons ] || die "BOT=y needs charts/ai-platform-addons next to install.sh"
  [ -n "$("$C" get ns "$BOT_NS" --ignore-not-found -o name 2>/dev/null)" ] || bot_ns_create=true
  [ -z "$det_BOT_NAMESPACE" ] || log "Mattermost: add llm-budget-bot.$BOT_NS.svc to ServiceSettings.AllowedUntrustedInternalConnections; slash command URL http://llm-budget-bot.$BOT_NS.svc:8080/"
fi
if ! check_secrets >&2; then
  [ -n "$DRY" ] || die "the Secrets above are missing or incomplete (create them first: docs/install.md (Add-ons), docs/install.md)"
  log "dry run: continuing without them"
fi
bot_render() {
  helm template llm-budget-bot charts/ai-platform-addons -n "$BOT_NS" --set "bot.namespace.create=$bot_ns_create" \
    --set-string "global.platform=$PLATFORM,global.imageRegistry=$REG,bot.namespace.name=$BOT_NS,bot.litellmUrl=$BOT_URL" \
    --set-string "bot.existingSecret=$BOT_SECRET,bot.chatModel=$BOT_MODEL"
}

vsc=""
if [ -n "$BACKUP" ]; then
  vsc=$("$C" get volumesnapshotclass -o jsonpath="{range .items[?(@.driver==\"$provisioner\")]}{.metadata.name}{\"\n\"}{end}" 2>/dev/null | head -n1 || true)
  [ -n "$vsc" ] || die "--with-backup: no VolumeSnapshotClass for provisioner $provisioner of storage class $SC ($C get volumesnapshotclass)"
  log "VolumeSnapshotClass: $vsc"
elif [ -n "$has_backup" ]; then
  log "note: CronJob prometheus-agg-backup exists; without --with-backup it is left as is and not updated"
fi

policy=""
if [ -n "$PROFILING" ]; then
  [ -n "$gpu_ns" ] || die "--with-profiling: no running dcgm-exporter, so no GPU Operator to configure"
  policy=$("$C" get clusterpolicy -o jsonpath='{.items[*].metadata.name}' 2>/dev/null | awk '{print $1}' || true)
  [ -n "$policy" ] || die "--with-profiling: no GPU Operator ClusterPolicy found ($C get clusterpolicy)"
  # Never replace a metrics ConfigMap someone else set: the DCGM exporter would silently lose its fields.
  cur=$("$C" get clusterpolicy "$policy" -o jsonpath='{.spec.dcgmExporter.config.name}' 2>/dev/null || true)
  [ -z "$cur" ] || [ "$cur" = dcgm-profiling-metrics ] || die "--with-profiling: ClusterPolicy $policy already uses DCGM metrics ConfigMap '$cur'; add the fields of manifests/overlays/dcgm-profiling to it by hand, or drop --with-profiling"
fi

site_summary
if [ -n "$WIZ" ]; then site_save site.env; log "saved $PWD/site.env (mode 600): apply it again with ./install.sh --config site.env"; fi
if [ -n "$WIZ$CONFIG" ]; then
  site_values "${CONFIG:-site.env}" >values-site.yaml
  log "wrote $PWD/values-site.yaml: the same settings for charts/ai-platform (helm -f values-site.yaml, or Argo CD)"
fi

# --- Generate manifests/overlays/site --------------------------------------------------------------
rm -rf "$SITE"; mkdir -p "$SITE"
# PARAM lines of the shipped configs, rewritten into copies (an unchanged copy renders identically).
am_sed="" ns_sed="" api_sed="" gpu_sed="" litellm_sed="" maas_sed="" gw_sed=""
[ -z "$AM_EXT" ] || am_sed="s/- targets: \[\]/- targets: [${AM_EXT//,/, }]/"
[ -z "$kueue_ns" ] || ns_sed="/# PARAM Kueue namespace/s/names: \[[^]]*\]/names: [$kueue_ns]/"
[ -z "$litellm_ns" ] || litellm_sed="/# PARAM LiteLLM namespace/s/names: \[[^]]*\]/names: [$litellm_ns]/"
# The dcgm-exporter job's namespace (shipped: nvidia-gpu-operator, the OpenShift default).
[ -z "$gpu_ns" ] || gpu_sed="/job_name: dcgm-exporter/,/names:/s/names: \[[^]]*\]/names: [$gpu_ns]/"
[ -z "$maas_ns" ] || maas_sed="/# PARAM Kuadrant/s/names: \[[^]]*\]/names: [$maas_ns]/"
[ -z "$maas_gw" ] || gw_sed="/job_name: maas-gateway/,/gateway-name=/{s/names: \[[^]]*\]/names: [${maas_gw%/*}]/;s/gateway-name=[^ ]*/gateway-name=${maas_gw#*/}/;}"
[ -z "$kueue_api" ] || api_sed="s/(group: kueue\.x-k8s\.io, version: )v1beta[0-9]+/\1$kueue_api/"
sed -E -e "$am_sed" -e "$ns_sed" -e "$gpu_sed" -e "$litellm_sed" -e "$maas_sed" -e "$gw_sed" manifests/base/config/prometheus-raw.yml >"$SITE/prometheus-raw.yml"
sed -E -e "$am_sed" manifests/base/config/prometheus-agg.yml >"$SITE/prometheus-agg.yml"
[ -z "$RW_URLS" ] || { echo "remote_write:"; rw_entries "  "; } >>"$SITE/prometheus-agg.yml"
if [ -n "$AM_TLS" ]; then  # https Alertmanagers: one more entry, verified with the image's system CAs
  printf '    # https Alertmanagers (--alertmanager https://...), verified with the system CAs.\n    - scheme: https\n      static_configs:\n        - targets: [%s]\n' "${AM_TLS//,/, }" >"$SITE/am-tls.yml"
  for f in "$SITE/prometheus-raw.yml" "$SITE/prometheus-agg.yml"; do
    awk 'FNR == NR { add = add $0 "\n"; next } { print } /^        - targets: \[/ && !done { printf "%s", add; done = 1 }' \
      "$SITE/am-tls.yml" "$f" >"$f.new" && mv "$f.new" "$f"
  done
  rm -f "$SITE/am-tls.yml"
fi
if [ -n "$AM_OCP" ]; then  # the built-in Alertmanager: one more alertmanagers entry, after the static one
  for f in "$SITE/prometheus-raw.yml" "$SITE/prometheus-agg.yml"; do
    awk 'FNR == NR { add = add $0 "\n"; next } { print } /^        - targets: \[/ && !done { printf "%s", add; done = 1 }' \
      manifests/overlays/openshift-alertmanager/alerting.yml "$f" >"$f.new" && mv "$f.new" "$f"
  done
fi
am_ds=""; if [ -n "$AM_EXT" ]; then am_ds=http://${AM_EXT%%,*}; elif [ -n "$AM_TLS" ]; then am_ds=https://${AM_TLS%%,*}; fi
if [ -n "$am_ds" ]; then  # Grafana data source for the first other Alertmanager (uid alertmanager-external next to the built-in one)
  ds=manifests/base/config/datasources.yaml uid=alertmanager
  [ "$PLATFORM" != openshift ] || { ds=manifests/overlays/openshift/datasources.yaml uid=alertmanager-external; }
  awk -v uid="$uid" -v url="$am_ds" '{ print } /# PARAM external Alertmanager/ {
    printf "  - name: %s\n    uid: %s\n    type: alertmanager\n    access: proxy\n    url: %s\n    editable: false\n", uid, uid, url
    printf "    jsonData:\n      implementation: prometheus\n      handleGrafanaManagedAlerts: false\n" }' "$ds" >"$SITE/datasources.yaml"
fi
sed -E -e "$api_sed" manifests/base/config/ksm-crs.yaml >"$SITE/ksm-crs.yaml"
[ -z "$ING" ] || sed "s/grafana\.example\.com/$ING/" manifests/overlays/kubernetes/ingress.yaml >"$SITE/ingress.yaml"

loki=https://$loki_svc.openshift-logging.svc:8080/api/logs/v1
{
  echo "# Generated by install.sh on $(date -u +%FT%TZ); re-run install.sh to change it, do not edit."
  echo "apiVersion: kustomize.config.k8s.io/v1beta1"
  echo "kind: Kustomization"
  echo "resources: [../$PLATFORM${BACKUP:+, ../agg-backup}${PROFILING:+, ../dcgm-profiling}${ING:+, ingress.yaml}]"
  [ -z "$AM_OCP" ] || echo "components: [../openshift-alertmanager]"
  echo "configMapGenerator:"
  echo "  - {name: params, namespace: $NS, behavior: merge, literals: [STORAGE_CLASS=$SC${loki_svc:+, LOKI_URL=$loki/infrastructure, LOKI_APP_URL=$loki/application}]}"
  echo "  - {name: prometheus-raw-config, namespace: $NS, behavior: replace, files: [prometheus.yml=prometheus-raw.yml]}"
  echo "  - {name: prometheus-agg-config, namespace: $NS, behavior: replace, files: [prometheus.yml=prometheus-agg.yml]}"
  echo "  - {name: ksm-crs, namespace: $NS, behavior: replace, files: [crs.yaml=ksm-crs.yaml]}"
  [ -z "$am_ds" ] || echo "  - {name: grafana-provisioning, namespace: $NS, behavior: merge, files: [datasources.yaml]}"
  [ -z "$BACKUP" ] || echo "  - {name: agg-backup-params, namespace: $NS, behavior: merge, literals: [SNAPSHOT_CLASS=$vsc]}"
  echo "# The base applies STORAGE_CLASS before this overlay merges it: apply it again."
  echo "replacements:"
  echo "  - source: {kind: ConfigMap, name: params, fieldPath: data.STORAGE_CLASS}"
  echo "    targets: [{select: {kind: StatefulSet}, fieldPaths: [spec.volumeClaimTemplates.0.spec.storageClassName]}]"
  k8s_backup=""; [ -z "$BACKUP" ] || [ "$PLATFORM" != kubernetes ] || k8s_backup=1
  [ -z "$PROFILING$k8s_backup$RW_SECRET" ] || echo "patches:"
  if [ -n "$RW_SECRET" ]; then  # the remote write credentials, read by Prometheus B from files
    echo "  - patch: |-"
    echo "      {apiVersion: apps/v1, kind: StatefulSet, metadata: {name: prometheus-agg, namespace: $NS}, spec: {template: {spec: {"
    echo "        containers: [{name: prometheus, volumeMounts: [{name: remote-write, mountPath: /etc/prometheus/remote-write/$RW_SECRET, readOnly: true}]}],"
    echo "        volumes: [{name: remote-write, secret: {secretName: $RW_SECRET}}]}}}}"
  fi
  if [ -n "$PROFILING" ]; then
    echo "  - target: {kind: ConfigMap, name: dcgm-profiling-metrics}"
    echo "    patch: '[{\"op\": \"replace\", \"path\": \"/metadata/namespace\", \"value\": \"$gpu_ns\"}]'"
  fi
  if [ -n "$k8s_backup" ]; then  # the oc image runs as root; no SCC picks a UID here
    echo "  - target: {kind: CronJob, name: prometheus-agg-backup}"
    echo "    patch: '[{\"op\": \"add\", \"path\": \"/spec/jobTemplate/spec/template/spec/securityContext\", \"value\": {\"runAsUser\": 65534, \"runAsGroup\": 65534}}]'"
  fi
} >"$SITE/kustomization.yaml"
# OpenShift: oauth-proxy and oc from this cluster's own release (image streams in namespace openshift): they match its
# version, are pinned by digest, and a disconnected cluster mirrors them with the release. Fallback: the pinned images.
rel=""
if [ "$PLATFORM" = openshift ]; then
  for pair in ose-oauth-proxy-rhel9=oauth-proxy:v4.4 ose-cli-rhel9=cli:latest; do
    ref=$("$C" -n openshift get istag "${pair#*=}" -o jsonpath='{.image.dockerImageReference}' 2>/dev/null || true)
    if [[ $ref != *@sha256:* ]]; then log "no image stream openshift/${pair#*=}: using the pinned ${pair%%=*}"; continue; fi
    [ -n "$rel" ] || echo "images:" >>"$SITE/kustomization.yaml"
    echo "  - {name: registry.redhat.io/openshift4/${pair%%=*}, newName: ${ref%@*}, digest: ${ref#*@}}" >>"$SITE/kustomization.yaml"
    rel+=" ${ref%@*} "
  done
  [ -z "$rel" ] || log "oauth-proxy and oc: from this cluster's release image streams (not mirrored by tools/images.sh)"
fi
if [ -n "$REG" ]; then  # same mapping as docs/install.md "Mirror the images": REG/<path without the source registry>
  imgs=$(render "$SITE" | sed -nE 's/^[[:space:]]*(-[[:space:]]+)?image:[[:space:]]*"?([^"[:space:]]+)"?.*/\2/p' | sort -u)
  [ -n "$rel" ] || echo "images:" >>"$SITE/kustomization.yaml"
  while read -r img; do
    name=${img%@*}; [[ ${name##*/} != *:* ]] || name=${name%:*}  # tag and digest stay
    [[ $rel != *" $name "* ]] || continue  # release images come through the cluster's own mirror
    echo "  - {name: $name, newName: $REG/${name#*/}}" >>"$SITE/kustomization.yaml"
  done <<<"$imgs"
fi
log "generated $SITE"

# Read-only: namespaces running pods that request nvidia.com/gpu but carry no client label. Never labels anything.
unlabeled_py='import json, re, sys
platform, cli = sys.argv[1:3]
pods = json.load(open(sys.argv[3]))["items"]
meta = {n["metadata"]["name"]: n["metadata"] for n in json.load(open(sys.argv[4]))["items"]}
def gpu(c):
    r = c.get("resources", {})
    return "nvidia.com/gpu" in {**r.get("requests", {}), **r.get("limits", {})}
nss = sorted({p["metadata"]["namespace"] for p in pods
              if any(gpu(c) for c in p["spec"].get("containers", []) + p["spec"].get("initContainers", []))})
todo = [n for n in nss if "client" not in (meta.get(n, {}).get("labels") or {})]
if not todo:
    print("all GPU namespaces have a client")
for n in todo:
    req = (meta.get(n, {}).get("annotations") or {}).get("openshift.io/requester", "") if platform == "openshift" else ""
    team = req if re.fullmatch(r"[A-Za-z0-9]([-A-Za-z0-9_.]{0,61}[A-Za-z0-9])?", req) else "<team>"  # label value
    print(f"GPU namespace without client label: {n}" + (f" (requester: {req})" if req else "")
          + f"  ->  {cli} label namespace {n} client={team}")'
unlabeled() {
  python3 -c "$unlabeled_py" "$PLATFORM" "$C" \
    <("$C" get pods -A --field-selector=status.phase!=Succeeded,status.phase!=Failed -o json) <("$C" get namespaces -o json)
}

if [ -n "$DRY" ]; then
  render "$SITE"
  [ -z "$BOT" ] || { echo "---"; bot_render; }
  [ "$PLATFORM" = openshift ] || [ -n "$("$C" -n "$NS" get secret grafana-admin --ignore-not-found -o name)" ] ||
    log "dry run: would create Secret grafana-admin (random Grafana admin password)"
  unlabeled >&2 || log "could not list the GPU namespaces"
  [ -z "$PROFILING" ] || log "dry run: would patch ClusterPolicy $policy with $(tr -d '\n ' <manifests/overlays/dcgm-profiling/clusterpolicy-patch.yaml)"
  log "dry run: nothing applied"
  exit 0
fi

# --- Apply -----------------------------------------------------------------------------------------
if [ -z "$YES" ] && { [ -n "$WIZ" ] || [ -t 0 ]; }; then
  printf 'Apply to the cluster %s? [y/N] ' "$("$C" whoami --show-server 2>/dev/null || echo "$C points at")" >&2
  read -r ans || ans=""
  [ "$(yn "$ans")" = y ] || { log "not applied${WIZ:+ (settings kept in site.env)}"; exit 0; }
fi
min=$(date +%M)
if [ "$((10#$min))" -ge 55 ] || [ "$((10#$min))" -lt 5 ]; then
  log "note: it is close to hh:00; a re-apply that changes the rules restarts prometheus-raw-0 and can lose this hour's finalized numbers"
fi
# Before 2026-12: loki-token was an Opaque 1-year token; its type is immutable, so replace it with the SA token Secret.
if [ -z "$DRY" ] && [ "$("$C" -n "$NS" get secret loki-token --ignore-not-found -o jsonpath='{.type}')" = Opaque ]; then
  log "replacing the old 1-year Secret loki-token with a non-expiring service account token"
  "$C" -n "$NS" delete secret loki-token >&2; loki_new=1
fi
render "$SITE" | "$C" apply --server-side --force-conflicts -f - >&2

if [ -n "$PROFILING" ]; then
  log "--with-profiling: patching GPU Operator ClusterPolicy $policy (spec.dcgmExporter.config.name=dcgm-profiling-metrics); the DCGM exporter restarts"
  log "revert: $C patch clusterpolicy $policy --type merge -p '{\"spec\":{\"dcgmExporter\":{\"config\":{\"name\":\"\"}}}}'"
  "$C" patch clusterpolicy "$policy" --type merge -p "$(cat manifests/overlays/dcgm-profiling/clusterpolicy-patch.yaml)" >&2
fi

if [ "$PLATFORM" = kubernetes ] && [ -z "$("$C" -n "$NS" get secret grafana-admin --ignore-not-found -o name)" ]; then
  log "creating Secret grafana-admin (random password of the Grafana user admin)"
  head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n' |
    "$C" -n "$NS" create secret generic grafana-admin --from-file=password=/dev/stdin >&2
fi

[ -z "${loki_new:-}" ] || "$C" -n "$NS" rollout restart deploy/grafana >&2  # pick up the new Loki token

if [ -n "$BOT" ]; then
  log "bot: charts/ai-platform-addons into namespace $BOT_NS (Secret $BOT_SECRET, LiteLLM $BOT_URL)"
  bot_render | "$C" apply --server-side --force-conflicts -f - >&2
  "$C" -n "$BOT_NS" rollout status deploy/llm-budget-bot --timeout=3m >&2 || log "WARNING: the bot is not ready: $C -n $BOT_NS describe deploy/llm-budget-bot"
fi

for w in statefulset/prometheus-raw statefulset/prometheus-agg deployment/kube-state-metrics deployment/grafana; do
  "$C" -n "$NS" rollout status "$w" --timeout=5m >&2 || die "$w not ready after 5 minutes: $C -n $NS describe $w"
done

# --- Health check ----------------------------------------------------------------------------------
api() { "$C" -n "$NS" exec "$1" -c prometheus -- wget -qO- "http://localhost:9090/api/v1/$2"; }
targets_py='import json, sys
t = json.load(sys.stdin)["data"]["activeTargets"]
up = sum(x["health"] == "up" for x in t)
down = " ".join(sorted({x["labels"]["job"] for x in t if x["health"] == "down"}))
print(f"Prometheus A targets up: {up}/{len(t)}" + (f" (down jobs: {down})" if down else ""))
sys.exit(3 if not t or any(x["health"] == "unknown" for x in t) else 0)'
for _ in $(seq 12); do  # a (re)started Prometheus has no targets, then "unknown" ones, until its first scrape
  rc=0; out=$(api prometheus-raw-0 'targets?state=active' | python3 -c "$targets_py") || rc=$?
  [ "$rc" = 3 ] || break; sleep 5
done
echo "$out"
rules_py='import json, sys
bad = [(r["name"], r.get("lastError", "")) for g in json.load(sys.stdin)["data"]["groups"] for r in g["rules"] if r["health"] == "err"]
print(f"{sys.argv[1]} rule evaluation errors: {len(bad)}")
for n, e in bad:
    print(f"  {n}: {e}")
sys.exit(1 if bad else 0)'
errors=0
for p in prometheus-raw-0 prometheus-agg-0; do api "$p" rules | python3 -c "$rules_py" "$p" || errors=1; done

if [ "$PLATFORM" = openshift ]; then
  echo "Grafana: https://$(oc -n "$NS" get route grafana -o jsonpath='{.spec.host}') (OpenShift login)"
else
  if [ -n "$ING" ]; then echo "Grafana: https://$ING (Ingress)"
  else echo "Grafana: kubectl -n $NS port-forward svc/grafana 3000:3000, then http://localhost:3000"; fi
  echo "Grafana login: user admin, password: kubectl -n $NS get secret grafana-admin -o jsonpath='{.data.password}' | base64 -d"
fi
unlabeled || log "could not list the GPU namespaces"
[ "$errors" = 0 ] || die "rule evaluation errors (above): check the rules and the scrape targets"
