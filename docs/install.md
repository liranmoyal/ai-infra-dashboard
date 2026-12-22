# Deploy

[Fast path](#fast-path-openshift-disconnected) · [OpenShift](#openshift) · [Kubernetes](#kubernetes) · [Air-gapped](#air-gapped) · [Upgrade and remove](#upgrade-and-remove) · Reference: [install.sh](#installsh), [Helm values](#helm-values), [Alertmanager](#alertmanager), [Overlays](#overlays), [Grafana](#grafana) · [Argo CD](#argo-cd) · [Add-ons](#add-ons)

## Fast path: OpenShift disconnected

Use a fresh package built from `main` (older tarballs lack `SKIP_REDHAT`).

**1. Connected machine** (this repo, `skopeo`); carry in the `.tar.gz`, its `.sha256` and `images/`:

```bash
make package                                  # ai-infra-dashboard-<version>.tar.gz and .sha256
SKIP_REDHAT=1 tools/images.sh save ./images   # oauth-proxy and oc come from the cluster
```

**2. Bastion** (`bash`, `python3`, `oc` or `kubectl`, `skopeo` or `oc`, `helm` for the bot; missing CLIs are taken from the bundled `bin/linux-amd64/`). Log in with `oc login` as cluster-admin and `skopeo login <REG>`:

```bash
sha256sum -c ai-infra-dashboard-<version>.tar.gz.sha256 && tar -xzf ai-infra-dashboard-<version>.tar.gz
cd ai-infra-dashboard-<version> && tools/images.sh load ../images <REG>     # checks every digest
./install.sh                                  # wizard: detects, asks, saves site.env, asks to apply
```

Next time: `./install.sh --config site.env --yes`. Alerts go to the built-in Alertmanager (`--alertmanager openshift,<host>` adds another,
`none` turns alerts off). `--with-backup` needs a VolumeSnapshotClass; `--with-profiling` restarts the DCGM exporter and stops if the
ClusterPolicy already has its own metrics ConfigMap. The end prints the Grafana URL and a `label namespace` command per unlabelled GPU namespace.

### Prod checklist

- Before: `.sha256` checked; cluster-admin; storage class (50 Gi + 10 Gi); `oc get clusterpolicy -o jsonpath='{.items[0].spec.dcgmExporter.config}'` empty (else skip `--with-profiling`); not within 5 minutes of hh:00; `--dry-run` first.
- After: run the printed `label namespace` commands; first backup `kubectl -n ai-infra-monitoring create job --from=cronjob/prometheus-agg-backup prometheus-agg-backup-first`; route `AiInfraWatchdog` to a dead man's switch; next day [tune thresholds](operations.md#thresholds-to-tune).
- `ImagePullBackOff`: an image is missing in `<REG>`; rerun `tools/images.sh load`.

## Choose your path

`install.sh` detects the platform, GPU Operator, Kueue, LokiStack and storage; Helm detects nothing. Use one method per namespace.

### Prerequisites

OpenShift 4.20 and OpenShift AI 3.x, or any Kubernetes; cluster-admin; NVIDIA GPU Operator with dcgm-exporter 4.x (GPUs and nodes are
discovered from it); a `ReadWriteOnce` storage class (50 Gi + 10 Gi); the `images.txt` images in your registry. Bastion: `oc` or `kubectl`,
`python3`, `bash`, `skopeo`; Helm 3.8+ for Helm. Optional: Loki, Kueue, CSI snapshots, MaaS. Tested versions and panels that need extras: [operations.md](operations.md#versions-and-panels).

### Platforms

`install.sh` picks OpenShift (oauth-proxy login, Route, restricted-v2 SCC; tested) if the `route.openshift.io` API exists, else Kubernetes
(`--platform` overrides): user `admin` with the password in Secret `grafana-admin`, port-forward or Ingress, and a backup image (`ose-cli`)
that needs a pull secret or `--registry`.

## OpenShift

### OpenShift with install.sh

```bash
./install.sh --registry registry.internal.example:5000 --with-profiling --with-backup   # drop --registry when not air-gapped
```

### OpenShift with Helm

```bash
helm install aid ai-infra-dashboard-<chart-version>.tgz -n ai-infra-monitoring --create-namespace \
  # optional: --set alertmanager=<host>; --set backup.enabled=true --set backup.snapshotClass=<class>
```

Set what `install.sh` would detect: `gpuOperatorNamespace` (`oc get pods -A -l app=nvidia-dcgm-exporter`), `kueue.*`, `loki.url` and
`loki.appUrl` (`oc get lokistack -A`), `storageClass`. DCGM profiling is not in the chart: apply its [overlay](#dcgm-profiling-recommended).

## Kubernetes

### Kubernetes with install.sh

```bash
./install.sh --platform kubernetes --ingress-host grafana.example.com   # without --ingress-host: port-forward
```

### Kubernetes with Helm

```bash
helm install aid ai-infra-dashboard-<chart-version>.tgz -n ai-infra-monitoring --create-namespace \
  --set platform=kubernetes --set gpuOperatorNamespace=gpu-operator --set ingress.host=grafana.example.com
```

Secret `grafana-admin` gets a random password (or set `grafana.adminSecret`). Set `loki.url` and `loki.appUrl`, or ignore the empty log panels.

## Air-gapped

<a id="mirror"></a>
### Mirror the images

`images.txt` lists every image pinned by digest (also in the chart: `tar -xzOf ai-infra-dashboard-<chart-version>.tgz ai-infra-dashboard/images.txt`);
the packages contain none. `ose-oauth-proxy` and `ose-cli` (backup only) need a Red Hat pull secret; OpenShift takes both from
its release, so use `SKIP_REDHAT=1`. Through disk (needs only `skopeo`, about 3 GB):

```bash
tools/images.sh save ./images                                # connected side (skopeo login registry.redhat.io first)
tools/images.sh load ./images registry.internal.example:5000 # closed side
```

Or `oc-mirror` v2 (applying its ImageDigestMirrorSet makes `--registry` unnecessary):

```bash
{ printf 'kind: ImageSetConfiguration\napiVersion: mirror.openshift.io/v2alpha1\nmirror:\n  additionalImages:\n'
  sed 's/^/    - name: /' images.txt; } > imageset-config.yaml
oc-mirror -c imageset-config.yaml file://./mirror-out --v2                            # connected side
oc-mirror -c imageset-config.yaml --from file://./mirror-out docker://REGISTRY --v2   # closed side
```

Pull access: OpenShift uses the cluster pull secret. Kubernetes: create the namespace and a docker-registry secret, then Helm with
`--set 'imagePullSecrets[0].name=<secret>'` and no `--create-namespace`.

### Carry the package in

Copy the tarball or chart `.tgz` with their `.sha256` and [verify them](#build-the-packages). Chart via OCI: `helm push <chart>.tgz oci://registry.internal.example:5000/charts`,
then `helm install aid oci://registry.internal.example:5000/charts/ai-infra-dashboard --version <chart-version> ...`.

### Install from the mirror

```bash
./install.sh --registry registry.internal.example:5000                               # install.sh
helm install aid ai-infra-dashboard-<chart-version>.tgz -n ai-infra-monitoring --create-namespace \
  --set global.imageRegistry=registry.internal.example:5000                            # Helm
```

Digests stay (`quay.io/prometheus/prometheus` becomes `REGISTRY/prometheus/prometheus`). Nothing calls the internet at run time.

### Rehearse it

`bash tests/test-airgap.sh` runs the whole flow on a laptop (podman, kind, skopeo).

## Build the packages

`make package` builds offline, each file with a `.sha256`: `ai-infra-dashboard-<version>.tar.gz` (`<version>` = `git describe --tags --always`)
and the chart `ai-infra-dashboard-<chart-version>.tgz` (`v1.2.0` gives `1.2.0`; untagged `f7f620c` gives `0.0.0-gf7f620c`). Verify:
`shasum -a 256 -c <file>.sha256` (or `sha256sum -c`). After changing `manifests/`, `rules/` or `dashboards/` run `make chart`
(`make check` fails while it is stale).

## Upgrade and remove

### Upgrade and re-apply

Re-run `install.sh` with the same flags, or `helm upgrade aid <chart> -n ai-infra-monitoring -f my-values.yaml`.

- A rules or Prometheus A config change restarts `prometheus-raw-0` (about a minute lost; an hour with more than one missing minute is published as incomplete). Apply at most once an hour, not near hh:00.
- Old ConfigMaps stay (unused, safe to delete; the chart keeps them for `helm rollback`).

### Uninstall

**This deletes Prometheus A and B with their volumes and the backup VolumeSnapshots: all GPU-hour history is lost.**
Copy B out first ([operations.md](operations.md#back-up-and-restore-prometheus-b)).

```bash
kubectl kustomize --load-restrictor=LoadRestrictionsNone manifests/overlays/site | oc delete --ignore-not-found -f -
```

`site` is what `install.sh` writes; revert profiling separately. Helm: `helm uninstall aid -n ai-infra-monitoring` keeps the volumes.

# Reference

## install.sh

```bash
./install.sh [--config site.env | --wizard] [--non-interactive] [--yes] \
             [--platform openshift|kubernetes] [--ingress-host HOST] [--registry REG] [--storage-class SC] \
             [--alertmanager LIST|none] [--with-profiling] [--with-backup] [--dry-run]
```

| Flag | Effect (default without it) |
| --- | --- |
| `--config FILE` | Settings from `FILE` (as the wizard writes `site.env`), no questions; flags win. |
| `--wizard`, `--non-interactive`, `--yes` | Ask even without a terminal; never ask (a missing required value is an error); apply without `Apply? [y/N]`. |
| `--platform P` | `openshift` or `kubernetes` (detected). |
| `--ingress-host HOST` | Kubernetes Ingress for Grafana, TLS secret `grafana-ingress-tls` (default: printed `kubectl port-forward`). |
| `--registry REG` | Rewrites image names to `REG`, digests stay (default: public names or your ImageDigestMirrorSet). |
| `--storage-class SC` | Both volumes (cluster default). |
| `--alertmanager LIST` | Comma-separated: `openshift`, `HOST` (port 9093), `HOST:PORT`, `NAMESPACE/SERVICE[:PORT]`, `http(s)://HOST[:PORT]` (https: 443, system CAs); `none` = off. Default: built-in on OpenShift ([below](#openshift-built-in-alertmanager)), none on Kubernetes. |
| `--with-profiling` | [DCGM profiling overlay](#dcgm-profiling-recommended) (default: busy falls back to `degraded="true"`). |
| `--with-backup` | [Backup overlay](#back-up-prometheus-b) (default: no snapshots of B). |
| `--dry-run` | Render only. |

It writes `manifests/overlays/site/`, creates Secret `loki-token` (and `grafana-admin` on Kubernetes), applies, checks health and
prints the Grafana URL. Re-running is safe with the same flags.

### The wizard

In a terminal, without `--config` or `--non-interactive`, `install.sh` detects (read-only) the platform pieces (OpenShift version,
Alertmanager, GPU Operator, Kueue, LokiStack, MaaS, LiteLLM, Mattermost, storage and snapshot classes) and asks one question per
setting with the detected value in brackets (`[Enter]` keeps it, `-` clears it, a bad answer is asked again). It never asks for a
password or key, only names of existing Secrets, and says which key is missing: `REMOTE_WRITE_SECRET` needs `token` or
`username` + `password`; `BOT_SECRET` needs `litellm-key`, `slash-token` (and `chat-key` with a chat model).

It writes `site.env` (mode 600, regex-checked, read back by `--config`) and `values-site.yaml` for the
[ai-platform chart](#one-place-the-ai-platform-chart) or Argo CD. Nothing is applied before `Apply? [y/N]`. With `BOT=y` the bot comes from `charts/ai-platform-addons` ([Add-ons](#add-ons)); add `llm-budget-bot.<BOT_NAMESPACE>.svc`
to Mattermost's `AllowedUntrustedInternalConnections`.

## Helm values

All values: [charts/ai-infra-dashboard/values.yaml](../charts/ai-infra-dashboard/values.yaml). Namespace = release namespace (`-n`).

| Value | Default | Meaning |
| --- | --- | --- |
| `platform` | `openshift` | `openshift` or `kubernetes` (`global.platform` wins). |
| `gpuOperatorNamespace` | `nvidia-gpu-operator` | Namespace of the dcgm-exporter (upstream usually `gpu-operator`). |
| `kueue.namespace`, `kueue.apiVersion` | `openshift-kueue-operator`, `v1beta2` | `kueue.enabled=false` drops the scrape job. |
| `alertmanager` | empty | Like `--alertmanager` (escape the comma in `--set`); empty = built-in on OpenShift, none on Kubernetes. |
| `maas.gateway` | empty | `namespace/name`; empty = found at install. |
| `releaseImages` | `true` | OpenShift: oauth-proxy and `oc` from the cluster's image streams. |
| `global.imageRegistry`, `imagePullSecrets` | empty, `[]` | Mirror registry; pull secrets. |
| `storageClass` | empty | Prometheus volumes; empty = cluster default. |
| `loki.url`, `loki.appUrl` | `openshift-logging` gateway | Infrastructure and application tenants. |
| `namespace.create` | `false` | Create the release namespace (then no `--create-namespace`). |
| `remoteWrite.agg`, `.raw`, `.secrets` | `[]` | Extra `remote_write` entries for B and A; Secrets mounted at `/etc/prometheus/remote-write/<name>/`. |
| `openshift.scc.create` | `false` | SCC `<ns>-restricted`, only when `restricted-v2` is unavailable. |

## One place: the ai-platform chart

`charts/ai-platform` installs everything from one `values.yaml`: namespaces, ServiceAccounts, RBAC, optional SCC, remote
write, Prometheus A and B, Grafana, kube-state-metrics, backup, alerting and the [add-ons](#add-ons).

```bash
helm dependency build charts/ai-platform          # file:// dependencies, works offline
helm install aip charts/ai-platform -n ai-infra-monitoring \
  --set ai-infra-dashboard.litellm.namespace=<litellm-ns> --set addons.bot.litellmUrl=http://litellm.<litellm-ns>.svc:4000
```

- Before: Secret `llm-budget-bot` ([Add-ons](#add-ons)) in `addons.bot.namespace.name` (default `llm-budget-bot`; existing: `addons.bot.namespace.create=false`). The chart creates the release namespace (no `--create-namespace`); Secret `litellm-metrics-token` (key `token`) goes in afterwards.
- Argo CD and `helm template`: set `ai-infra-dashboard.releaseImages=false` and `ai-infra-dashboard.maas.gateway`; create Secrets outside Git.
- Set `global.platform`, `global.imageRegistry`, `global.imagePullSecrets` once; then `ai-infra-dashboard.*` ([Helm values](#helm-values)) and `addons.*`.

## Manual install

Create `manifests/overlays/my-site/kustomization.yaml` with `resources: [../openshift]` (or `../kubernetes`; add `../agg-backup` for backup)
and an `images:` list mapping each image of `images.txt` to `REGISTRY/...` (`newName`). Edit the [parameters](#parameters), then:

```bash
kubectl kustomize --load-restrictor=LoadRestrictionsNone manifests/overlays/my-site | oc apply --server-side -f -
```

`--server-side` is needed (the rules ConfigMaps exceed the 256 KiB annotation limit); `LoadRestrictionsNone` lets the manifests read
`rules/` and `dashboards/`. Then create the [Loki token](#loki-token).

## Parameters

`install.sh` fills these in. Manual install: edit `manifests/base/params.env`.

| Name | Default | Meaning |
| --- | --- | --- |
| `RETENTION_RAW`, `RETENTION_AGG` | `30d`, `180d` | Prometheus A and B retention. |
| `STORAGE_RAW`, `STORAGE_AGG` | `50Gi`, `10Gi` | Volume sizes. |
| `STORAGE_CLASS` | `gp3-csi` | **Change this** (sandbox AWS class): use one from `oc get sc` or the volumes stay unbound. |
| `LOKI_URL`, `LOKI_TENANT` | `openshift-logging` gateway, `infrastructure` | Loki data source. |
| `LOKI_APP_URL`, `LOKI_APP_TENANT` | same gateway, `application` | `loki-application`. |

Volumes cannot change after first install (grow one: `oc -n ai-infra-monitoring edit pvc data-prometheus-raw-0`).
`PARAM` lines in `manifests/base/config/` hold the Alertmanager address (identical in `prometheus-raw.yml` and `prometheus-agg.yml`;
`make check` fails if they differ), selectors, namespaces and Kueue API version. Thresholds: [operations.md](operations.md#thresholds-to-tune).

### Loki token

Secret `loki-token` is a service account token of `loki-reader`, filled by Kubernetes, no expiry. An old Opaque `loki-token`
(1 year) must be replaced first, or Helm and Argo CD fail on it:

```bash
oc -n ai-infra-monitoring delete secret loki-token   # then re-run install.sh, or sync Argo CD / helm upgrade
```

Check: `LOKI_TOKEN=<token> tools/loki-preflight.sh https://<route-host> infrastructure` (route: `oc -n openshift-logging get route logging-loki`); both tenants must give HTTP 200.

## Alertmanager

Prometheus A and B share one Alertmanager: `--alertmanager HOST`, or by hand the same block in
`manifests/base/config/prometheus-raw.yml` and `prometheus-agg.yml`:

```yaml
alerting:
  alertmanagers:
    - static_configs:
        - targets: [alertmanager:9093]   # add scheme, path_prefix, tls_config or authorization as needed
```

Check (also `prometheus-agg-0`): `oc -n ai-infra-monitoring exec prometheus-raw-0 -c prometheus -- wget -qO- localhost:9090/api/v1/alertmanagers`.

- Inhibit rules: [promql-guide.md](promql-guide.md#alertmanager-inhibit-rules-recommended). Never inhibit `AiInfraWatchdog` or `AiInfraWatchdogAgg`; route both to a dead man's switch.
- Runbook links point to [runbooks.md](runbooks.md) on GitHub; on a closed network rewrite the prefix as shown at the top of that file.

### OpenShift built-in Alertmanager

Default on OpenShift (`--alertmanager openshift`; Helm: `alertmanager` empty or `openshift`): both Prometheus send to `alertmanager-main`
on `:9094` (HTTPS) with a projected token of ServiceAccount `prometheus`, via RoleBinding `ai-infra-monitoring-prometheus-alertmanager-edit`
in `openshift-monitoring`. Alerts share the platform's routes; inhibit rules mean editing its Secret `alertmanager-main`.
Keep your own too: `--alertmanager openshift,alertmanager`.

## Overlays

### DCGM profiling (recommended)

Without it the efficiency and per-GPU limit panels are empty and busy falls back to `DCGM_FI_DEV_GPU_UTIL_RATIO` (`degraded="true"`).
It adds thermal, Fabric Manager, ECC, PCIe and NVLink signals, a ConfigMap in `nvidia-gpu-operator` and a ClusterPolicy patch. Read the
header of `manifests/overlays/dcgm-profiling/kustomization.yaml` first (revert command there). `--with-profiling` does this, or:

```bash
oc get clusterpolicy                                   # note the name
oc apply -k manifests/overlays/dcgm-profiling
oc patch clusterpolicy <name> --type merge -p "$(cat manifests/overlays/dcgm-profiling/clusterpolicy-patch.yaml)"
```

### Back up Prometheus B

B holds the only copy of up to six months of billing numbers. With a CSI snapshot driver use `--with-backup`, or add `../agg-backup`
to your overlay after setting `SNAPSHOT_CLASS` and `KEEP` (default 14) in its `params.env`. CronJob `prometheus-agg-backup` snapshots
`data-prometheus-agg-0` daily at 02:30. First snapshot now (restore: [operations.md](operations.md#back-up-and-restore-prometheus-b)):

```bash
kubectl -n ai-infra-monitoring create job --from=cronjob/prometheus-agg-backup prometheus-agg-backup-first
oc -n ai-infra-monitoring get volumesnapshot -l app.kubernetes.io/managed-by=prometheus-agg-backup
```

## Grafana

Provisioned, read-only data sources: `prometheus-raw` (default), `prometheus-agg`, `loki`, `loki-application` (Secret `loki-token`);
on OpenShift also `openshift-monitoring` (Thanos Querier) and `alertmanager` (built-in); `alertmanager-external` (OpenShift) or
`alertmanager` (Kubernetes) for the first `--alertmanager` entry that is not `openshift`.

- URL: `oc -n ai-infra-monitoring get route grafana`, or printed by `install.sh`. Dashboards: folder "GPU usage".
- OpenShift sign-in: your login (anyone who can `get` the `grafana` service, e.g. role `view`). Kubernetes: `admin`, password in Secret `grafana-admin`.
- For another log collector edit the Loki labels in `tools/gen-dashboards.py` and regenerate, or override in the URL (`&var-ns_label=namespace`).

## Argo CD

OpenShift GitOps on OpenShift, upstream Argo CD on Kubernetes; works in a closed network. Files: [deploy/argocd](../deploy/argocd).
Check: `bash tests/test-argocd.sh`.

### One Application for everything (recommended)

One Application deploys `charts/ai-platform`. Pick an overlay in `deploy/argocd/overlays/`: `openshift-oci`, `openshift-git`
(namespace `openshift-gitops`), `kubernetes-oci`, `kubernetes-git` (namespace `argocd`). Edit only its `site.yaml`: `repoURL`
(OCI: `registry.internal.example:5000/charts`, no `oci://`; Git: `https://git.internal.example/platform/ai-infra-dashboard.git`),
`revision` (OCI: chart version e.g. `0.0.0-g023818f`; Git: branch, tag or commit) and `imageRegistry` (your mirror).
More values: `spec.source.helm.valuesObject` in [base/app-platform.yaml](../deploy/argocd/base/app-platform.yaml). One Application per
chart instead: replace `../../base` with `../../base-split` in the overlay's `kustomization.yaml`.

### OpenShift GitOps

1. Mirror the `redhat-operators` catalog (package `openshift-gitops-operator`, oc-mirror) and install it:

   ```bash
   oc apply -f deploy/argocd/operator/openshift-gitops.yaml
   oc -n openshift-gitops wait --for=condition=Ready pod --all --timeout=600s
   ```

2. [Push the charts](#push-the-charts-to-the-internal-registry) or mirror this repository to Git, and [register it](#register-the-repository).
3. Edit `site.yaml`, check [Values to set](#values-to-set), then `oc apply -k deploy/argocd/overlays/openshift-oci`. This also applies
   ClusterRole `ai-platform-argocd-deployer` (without it: `ComparisonError ... forbidden`).
   **It has `bind` and `escalate` on RBAC, close to cluster-admin: review it.**
4. Open the console (`oc -n openshift-gitops get route openshift-gitops-server`), the first sync runs by itself; after that every push to Git is applied (`automated`, prune and self-heal).

### Upstream Argo CD on Kubernetes

1. Install Argo CD from your mirror (namespace `argocd`).
2. Create Secret `grafana-admin` (key `password`) in `ai-infra-monitoring` (a generated one changes on every render).
3. Push or mirror the charts, [register the repository](#register-the-repository), edit `site.yaml`, then `kubectl apply -k deploy/argocd/overlays/kubernetes-oci`; check `argocd app diff ai-platform`, sync.

### Values to set

Argo CD renders with `helm template`, where `lookup` returns nothing. Set (umbrella chart: under `ai-infra-dashboard:`; `base-split`: top level):

- `releaseImages: false` with `images.oauthProxy` and `images.cli` (`oc get istag -n openshift oauth-proxy:v4.4 cli:latest -o jsonpath='{..dockerImageReference}'`); otherwise the pinned `registry.redhat.io` images are used (save them without `SKIP_REDHAT=1`).
- `maas.gateway` (`oc get gateway -A`; default `openshift-ingress/maas-default-gateway`).
- `grafana.adminSecret` (Kubernetes).
- `gpuOperatorNamespace`, `kueue.*`, `loki.*`, `storageClass`, `alertmanager`: [Helm values](#helm-values). `backup.enabled`, `backup.snapshotClass` (off by default).

### Push the charts to the internal registry

```bash
helm registry login registry.internal.example:5000
helm push ai-platform-<chart-version>.tgz oci://registry.internal.example:5000/charts   # base-split: also the other two charts
```

### Register the repository

A Secret labelled `argocd.argoproj.io/secret-type: repository` in the Argo CD namespace (`openshift-gitops` or `argocd`):

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: internal-charts
  namespace: openshift-gitops      # or argocd
  labels:
    argocd.argoproj.io/secret-type: repository
stringData:
  name: internal-charts
  type: helm                 # Git mirror: type git, url https://git.internal.example/...
  url: registry.internal.example:5000/charts
  enableOCI: "true"
  username: <user>
  password: <token>          # never commit
```

Internal CA: add the host to ConfigMap `argocd-tls-certs-cm` (OpenShift GitOps: `spec.tls.initialCerts` in the `ArgoCD` resource).

## Add-ons

`charts/ai-platform-addons`: by default only the `/llm` budget bot (answers `/llm` in Mattermost with the user's LiteLLM
tokens, spend and budget left; `/llm <question>` is answered by `bot.chatModel`), talking to a LiteLLM and Mattermost you
already run. The Mattermost username must be the LiteLLM user ID. `values-sandbox.yaml` adds LiteLLM, Mattermost and
simulators (code in `files/`, objects in `templates/`).

### Bot on an existing LiteLLM and Mattermost

1. **LiteLLM key.** A read-only `proxy_admin_viewer` user (UI: Internal Users, Admin Viewer) is the bot's `litellm-key`. For `/llm <question>` also make a small-budget key (`/key/generate` with `max_budget`): `chat-key`.

   ```bash
   curl -s https://litellm.internal/user/new -H "Authorization: Bearer $MK" -H 'Content-Type: application/json' \
     -d '{"user_id": "llm-budget-bot", "user_role": "proxy_admin_viewer"}' | jq -r .key
   ```

2. **Slash command.** Enable custom slash commands, then add one (trigger `llm`, POST, autocomplete; URL `http://llm-budget-bot.llm-budget-bot.svc:8080/`, or `https://<bot.expose.host>/`) and copy its token. Add `llm-budget-bot.llm-budget-bot.svc` to `ServiceSettings.AllowedUntrustedInternalConnections`.

   ```bash
   mmctl command create <team> --title "LLM budget" --trigger-word llm --url http://llm-budget-bot.llm-budget-bot.svc:8080/ \
     --creator <admin user> --response-username llm-budget --autocomplete --post
   ```

3. **Secret** (the chart never generates it; several teams: one slash command each, tokens comma-separated):

   ```bash
   oc create namespace llm-budget-bot
   oc -n llm-budget-bot create secret generic llm-budget-bot --from-literal=litellm-key=<viewer key> \
     --from-literal=slash-token=<slash command token> --from-literal=chat-key=<chat key, optional>
   ```

4. **Image** `registry.access.redhat.com/ubi9/python-312` goes in with `ADDONS=bot tools/images.sh save ./images` and `ADDONS=bot tools/images.sh load ./images REGISTRY` (`ADDONS=1`: every add-on image).

5. **Install:**

   ```bash
   helm install aid-addons charts/ai-platform-addons -n llm-budget-bot \
     --set bot.namespace.create=false --set bot.litellmUrl=https://litellm.internal \
     --set global.imageRegistry=REGISTRY --set bot.chatModel=<model, optional>
   ```

   Internal CA for LiteLLM: `--set bot.caBundle.configMap=<name>` (key `ca-bundle.crt`). Mattermost outside the cluster: `--set bot.expose.enabled=true --set bot.expose.host=<host>`.

6. **Test:** `/llm` in Mattermost as a LiteLLM user; logs: `oc -n llm-budget-bot logs deploy/llm-budget-bot`.

### Sandbox: everything in one cluster

```bash
helm install aid-addons charts/ai-platform-addons -n default -f charts/ai-platform-addons/values-sandbox.yaml
```

The bot sits in namespace `mattermost` (teams need Kueue). Then by hand: LiteLLM keys as in step 1 (user `admin`, password from
`oc -n litellm extract secret/litellm --keys=master-key --to=-`) and Secret `litellm-sim-keys` in `llm-sim` (`keys.json`; aliases in
`charts/ai-platform-addons/files/sim.py`); Mattermost `mattermost.siteUrl`, team and users via `oc -n mattermost exec deploy/mattermost -- mmctl --local ...`,
the slash command as in step 2 (URL `http://llm-budget-bot.mattermost.svc:8080/`), Secrets `llm-budget-bot` in `mattermost` and `mattermost-sim-users` in `llm-sim` (`users.json`).

#### Mattermost Enterprise

The chart runs Team Edition. Load the Enterprise image with `examples/mattermost/load-image.yaml`, then `helm upgrade aid-addons
charts/ai-platform-addons --reuse-values --set images.mattermost.repository=<repo> --set images.mattermost.tag=<tag> --set images.mattermost.digest=sha256:<digest>`.
**A Mattermost database never goes back to an older version**: newer Team Edition to older Enterprise needs a new database
(`examples/mattermost/mattermost-enterprise.yaml`). Upload the license from Secret `mattermost-license` through stdin
(`oc -n mattermost extract secret/mattermost-license --keys=license --to=- | oc -n mattermost exec -i deploy/mattermost -- mmctl --local license upload /dev/stdin`).

### Secrets, upgrades and Argo CD

LiteLLM (`master-key`, `db-password`) and Mattermost (`db-password`) Secrets are generated on first install and kept via `lookup`.
Under `helm template` and Argo CD `lookup` returns nothing, so create them first and set `litellm.existingSecret` /
`mattermost.existingSecret`; the bot Secret is never generated. Uninstall keeps namespaces and volume claims.

```bash
oc -n litellm create secret generic litellm --from-literal=master-key="sk-$(openssl rand -hex 16)" \
  --from-literal=db-password="$(openssl rand -hex 16)"
```

### Values

All in `charts/ai-platform-addons/values.yaml`: `global.platform`, `global.imageRegistry`, `global.imagePullSecrets`, `storageClass`;
`bot.*` (`enabled`, `litellmUrl`, `existingSecret`, `chatModel`, `caBundle.configMap`, `expose.enabled`/`.host`, `namespace.create`);
`litellm`, `mattermost`, `llmSim`, `teams`, `lifecycle` (`enabled: false` by default).

Check: `bash tests/check-addons-chart.sh`.
