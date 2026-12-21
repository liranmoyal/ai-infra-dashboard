# shellcheck shell=bash disable=SC2154  # detection variables (det_*, gpu_ns, ...) are set by install.sh
# Site settings of install.sh, sourced by it: the question/answer wizard, site.env (load and save) and
# values-site.yaml (the same settings for the umbrella chart charts/ai-platform, Helm or Argo CD).
# Every value, typed or read from site.env, must match its regex (site_re) before it is used: they end up in YAML.
# No secrets are ever asked for or written: only the names of Secrets that already exist, and their key names.

SITE_KEYS="PLATFORM INGRESS_HOST REGISTRY STORAGE_CLASS ALERTMANAGER REMOTE_WRITE_URLS REMOTE_WRITE_SECRET
LITELLM_NAMESPACE GPU_OPERATOR_NAMESPACE KUEUE_NAMESPACE BACKUP PROFILING BOT BOT_NAMESPACE BOT_LITELLM_URL
BOT_SECRET BOT_CHAT_MODEL"

url_re='https?://[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:[0-9]+)?(/[A-Za-z0-9._~%/?=&:-]*)?'

# an Alertmanager: openshift, none, http(s)://HOST[:PORT][/path], NAMESPACE/SERVICE[:PORT] or HOST[:PORT]

AM_RE='(openshift|none|https?://[A-Za-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9._/-]*)?|[a-z0-9]([-a-z0-9]*[a-z0-9])?/[a-z0-9]([-a-z0-9.]*[a-z0-9])?(:[0-9]+)?|[A-Za-z0-9.-]+(:[0-9]+)?)'
site_re() {
  case $1 in
    PLATFORM) echo '^(openshift|kubernetes)$' ;;
    INGRESS_HOST) echo '^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$' ;;
    REGISTRY) echo '^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:[0-9]+)?(/[A-Za-z0-9._-]+)*$' ;;
    STORAGE_CLASS) echo '^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$' ;;
    ALERTMANAGER) echo "^$AM_RE(,$AM_RE)*\$" ;;  # AM_RE: install.sh
    REMOTE_WRITE_URLS) echo "^$url_re(,$url_re)*\$" ;;
    BOT_LITELLM_URL) echo "^$url_re\$" ;;
    BACKUP | PROFILING | BOT) echo '^[yn]$' ;;
    BOT_CHAT_MODEL) echo '^[A-Za-z0-9][A-Za-z0-9._:/@-]*$' ;;
    *) echo '^[a-z0-9]([-a-z0-9]*[a-z0-9])?$' ;;  # namespaces and Secret names
  esac
}
# The install.sh variable behind each setting.
site_var() {
  case $1 in
    PLATFORM | BACKUP | PROFILING | BOT | BOT_SECRET) echo "$1" ;;
    INGRESS_HOST) echo ING ;; REGISTRY) echo REG ;; STORAGE_CLASS) echo SC ;; ALERTMANAGER) echo AM ;;
    REMOTE_WRITE_URLS) echo RW_URLS ;; REMOTE_WRITE_SECRET) echo RW_SECRET ;;
    LITELLM_NAMESPACE) echo litellm_ns ;; GPU_OPERATOR_NAMESPACE) echo gpu_ns ;; KUEUE_NAMESPACE) echo kueue_ns ;;
    BOT_NAMESPACE) echo BOT_NS ;; BOT_LITELLM_URL) echo BOT_URL ;; BOT_CHAT_MODEL) echo BOT_MODEL ;;
    *) return 1 ;;
  esac
}
site_help() {
  case $1 in
    PLATFORM) echo "openshift or kubernetes" ;;
    INGRESS_HOST) echo "kubernetes only: Grafana Ingress host; empty = port-forward" ;;
    REGISTRY) echo "mirror registry host[:port][/path] (tools/images.sh load); empty = the public registries" ;;
    STORAGE_CLASS) echo "storage class of the Prometheus volumes (immutable after the first install)" ;;
    ALERTMANAGER) echo "Alertmanagers, comma-separated: openshift (built-in), HOST[:PORT], NAMESPACE/SERVICE, http(s)://HOST[:PORT] (https: port 443); none = off; empty = openshift on OpenShift" ;;
    REMOTE_WRITE_URLS) echo "long-term remote write of Prometheus B, comma-separated http(s) URLs; empty = none" ;;
    REMOTE_WRITE_SECRET) echo "Secret in the monitoring namespace with key token, or username and password (optional ca.crt); empty = no auth" ;;
    LITELLM_NAMESPACE) echo "namespace of the LiteLLM to scrape; empty = detect" ;;
    GPU_OPERATOR_NAMESPACE) echo "namespace of the GPU Operator dcgm-exporter; empty = detect" ;;
    KUEUE_NAMESPACE) echo "namespace of the Kueue controller; empty = detect" ;;
    BACKUP) echo "y = daily VolumeSnapshot of Prometheus B" ;;
    PROFILING) echo "y = DCGM profiling fields: PATCHES the GPU Operator ClusterPolicy (dcgm-exporter restarts)" ;;
    BOT) echo "y = install the Mattermost /llm budget bot (charts/ai-platform-addons)" ;;
    BOT_NAMESPACE) echo "namespace of the bot (and of its Secret), usually the Mattermost one" ;;
    BOT_LITELLM_URL) echo "LiteLLM URL as the bot pod reaches it" ;;
    BOT_SECRET) echo "existing Secret in BOT_NAMESPACE with keys litellm-key, slash-token (chat-key when BOT_CHAT_MODEL is set)" ;;
    BOT_CHAT_MODEL) echo "LiteLLM model for free-text questions; empty = the table only" ;;
  esac
}
is_bool() { [[ $1 == BACKUP || $1 == PROFILING || $1 == BOT ]]; }
# Value as written in site.env (booleans y/n) <-> value of the install.sh variable (booleans 1 or empty).
site_get() { local v; v=$(site_var "$1"); v=${!v:-}; if is_bool "$1"; then [ -n "$v" ] && echo y || echo n; else echo "$v"; fi; }
site_set() { local v; v=$(site_var "$1"); if is_bool "$1"; then [ "$2" != y ] && printf -v "$v" '' || printf -v "$v" 1; else printf -v "$v" '%s' "$2"; fi; }
site_ok() { [ -z "$2" ] || [[ $2 =~ $(site_re "$1") ]]; }
yn() { case $(tr '[:upper:]' '[:lower:]' <<<"$1") in y | yes | 1 | true) echo y ;; n | no | 0 | false | '') echo n ;; *) echo "$1" ;; esac; }

