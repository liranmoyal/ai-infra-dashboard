# Deploy

[Fast path: OpenShift disconnected](#fast-path-openshift-disconnected) · [Choose your path](#choose-your-path) · [OpenShift](#openshift) · [Kubernetes](#kubernetes) · [Air-gapped](#air-gapped) ·
[Build the packages](#build-the-packages) · [Upgrade and remove](#upgrade-and-remove) · Reference: [install.sh](#installsh),
[Helm values](#helm-values), [One place](#one-place-the-ai-platform-chart), [Manual install](#manual-install), [Parameters](#parameters), [Alertmanager](#alertmanager),
[Overlays](#overlays), [Grafana](#grafana)

## Fast path: OpenShift disconnected

Five commands. Build a fresh package from `main` (older tarballs lack `SKIP_REDHAT`).

**1. On a machine with internet** (this repo, `skopeo`):

```bash
make package                                  # ai-infra-dashboard-<version>.tar.gz and .sha256
SKIP_REDHAT=1 tools/images.sh save ./images   # Grafana, Prometheus, kube-state-metrics; oauth-proxy and oc come from the cluster
```

Carry in the `.tar.gz`, its `.sha256` and the `images` folder.

**2. On the bastion.** It needs only `bash` and `python3`, plus `oc` (or `kubectl`), `helm` for the bot, and `skopeo`
(or `oc`) to load the images. Missing `oc`, `kubectl` or `helm`: the bundled `bin/linux-amd64/` next to `install.sh` or
one folder up is used. No internet, `jq` or `git`. Log in: `oc login` as cluster-admin, `skopeo login <REG>` (or
`podman login <REG>` when `oc` loads the images).

```bash
sha256sum -c ai-infra-dashboard-<version>.tar.gz.sha256 && tar -xzf ai-infra-dashboard-<version>.tar.gz
cd ai-infra-dashboard-<version> && tools/images.sh load ../images <REG>     # checks every digest
./install.sh                                  # the wizard: detects, asks, saves site.env, shows a summary, asks to apply
```

The [wizard](#the-wizard) asks only what it could not find or what is a site choice. Next time, or from a script:
`./install.sh --config site.env --yes`. The flags still work as before:
`./install.sh --registry <REG> --with-profiling --with-backup --non-interactive`.

Alerts go to the built-in Alertmanager on its own, nothing to type. Another one too: `--alertmanager openshift,<host>`
(port 9093 by default; also `NAMESPACE/SERVICE` or a URL). `--alertmanager none` turns alerts off.
Drop what you do not have: `--with-backup` (needs a VolumeSnapshotClass),
`--with-profiling` (restarts the DCGM exporter; it stops if the ClusterPolicy already has its own metrics ConfigMap).
The end prints the Grafana URL and one `label namespace` command per GPU namespace without a `client` label.

### Prod checklist

Before:

- [ ] Fresh package and `images` folder from step 1, `.sha256` checked.
- [ ] Mirror registry `<REG>` and a `skopeo login` to it on the bastion; the cluster pull secret already trusts it.
- [ ] cluster-admin `oc login`; `python3` on the bastion.
- [ ] Alertmanager `host:port`, or none for now.
- [ ] Default storage class (`oc get sc`): 50 Gi + 10 Gi `ReadWriteOnce`. Snapshot class for backup: `oc get volumesnapshotclass`.
- [ ] `oc get clusterpolicy -o jsonpath='{.items[0].spec.dcgmExporter.config}'` is empty: else skip `--with-profiling`.
- [ ] Which team owns each GPU namespace (the `client` label).
- [ ] Time: not 5 minutes either side of hh:00.

Install: step 2. `--dry-run` first, read the detected namespaces, then the real run.

After:

- [ ] `install.sh` ended with targets up and 0 rule errors.
- [ ] Grafana URL opens with the OpenShift login; "Start here" shows GPUs.
- [ ] Run the printed `oc label namespace <ns> client=<team>` commands.
- [ ] First backup: `kubectl -n ai-infra-monitoring create job --from=cronjob/prometheus-agg-backup prometheus-agg-backup-first`.
- [ ] Alerts reach Alertmanager ([Alertmanager](#alertmanager)); route `AiInfraWatchdog` to a dead man's switch.
- [ ] Next day: tune thresholds ([operations.md](operations.md#thresholds-to-tune)).

If a pod is in `ImagePullBackOff`: an image is missing in `<REG>`; rerun `tools/images.sh load`, then `install.sh`.

## Choose your path

| Platform | Method | Command | Details |
| --- | --- | --- | --- |
| OpenShift | install.sh | `./install.sh` | [OpenShift](#openshift-with-installsh) |
| OpenShift | Helm | `helm install aid ai-infra-dashboard-<chart-version>.tgz -n ai-infra-monitoring --create-namespace` | [OpenShift](#openshift-with-helm) |
| OpenShift air-gapped | either | add `--registry REG` (install.sh) or `--set global.imageRegistry=REG` (Helm) | [Air-gapped](#air-gapped) |
| Kubernetes | install.sh | `./install.sh --platform kubernetes` | [Kubernetes](#kubernetes-with-installsh) |
| Kubernetes | Helm | `helm install ... --set platform=kubernetes` | [Kubernetes](#kubernetes-with-helm) |
| Kubernetes air-gapped | either | as above, plus `imagePullSecrets` if needed | [Air-gapped](#air-gapped) |
| OpenShift or Kubernetes | Argo CD | `oc apply -k deploy/argocd/overlays/openshift-oci` (or `kubernetes-oci`, `*-git`) | [Argo CD](argocd.md) |

- `install.sh` detects the platform, storage class, GPU Operator, Kueue and LokiStack, then runs a health check.
- The Helm chart detects nothing. Set [values](#helm-values).
- Both deploy the same objects. Use one method per namespace.

### Prerequisites

- OpenShift 4.20 and OpenShift AI 3.x, or any Kubernetes. cluster-admin for the install.
- NVIDIA GPU Operator with the DCGM exporter running.
- A storage class for `ReadWriteOnce` volumes (50 Gi for Prometheus A, 10 Gi for B).
- The images in `images.txt` in your registry ([Mirror](#mirror)).
- Optional: Loki, Alertmanager, Kueue, a CSI snapshot driver (backup), OpenShift AI MaaS.
- Bastion: `oc` or `kubectl`, `python3`, `bash`. Images: `skopeo`. Helm path: Helm 3.8 or newer.

### Platforms

`manifests/base` is the same everywhere. A platform overlay adds the sign-in. `install.sh` picks OpenShift if the
`route.openshift.io` API exists (`--platform` overrides).

| | `manifests/overlays/openshift` (tested) | `manifests/overlays/kubernetes` |
| --- | --- | --- |
| Sign-in | oauth-proxy, OpenShift login | user `admin`, password in Secret `grafana-admin` |
| Access | Route | `kubectl port-forward`, or Ingress with `--ingress-host` |
| UIDs | restricted-v2 SCC | `runAsUser` 65534 and `fsGroup` |
| Loki CA | OpenShift service CA | system CAs (or plain http) |

The backup image (`ose-cli`, `registry.redhat.io`) needs a pull secret or `--registry` on Kubernetes.

## OpenShift

### OpenShift with install.sh

```bash
./install.sh --registry registry.internal.example:5000
```

Flags: [install.sh](#installsh). Recommended: `--with-profiling` ([DCGM profiling](#dcgm-profiling-recommended)) and
`--with-backup` ([backup](#back-up-prometheus-b)).

### OpenShift with Helm

```bash
helm install aid ai-infra-dashboard-<chart-version>.tgz -n ai-infra-monitoring --create-namespace \
  # optional: --set alertmanager=<host> (default on OpenShift: the built-in one); --set backup.enabled=true --set backup.snapshotClass=<class>
```

The output lists post-install checks to paste. Helm detects nothing, so check these values first (`install.sh`
finds them itself, which is why it is the easier path on OpenShift):

| Value | Find it with |
| --- | --- |
| `gpuOperatorNamespace` | `oc get pods -A -l app=nvidia-dcgm-exporter` |
| `kueue.namespace`, `kueue.apiVersion` | `oc get deploy -A --field-selector metadata.name=kueue-controller-manager`; `oc api-versions \| grep kueue` |
| `loki.url`, `loki.appUrl` | `oc get lokistack -A` (default: `logging-loki` in `openshift-logging`) |
| `storageClass` | `oc get sc` (empty = the default class) |

DCGM profiling is not in the chart: apply its [overlay](#dcgm-profiling-recommended) from the tarball.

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

- The chart creates Secret `grafana-admin` with a random password (or set `grafana.adminSecret`).
- Loki defaults point at OpenShift Logging. Set `loki.url` and `loki.appUrl`, or ignore the empty log panels.

## Air-gapped

Mirror the images, carry the package in, install from your registry.

<a id="mirror"></a>
### Mirror the images

`images.txt` lists every image, pinned by digest. The packages do not contain the images. `ose-oauth-proxy` and
`ose-cli` (backup only) need a Red Hat pull secret on the connected side. On OpenShift both come from the cluster's
release (already mirrored), so you only need them for Kubernetes or `releaseImages=false`. `tests/test-airgap.sh` rehearses the copy with skopeo; `oc-mirror`
itself was not run.

No image to build: the chart runs these upstream images and carries its own dashboards, rules and config.

Recommended, through disk with `tools/images.sh` (needs only `skopeo`; tested by `tests/test-airgap.sh`;
`SKIP_REDHAT=1` skips the two Red Hat images, which OpenShift takes from its release):

```bash
tools/images.sh save ./images                                # connected side (skopeo login registry.redhat.io first)
tools/images.sh load ./images registry.internal.example:5000 # closed side (skopeo login to your registry first)
```

About 3 GB on disk (all architectures). It checks every digest after the load. Then install with `--registry` or `global.imageRegistry` (below).

Option 1, `oc-mirror` v2:

```bash
{ printf 'kind: ImageSetConfiguration\napiVersion: mirror.openshift.io/v2alpha1\nmirror:\n  additionalImages:\n'
  sed 's/^/    - name: /' images.txt; } > imageset-config.yaml
oc-mirror -c imageset-config.yaml file://./mirror-out --v2                            # connected side
oc-mirror -c imageset-config.yaml --from file://./mirror-out docker://REGISTRY --v2   # closed side
```

If you apply the ImageDigestMirrorSet it writes, `--registry` is not needed (all images are pinned by digest).

Option 2, `oc image mirror` (REGISTRY for example `registry.internal.example:5000`):

```bash
while read -r img; do
  ref=${img%@*}; repo=${ref%:*}; tag=${ref##*:}
  oc image mirror --keep-manifest-list=true "${repo}@${img#*@}=REGISTRY/${repo#*/}:${tag}"
done < images.txt
```

Pull access on OpenShift: the mirror's credentials go in the cluster pull secret (a disconnected cluster usually
has them already); nothing per namespace. Kubernetes: create the namespace and a docker-registry secret first, then
Helm with `--set 'imagePullSecrets[0].name=<secret>'` and without `--create-namespace`.
`images.txt` is also in the chart: `tar -xzOf ai-infra-dashboard-<chart-version>.tgz ai-infra-dashboard/images.txt`.

### Carry the package in

Copy the tarball or chart `.tgz` with their `.sha256` files and [verify them](#build-the-packages). In-network OCI
registry for the chart:

```bash
helm push ai-infra-dashboard-<chart-version>.tgz oci://registry.internal.example:5000/charts
helm install aid oci://registry.internal.example:5000/charts/ai-infra-dashboard --version <chart-version> ...
```

### Install from the mirror

```bash
./install.sh --registry registry.internal.example:5000                               # install.sh
helm install aid ai-infra-dashboard-<chart-version>.tgz -n ai-infra-monitoring --create-namespace \
  --set global.imageRegistry=registry.internal.example:5000                            # Helm
```

- `quay.io/prometheus/prometheus` becomes `REGISTRY/prometheus/prometheus`. Digests stay.
- Helm with a pull secret: `--set 'imagePullSecrets[0].name=<secret>'`.
- Nothing calls the internet at run time. Grafana update checks, analytics, plugin downloads and Gravatar are off.

### Rehearse it

`tests/test-airgap.sh` runs all three steps on a laptop (local registry, kind, skopeo, Helm). It needs podman
(or `CTR=docker`), kind, skopeo, helm, kubectl and jq, pulls about 1 GB, and is not part of `make check`.

```bash
KIND_EXPERIMENTAL_PROVIDER=podman bash tests/test-airgap.sh   # SKIP_REDHAT=1 without access to registry.redhat.io
```

## Build the packages

`make package` builds, offline, from the committed state:

- `ai-infra-dashboard-<version>.tar.gz`: `install.sh`, `manifests/`, `dashboards/`, `rules/`, `tools/`, docs, `images.txt`.
  `<version>` is `git describe --tags --always`.
- `ai-infra-dashboard-<chart-version>.tgz`: the Helm chart. The chart version is `<version>` without the `v`
  (`v1.2.0` gives `1.2.0`; untagged `f7f620c` gives `0.0.0-gf7f620c`).

Each has a `.sha256`. Nothing is published online: build them here and carry them in. Verify first:

```bash
shasum -a 256 -c ai-infra-dashboard-<version>.tar.gz.sha256      # or sha256sum -c
shasum -a 256 -c ai-infra-dashboard-<chart-version>.tgz.sha256
tar -xzf ai-infra-dashboard-<version>.tar.gz && cd ai-infra-dashboard-<version>
```

The chart is generated from `manifests/`, `rules/` and `dashboards/`. After changing them, run `make chart`.
`make check` fails while it is stale.

## Upgrade and remove

### Upgrade and re-apply

Re-run `install.sh` with the same flags, or the manual apply.

- A rules or Prometheus A config change restarts `prometheus-raw-0` (about a minute lost). An hour with more than
  one missing minute is published as incomplete. Apply at most once an hour, not near hh:00.
- Each apply leaves the previous ConfigMaps. They are unused and safe to delete.
- Helm: `helm upgrade aid <chart> -n ai-infra-monitoring -f my-values.yaml` (same values as at install). A changed
  value renames its ConfigMap and restarts only the pods that use it.
- The chart keeps replaced ConfigMaps (`helm.sh/resource-policy: keep`) so `helm rollback` works. Delete the old
  ones with `kubectl -n ai-infra-monitoring get cm`. `helm uninstall` leaves them too.

### Uninstall

**This deletes Prometheus A and B with their volumes and the backup VolumeSnapshots. All GPU-hour history is lost.**
Copy Prometheus B out first ([operations.md](operations.md#back-up-and-restore-prometheus-b)).

```bash
kubectl kustomize --load-restrictor=LoadRestrictionsNone manifests/overlays/site | oc delete --ignore-not-found -f -
```

Use the overlay you installed (`site` is what `install.sh` writes). This removes the namespace and the
`ai-infra-monitoring-*` ClusterRoles. Revert the profiling overlay separately (command in its header).

Helm: `helm uninstall aid -n ai-infra-monitoring` keeps the Prometheus volumes and ConfigMaps.
`kubectl delete namespace ai-infra-monitoring` then deletes the history.

# Reference

## install.sh

```bash
./install.sh [--config site.env | --wizard] [--non-interactive] [--yes] \
             [--platform openshift|kubernetes] [--ingress-host HOST] [--registry REG] [--storage-class SC] \
             [--alertmanager LIST|none] [--with-profiling] [--with-backup] [--dry-run]
```

| Flag | Effect | Without it |
| --- | --- | --- |
| `--config FILE` | Settings from `FILE` (as the wizard writes `site.env`), no questions; flags win over it. | |
| `--wizard` | Ask the questions even when stdin is not a terminal (answers piped in). | Asked only in a terminal. |
| `--non-interactive` | Never ask; a missing required value (storage class, bot URL, a Secret) is an error. | |
| `--yes` | Apply without the `Apply? [y/N]` question. | Asked in a terminal. |
| `--platform P` | `openshift` or `kubernetes`. | Detected. |
| `--ingress-host HOST` | Kubernetes: Ingress for Grafana (TLS secret `grafana-ingress-tls`). | Printed `kubectl port-forward`. |
| `--registry REG` | Rewrites image names to `REG`; digests stay. | Public names (or your ImageDigestMirrorSet). |
| `--storage-class SC` | Storage class for both volumes. | Cluster default. |
| `--alertmanager LIST` | Alertmanagers for Prometheus A and B, comma-separated. Default: on OpenShift the built-in one (`openshift`, [below](#openshift-built-in-alertmanager)), on Kubernetes none; `none` turns alerts off. Entries: `openshift`, `HOST` (port 9093), `HOST:PORT`, `NAMESPACE/SERVICE[:PORT]`, `http://HOST[:PORT]`, `https://HOST[:PORT]` (port 443 by default, verified with the system CAs). Grafana gets a data source for the first one that is not `openshift`. |
| `--with-profiling` | [DCGM profiling overlay](#dcgm-profiling-recommended). | Busy falls back to `degraded="true"`. |
| `--with-backup` | [Backup overlay](#back-up-prometheus-b). | No snapshots of Prometheus B. |
| `--dry-run` | Render only. | |

It detects the platform, GPU Operator, Kueue, MaaS (Kuadrant and its gateway) and LokiStack, creates the `loki-token` Secret (and
`grafana-admin` on Kubernetes), writes `manifests/overlays/site/`, applies it, waits, checks health and prints the
Grafana URL. On OpenShift, oauth-proxy and `oc` come from the cluster's release image streams
(`openshift/oauth-proxy:v4.4`, `openshift/cli:latest`): they match the OpenShift version and are mirrored with the
release, so they need no copy. Re-running is safe, but use the same flags or the overlays you left out are not updated.

### The wizard

In a terminal, without `--config` or `--non-interactive`, `install.sh` first detects what is around it, read-only:
the OpenShift version (warns if not 4.20.x), the built-in Alertmanager and Thanos querier, the GPU Operator, Kueue,
LokiStack, MaaS, LiteLLM (namespace and in-cluster URL), Mattermost, the default storage class and the
VolumeSnapshotClass. Then it asks one question per setting, the detected value in brackets: `[Enter]` keeps it, `-`
clears it, an answer that does not match the regex is asked again.

| Setting (`site.env`) | Asked | Regex |
| --- | --- | --- |
| `PLATFORM` | always | `^(openshift\|kubernetes)$` |
| `INGRESS_HOST` | kubernetes | `^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$` |
| `REGISTRY` | always | `host[:port][/path]`: `^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:[0-9]+)?(/[A-Za-z0-9._-]+)*$` |
| `STORAGE_CLASS` | unless the volumes exist (immutable) | `^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$` |
| `ALERTMANAGER` | always (default `openshift` when found) | `openshift` and/or `HOST:PORT`, comma-separated |
| `REMOTE_WRITE_URLS`, `REMOTE_WRITE_SECRET` | always; the Secret only with a URL | `^https?://...`, comma-separated; Secret: Kubernetes name |
| `LITELLM_NAMESPACE` | always | `^[a-z0-9]([-a-z0-9]*[a-z0-9])?$` |
| `GPU_OPERATOR_NAMESPACE`, `KUEUE_NAMESPACE` | only when not found | Kubernetes name |
| `BACKUP`, `PROFILING` | always (profiling: warns that it patches the ClusterPolicy) | `y` or `n` |
| `BOT`, then `BOT_NAMESPACE`, `BOT_LITELLM_URL`, `BOT_CHAT_MODEL`, `BOT_SECRET` | always; the rest with `BOT=y` | `y/n`; name; `^https?://...`; model name; name |

It never asks for a password or key: only the names of Secrets that already exist. It checks them and says which key
is missing: `REMOTE_WRITE_SECRET` in `ai-infra-monitoring` needs `token` (bearer) or `username` and `password`, and
`ca.crt` is used when present; `BOT_SECRET` needs `litellm-key` and `slash-token` (and `chat-key` with a chat model,
[docs/addons.md](addons.md)). Then it writes, next to `install.sh`:

- `site.env` (mode 600): `KEY=value` with a comment per setting. `--config site.env` reads it back: parsed, never
  sourced, every value checked against its regex. A wizard run with an existing `site.env` takes it as defaults.
- `values-site.yaml`: the same settings for the [ai-platform chart](#one-place-the-ai-platform-chart), for
  `helm install aid charts/ai-platform -n ai-infra-monitoring -f values-site.yaml` or the Argo CD Application.

A summary table shows detected against chosen values, and nothing is applied before `Apply? [y/N]` (`--yes` skips it).
With `BOT=y` the bot comes from `charts/ai-platform-addons` (`helm template` and `oc apply`, no Helm release); add
`llm-budget-bot.<BOT_NAMESPACE>.svc` to Mattermost's `AllowedUntrustedInternalConnections`. Without a terminal and
without `--wizard`, nothing is asked and `install.sh` behaves as before.

At the end it lists namespaces that run GPU pods without a `client` label, each with a
`label namespace <ns> client=<team>` command. It never labels anything itself.

## Helm values

All values: [charts/ai-infra-dashboard/values.yaml](../charts/ai-infra-dashboard/values.yaml). Namespace is the
release namespace (`-n`). The chart also creates Secret `loki-token` (long-lived, no renewal) and, on Kubernetes,
`grafana-admin`.

| Value | Default | Meaning |
| --- | --- | --- |
| `platform` | `openshift` | `openshift` or `kubernetes`. |
| `gpuOperatorNamespace` | `nvidia-gpu-operator` | Namespace of the dcgm-exporter (upstream: usually `gpu-operator`). |
| `kueue.namespace` | `openshift-kueue-operator` | Kueue controller namespace; `kueue.enabled=false` drops its scrape job. |
| `litellm.namespace` | `litellm` | LiteLLM gateway namespace. Key: Secret `litellm-metrics-token` ([operations.md](operations.md#litellm-gateway)). |
| `alertmanager` | empty | Like `--alertmanager`. Empty = the built-in one on OpenShift, none on Kubernetes; `none` = off; else `openshift`, `HOST` (port 9093), `HOST:PORT`, `NAMESPACE/SERVICE[:PORT]` , `http://HOST[:PORT]` or `https://HOST[:PORT]` (port 443, system CAs), comma-separated (escape the comma in `--set`). |
| `maas.gateway` | empty | MaaS gateway `namespace/name`; empty = found at install (`maas-default-gateway`, else a Gateway named `*maas*`). |
| `releaseImages` | `true` | OpenShift: oauth-proxy and `oc` from the cluster's release image streams (as `install.sh`). |
| `global.imageRegistry` | empty | Replaces the registry of every image ([Air-gapped](#air-gapped)). |
| `imagePullSecrets` | `[]` | Pull secrets for every pod (Kubernetes with a private registry). |
| `storageClass` | empty | Storage class of the Prometheus volumes; empty = the cluster default. |
| `loki.url`, `loki.appUrl` | `logging-loki` gateway in `openshift-logging` | LokiStack gateway URLs (infrastructure and application tenants). |
| `kueue.apiVersion` | `v1beta2` | Version of `kueue.x-k8s.io` your cluster serves (`oc api-versions \| grep kueue`). |
| `global.platform` | empty | Wins over `platform` (set once in the umbrella chart). |
| `namespace.create`, `namespace.labels` | `false`, `{}` | Create the release namespace (do not also pass `--create-namespace`). |
| `remoteWrite.agg`, `remoteWrite.raw` | `[]` | Extra `remote_write` entries (Prometheus format) for B (long-term GPU-hours) and A (after its write to B). |
| `remoteWrite.secrets` | `[]` | Secrets in the release namespace mounted in both Prometheus at `/etc/prometheus/remote-write/<name>/` (for `basic_auth.password_file`, `tls_config`). |
| `openshift.scc.create` | `false` | SCC `<ns>-restricted` (restricted-v2 fields) bound to the namespace's ServiceAccounts. Only when `restricted-v2` is not available to them. |

## One place: the ai-platform chart

`charts/ai-platform` installs everything from one `values.yaml`: the namespaces, ServiceAccounts, RBAC, the optional
SCC, remote write, Prometheus A and B, Grafana with its data sources, kube-state-metrics, backup, alerting, and
the add-ons. Production defaults: the monitoring stack and the `/llm` Mattermost bot (LiteLLM and Mattermost already
run). `values-sandbox.yaml` adds LiteLLM, Mattermost, the simulators and the lifecycle demo.

```bash
helm dependency build charts/ai-platform          # file:// dependencies, works offline
helm install aip charts/ai-platform -n ai-infra-monitoring \
  --set ai-infra-dashboard.litellm.namespace=<litellm-ns> --set addons.bot.litellmUrl=http://litellm.<litellm-ns>.svc:4000
```

- Before: Secret `llm-budget-bot` (keys `litellm-key`, `slash-token`, `chat-key`) in the bot namespace
  (`addons.bot.namespace.name`, default `llm-budget-bot`; an existing one: `addons.bot.namespace.create=false`).
  The chart creates the release namespace, so no `--create-namespace`, and Secret `litellm-metrics-token` (key `token`)
  goes into it after the install (optional: the LiteLLM panels stay empty until then). A LiteLLM in another cluster
  cannot be scraped this way: point `addons.bot.litellmUrl` at it and scrape it from that cluster.
- Argo CD (and `helm template`): set `ai-infra-dashboard.releaseImages=false` and `ai-infra-dashboard.maas.gateway`
  (no cluster lookups there), and create the Secrets above outside Git.
- Values: `global.platform`, `global.imageRegistry`, `global.imagePullSecrets` once; then `ai-infra-dashboard.*`
  ([Helm values](#helm-values)) and `addons.*` ([addons.md](addons.md)).

ServiceAccounts and RBAC the monitoring stack creates:

| ServiceAccount | Access |
| --- | --- |
| `prometheus` | ClusterRole `<ns>-prometheus`: discover and scrape pods, endpoints, services cluster-wide. With `alertmanager: openshift`: Role `monitoring-alertmanager-edit` in `openshift-monitoring`. |
| `kube-state-metrics` | ClusterRole `<ns>-kube-state-metrics`: list and watch the objects it exports (OpenShift AI, KServe, Ray, Kueue CRs). |
| `grafana` | OpenShift: ClusterRole `<ns>-grafana-auth` (oauth-proxy: token and access reviews), `cluster-monitoring-view`, Role `monitoring-alertmanager-view` in `openshift-monitoring`. |
| `loki-reader` | ClusterRole `<ns>-loki-reader`: read the LokiStack tenants (`get` on `loki.grafana.com`). |
| `metrics-reader` | ClusterRole `<ns>-metrics-reader`: `GET /metrics` only (token for the llm-d scheduler pods). |

Optional SCC (`openshift.scc.create`): `<ns>-restricted`, bound to every ServiceAccount of the namespace.

## Manual install

Create `manifests/overlays/my-site/kustomization.yaml`, edit the [parameters](#parameters), then apply:

```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - ../openshift        # or ../kubernetes; add ../agg-backup for the backup overlay
images:
  - {name: docker.io/grafana/grafana, newName: REGISTRY/grafana/grafana}
  - {name: registry.redhat.io/openshift4/ose-oauth-proxy-rhel9, newName: REGISTRY/openshift4/ose-oauth-proxy-rhel9}
  - {name: registry.k8s.io/kube-state-metrics/kube-state-metrics, newName: REGISTRY/kube-state-metrics/kube-state-metrics}
  - {name: quay.io/prometheus/prometheus, newName: REGISTRY/prometheus/prometheus}
  # with ../agg-backup also:
  # - {name: registry.redhat.io/openshift4/ose-cli-rhel9, newName: REGISTRY/openshift4/ose-cli-rhel9}
```

```bash
kubectl kustomize --load-restrictor=LoadRestrictionsNone manifests/overlays/my-site | oc apply --server-side -f -
oc -n ai-infra-monitoring get pods   # prometheus-raw-0, prometheus-agg-0, kube-state-metrics, grafana
```

- `--server-side`: the rules and dashboards ConfigMaps exceed the 256 KiB client-side annotation limit.
- `--load-restrictor=LoadRestrictionsNone`: the manifests read `rules/` and `dashboards/` from outside `manifests/`.

Then create the [Loki token](#loki-token).

## Parameters

`install.sh` fills these in. Manual install: edit `manifests/base/params.env`.

| Name | Default | Meaning |
| --- | --- | --- |
| `RETENTION_RAW` | `30d` | Prometheus A retention. |
| `RETENTION_AGG` | `180d` | Prometheus B retention. |
| `STORAGE_RAW`, `STORAGE_AGG` | `50Gi`, `10Gi` | Volume sizes. |
| `STORAGE_CLASS` | `gp3-csi` | **Change this** (sandbox AWS class). Use one from `oc get sc` or the volumes stay unbound. |
| `LOKI_URL`, `LOKI_TENANT` | `openshift-logging` LokiStack gateway, `infrastructure` | Read-only Loki data source. |
| `LOKI_APP_URL`, `LOKI_APP_TENANT` | same gateway, `application` | Second data source (`loki-application`). |

Volumes cannot change after first install. To grow one: `oc -n ai-infra-monitoring edit pvc data-prometheus-raw-0`.
Changing `STORAGE_CLASS` later has no effect.

Lines marked `PARAM` in `manifests/base/config/`:

- `prometheus-raw.yml`: Alertmanager address (`targets: []`); model-pod label selectors of the `vllm`, `llm-d` and
  `llm-d-epp` jobs; Kueue namespace (`openshift-kueue-operator`); Kuadrant namespaces of the `maas-limitador` and
  `maas-authorino` jobs (`kuadrant-system, rh-connectivity-link`); MaaS gateway namespace and name (`openshift-ingress`, `maas-default-gateway`);
  `dcgm-exporter` namespace (`nvidia-gpu-operator`). `install.sh` sets the dcgm-exporter, Kuadrant and MaaS gateway ones.
- `prometheus-agg.yml`: the same Alertmanager block. `make check` fails if the two differ.
- `ksm-crs.yaml`: Kueue API version (`kueue.x-k8s.io/v1beta2` on the sandbox).

Alert thresholds: [operations.md](operations.md#thresholds-to-tune).

### Loki token

Secret `loki-token` holds the token of service account `loki-reader` (ClusterRole
`ai-infra-monitoring-loki-reader`, `manifests/base/loki-reader.yaml`). It is a service account token Secret in the
manifests and the chart, so Kubernetes fills it in and it does not expire. A `loki-token` from an older `install.sh`
(Opaque, 1 year) is replaced on the next run; the type cannot change in place, so Helm or Argo CD fail on it until then:

```bash
oc -n ai-infra-monitoring delete secret loki-token   # then re-run install.sh, or sync Argo CD / helm upgrade
```

Check against the gateway route (`oc -n openshift-logging get route logging-loki`). Both tenants must give HTTP 200:
`LOKI_TOKEN=<token> tools/loki-preflight.sh https://<route-host> infrastructure`.

## Alertmanager

Prometheus A and B use the same Alertmanager. `--alertmanager HOST` (port 9093 by default) sets it. By hand, put the same block in
`manifests/base/config/prometheus-raw.yml` and `prometheus-agg.yml`:

```yaml
alerting:
  alertmanagers:
    - static_configs:
        - targets: [alertmanager:9093]   # host:port; add scheme, path_prefix, tls_config or authorization as needed
```

Check both: `oc -n ai-infra-monitoring exec prometheus-raw-0 -- wget -qO- localhost:9090/api/v1/alertmanagers`
(and `prometheus-agg-0`). The URL must be under `activeAlertmanagers`.

- Inhibit rules: add the list in [promql-guide.md](promql-guide.md#alertmanager-inhibit-rules-recommended). Never
  inhibit `AiInfraWatchdog` (A) or `AiInfraWatchdogAgg` (B). Route both to a dead man's switch.
- Runbook links point to [runbooks.md](runbooks.md) on GitHub. On a closed network, rewrite the prefix as shown at the top of that file (install.sh path; the Helm chart keeps
the GitHub links). `docs/runbooks.md` is also in the tarball.

### OpenShift built-in Alertmanager

On OpenShift, by default (or `--alertmanager openshift`; Helm: `alertmanager` empty or `openshift`) both Prometheus send to `alertmanager-main` on
`:9094` (HTTPS), with a projected token of ServiceAccount `prometheus` (rotated by the kubelet, re-read by
Prometheus) and the service CA, mounted at `/var/run/secrets/openshift-alertmanager`. It adds RoleBinding `ai-infra-monitoring-prometheus-alertmanager-edit` (Role `monitoring-alertmanager-edit`)
in `openshift-monitoring`. Our alerts then share the platform's routes; inhibit rules mean editing its Secret
`alertmanager-main`. To keep your own Alertmanager too: `--alertmanager openshift,alertmanager` (or its `NAMESPACE/SERVICE`; the wizard offers
Services on port 9093 it finds).

Check: `oc -n ai-infra-monitoring exec prometheus-raw-0 -c prometheus -- wget -qO- localhost:9090/api/v1/alertmanagers`
lists both under `activeAlertmanagers`. In Grafana, Alerting > Alert rules > data source `alertmanager` shows them.

## Overlays

### DCGM profiling (recommended)

Without it, the efficiency and per-GPU limit panels are empty and busy falls back to `DCGM_FI_DEV_GPU_UTIL_RATIO`
(`degraded="true"`). It also adds thermal margin, Fabric Manager status (`GpuFabricManagerDown`), ECC, PCIe and
NVLink counters. It adds a ConfigMap in `nvidia-gpu-operator` (change the namespace if needed) and patches the GPU
Operator ClusterPolicy. Read the header of `manifests/overlays/dcgm-profiling/kustomization.yaml` first (the revert
command is there). `--with-profiling` does this, or:

```bash
oc get clusterpolicy                                   # note the name
oc apply -k manifests/overlays/dcgm-profiling
oc patch clusterpolicy <name> --type merge -p "$(cat manifests/overlays/dcgm-profiling/clusterpolicy-patch.yaml)"
```

### Back up Prometheus B

Prometheus B holds the only copy of up to six months of billing numbers. With a CSI snapshot driver
(`oc get volumesnapshotclass`), use `--with-backup`, or add `../agg-backup` to your overlay after setting
`SNAPSHOT_CLASS` and `KEEP` (default 14) in its `params.env`. CronJob `prometheus-agg-backup` snapshots
`data-prometheus-agg-0` daily at 02:30 and keeps the newest `KEEP` (it deletes only snapshots labelled
`app.kubernetes.io/managed-by=prometheus-agg-backup`). First snapshot now:

```bash
kubectl -n ai-infra-monitoring create job --from=cronjob/prometheus-agg-backup prometheus-agg-backup-first
oc -n ai-infra-monitoring get volumesnapshot -l app.kubernetes.io/managed-by=prometheus-agg-backup
```

Restore and re-sync: [operations.md](operations.md#back-up-and-restore-prometheus-b).

## Grafana

Data sources (all provisioned, read-only):

| UID | What | Platform |
| --- | --- | --- |
| `prometheus-raw` (default), `prometheus-agg` | Prometheus A and B. | Both |
| `loki`, `loki-application` | LokiStack gateway, token Secret `loki-token` ([Loki token](#loki-token)). | Both |
| `openshift-monitoring` | Platform metrics via Thanos Querier `:9091`. ClusterRoleBinding to `cluster-monitoring-view`. | OpenShift |
| `alertmanager` | Built-in `alertmanager-main` `:9094` (alerts and silences, read-only). RoleBinding to `monitoring-alertmanager-view` in `openshift-monitoring`. | OpenShift |
| `alertmanager-external` (OpenShift), `alertmanager` (Kubernetes) | The first entry of `--alertmanager` that is not `openshift`. | When set |

OpenShift data sources use the token in Secret `grafana-token` (a long-lived token of ServiceAccount `grafana`) and
the service CA at `/etc/grafana/service-ca`.

- URL: `oc -n ai-infra-monitoring get route grafana` (OpenShift), or printed by `install.sh`.
- OpenShift sign-in: your login. Anyone who can `get` the `grafana` service in `ai-infra-monitoring` gets in (for
  example the `view` role). Kubernetes: `admin`, password from Secret `grafana-admin`.
- Scripts: `curl -H "Authorization: Bearer $(oc whoami -t)" https://<route>/api/search` (no access gives 403).
- Dashboards are in folder "GPU usage". Every Grafana restart signs users out.
- Operator namespaces are detected from running pods, with OpenShift names as fallback.
- Loki tenants, LogQL labels (ViaQ defaults: `kubernetes_namespace_name`, `kubernetes_pod_name`, `kubernetes_host`,
  `log_type`) and the llm-d scheduler pod regex are fixed. For another log collector, change them in
  `tools/gen-dashboards.py` and regenerate, or override in the URL (`&var-ns_label=namespace`).