# site.env -> variables that are still empty (command-line flags win). Parsed, never sourced.
site_load() {
  local line key val n=0
  [ -f "$1" ] || die "--config: $1 not found"
  while IFS= read -r line || [ -n "$line" ]; do
    n=$((n + 1))
    [[ ! $line =~ ^[[:space:]]*(#|$) ]] || continue
    [[ $line =~ ^[[:space:]]*([A-Z_]+)=(.*)$ ]] || die "$1:$n: not KEY=value"
    key=${BASH_REMATCH[1]} val=${BASH_REMATCH[2]}
    val=${val%"${val##*[![:space:]]}"}; val=${val%\"}; val=${val#\"}
    site_var "$key" >/dev/null || die "$1:$n: unknown setting $key"
    ! is_bool "$key" || val=$(yn "$val")
    site_ok "$key" "$val" || die "$1:$n: $key='$val' does not match $(site_re "$key")"
    if is_bool "$key"; then [ "$(site_get "$key")" = y ] || site_set "$key" "$val"
    else [ -n "$(site_get "$key")" ] || site_set "$key" "$val"; fi
  done <"$1"
}

site_save() {
  local key
  (umask 077; {
    echo "# install.sh site settings, written $(date -u +%FT%TZ). Apply again: ./install.sh --config $1"
    echo "# KEY=value, checked against a regex on load. Names of existing Secrets only, never a secret value."
    for key in $SITE_KEYS; do echo "# $(site_help "$key")"; echo "$key=$(site_get "$key")"; done
  } >"$1")
  chmod 600 "$1"
}

# The same settings for the umbrella chart: helm install aid charts/ai-platform -n ai-infra-monitoring -f values-site.yaml
site_values() {
  echo "# Generated by install.sh from $1 on $(date -u +%FT%TZ): the same settings for charts/ai-platform"
  echo "# (helm install aid charts/ai-platform -n $NS -f values-site.yaml, or the Argo CD Application's values)."
  echo "global:"
  echo "  platform: $PLATFORM"
  echo "  imageRegistry: \"$REG\""
  echo "ai-infra-dashboard:"
  echo "  storageClass: \"$SC\""
  echo "  alertmanager: \"$AM\""
  [ -z "$gpu_ns" ] || echo "  gpuOperatorNamespace: $gpu_ns"
  if [ -n "$kueue_ns" ]; then echo "  kueue: {enabled: true, namespace: $kueue_ns${kueue_api:+, apiVersion: $kueue_api}}"
  else echo "  kueue: {enabled: false}"; fi
  [ -z "$litellm_ns" ] || echo "  litellm: {namespace: $litellm_ns}"
  [ -z "$maas_gw" ] || echo "  maas: {gateway: $maas_gw}"
  if [ -n "$RW_URLS" ]; then
    echo "  remoteWrite:"
    echo "    agg:"
    rw_entries "      "
    [ -z "$RW_SECRET" ] || echo "    secrets: [$RW_SECRET]"
  fi
  echo "  backup: {enabled: $([ -n "$BACKUP" ] && echo true || echo false)${vsc:+, snapshotClass: $vsc}}"
  [ -z "$PROFILING" ] || echo "  # PROFILING=y: patch the ClusterPolicy as install.sh --with-profiling does (docs/install.md)"
  echo "addons:"
  echo "  bot:"
  echo "    enabled: $([ -n "$BOT" ] && echo true || echo false)"
  if [ -n "$BOT" ]; then
    echo "    namespace: {name: $BOT_NS, create: $bot_ns_create}"
    echo "    litellmUrl: \"$BOT_URL\""
    echo "    existingSecret: $BOT_SECRET"
    echo "    chatModel: \"$BOT_MODEL\""
  fi
}

# Key names of an existing Secret (never its values); status 1 when it does not exist.
# shellcheck disable=SC2016  # a go-template, not shell
secret_keys() { "$C" -n "$1" get secret "$2" -o go-template='{{range $k, $_ := .data}}{{$k}} {{end}}' 2>/dev/null; }
# Prints what is missing from Secret NS/NAME for KEY...; status 1 when something is.
secret_missing() {
  local have k miss=""
  have=" $(secret_keys "$1" "$2") " || { echo "Secret $1/$2 not found"; return 1; }
  for k in "${@:3}"; do [[ $have == *" $k "* ]] || miss+=" $k"; done
  [ -z "$miss" ] || { echo "Secret $1/$2 has no key(s):$miss"; return 1; }
}
# The remote_write list items of Prometheus B, from the key names of REMOTE_WRITE_SECRET; $1 = indent.
rw_entries() {
  local url dir=/etc/prometheus/remote-write/$RW_SECRET
  for url in ${RW_URLS//,/ }; do
    echo "- url: \"$url\""
    if [ -z "$RW_SECRET" ]; then :
    elif [[ " $rw_keys " == *" token "* ]]; then echo "  authorization: {credentials_file: $dir/token}"
    else echo "  basic_auth: {username_file: $dir/username, password_file: $dir/password}"; fi
    [[ -z $RW_SECRET || " $rw_keys " != *" ca.crt "* ]] || echo "  tls_config: {ca_file: $dir/ca.crt}"
  done | sed "s|^|$1|"
}
# Checks the Secrets named in the settings (sets rw_keys); prints the problems, status 1 if any.
check_secrets() {
  local bad=0
  check_secret_rw || bad=1
  [ -z "$BOT" ] || secret_missing "$BOT_NS" "$BOT_SECRET" litellm-key slash-token ${BOT_MODEL:+chat-key} || bad=1
  return "$bad"
}

# One question: [Enter] keeps the default, "-" clears it, an answer that misses the regex is asked again.
ask() {
  local key=$1 q=$2 def ans re
  re=$(site_re "$key")
  def=$(site_get "$key")
  while :; do
    printf '  %s\n  %s [%s]: ' "$q" "$key" "${def:-none}" >&2
    IFS= read -r ans || die "wizard: no answer for $key (input ended)"
    ans=${ans#"${ans%%[![:space:]]*}"}; ans=${ans%"${ans##*[![:space:]]}"}
    [ -n "$ans" ] || ans=$def
    [ "$ans" != - ] || ans=""
    ! is_bool "$key" || ans=$(yn "$ans")
    if site_ok "$key" "$ans"; then site_set "$key" "$ans"; return; fi
    echo "  '$ans' does not match $re: try again" >&2
  done
}

site_wizard() {
  local msg
  echo >&2
  echo "Questions: [Enter] keeps the value in brackets, - clears it, Ctrl-C stops (nothing is applied before the summary)." >&2
  ask PLATFORM "Platform: openshift or kubernetes."
  C=oc; [ "$PLATFORM" = openshift ] || C=kubectl
  command -v "$C" >/dev/null || die "$C not found on PATH"
  [ "$PLATFORM" = openshift ] || ask INGRESS_HOST "Grafana Ingress host name (- = none, use port-forward)."
  ask REGISTRY "Mirror registry host[:port][/path] that tools/images.sh loaded the images into (- = public registries)."
  if [ -n "$existing_sc" ]; then log "storage class: $existing_sc (the Prometheus volumes exist; it cannot change)"
  else ask STORAGE_CLASS "Storage class of the Prometheus volumes."; fi
  ask ALERTMANAGER "Alertmanagers for the alerts, comma-separated: openshift (built-in), HOST (port 9093 by default), NAMESPACE/SERVICE or a URL (none = no alerts)."
  ask REMOTE_WRITE_URLS "Long-term remote write URL(s) for Prometheus B, comma-separated (- = none)."
  if [ -n "$RW_URLS" ]; then
    while :; do
      ask REMOTE_WRITE_SECRET "Secret in $NS with key token, or username and password, optional ca.crt (- = no auth)."
      msg=$(check_secret_rw) && break
      echo "  $msg" >&2
    done
  else RW_SECRET=""; fi
  ask LITELLM_NAMESPACE "Namespace of the LiteLLM to scrape (- = none)."
  [ -n "$det_GPU_OPERATOR_NAMESPACE" ] || ask GPU_OPERATOR_NAMESPACE "No running dcgm-exporter found: GPU Operator namespace (- = none)."
  [ -n "$det_KUEUE_NAMESPACE" ] || [ -z "$kueue_api" ] || ask KUEUE_NAMESPACE "Kueue API found but no controller: Kueue namespace (- = none)."
  ask BACKUP "Daily VolumeSnapshot backup of Prometheus B? y/n"
  echo "  Note: profiling PATCHES the GPU Operator ClusterPolicy (spec.dcgmExporter.config.name); the dcgm-exporter restarts." >&2
  ask PROFILING "Enable DCGM profiling fields? y/n"
  ask BOT "Install the Mattermost /llm budget bot? y/n"
  if [ -n "$BOT" ]; then
    [ -n "$BOT_NS" ] || BOT_NS=${det_BOT_NAMESPACE:-llm-budget-bot}
    [ -n "$BOT_URL" ] || BOT_URL=$det_BOT_LITELLM_URL
    [ -n "$BOT_SECRET" ] || BOT_SECRET=llm-budget-bot
    ask BOT_NAMESPACE "Namespace of the bot and its Secret (usually Mattermost's)."
    ask BOT_LITELLM_URL "LiteLLM URL as the bot pod reaches it."
    ask BOT_CHAT_MODEL "LiteLLM model for free-text questions (- = the table only)."
    while :; do
      ask BOT_SECRET "Existing Secret in $BOT_NS with keys litellm-key, slash-token${BOT_MODEL:+, chat-key} (docs/install.md (Add-ons))."
      msg=$(secret_missing "$BOT_NS" "$BOT_SECRET" litellm-key slash-token ${BOT_MODEL:+chat-key}) && break
      echo "  $msg: create it (docs/install.md (Add-ons)), then press Enter to check again" >&2
    done
  fi
}
check_secret_rw() {
  rw_keys=""
  [ -n "$RW_SECRET" ] || return 0
  rw_keys=$(secret_keys "$NS" "$RW_SECRET") || { echo "Secret $NS/$RW_SECRET not found"; return 1; }
  [[ " $rw_keys " == *" token "* || ( " $rw_keys " == *" username "* && " $rw_keys " == *" password "* ) ]] ||
    { echo "Secret $NS/$RW_SECRET needs key token, or keys username and password (has: ${rw_keys:-none})"; return 1; }
}

# Detected next to the final value of every setting.
site_summary() {
  local key det
  printf '\n  %-24s %-34s %s\n' SETTING DETECTED VALUE >&2
  for key in $SITE_KEYS; do
    det=det_$key; det=${!det:-}
    printf '  %-24s %-34s %s\n' "$key" "${det:--}" "$(site_get "$key")" >&2
  done
  echo >&2
}
