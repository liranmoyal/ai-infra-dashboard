# Argo CD

Deploy everything with Argo CD: OpenShift GitOps on OpenShift, upstream Argo CD on Kubernetes. Works in a closed
network: the charts come from your internal OCI registry or a Git mirror, the images from your mirror.

Files: [deploy/argocd](../deploy/argocd).

## One Application for everything (recommended)

One Application deploys the umbrella chart `charts/ai-platform`: the dashboard, the add-ons, namespaces, service
accounts, SCC and remote write, all from one `values.yaml`.

| Overlay | Argo CD | Charts from |
| --- | --- | --- |
| `overlays/openshift-oci` | OpenShift GitOps (`openshift-gitops`) | Internal OCI registry |
| `overlays/openshift-git` | OpenShift GitOps (`openshift-gitops`) | Internal Git mirror |
| `overlays/kubernetes-oci` | Upstream Argo CD (`argocd`) | Internal OCI registry |
| `overlays/kubernetes-git` | Upstream Argo CD (`argocd`) | Internal Git mirror |

Edit only `site.yaml` in your overlay:

| Key | OCI | Git |
| --- | --- | --- |
| `repoURL` | `registry.internal.example:5000/charts` (no `oci://`) | `https://git.internal.example/platform/ai-infra-dashboard.git` |
| `revision` | Chart version, e.g. `0.0.0-g023818f` | Branch, tag or commit |
| `imageRegistry` | Your image mirror | Your image mirror |

Chart values beyond these: `spec.source.helm.valuesObject` in [base/app-platform.yaml](../deploy/argocd/base/app-platform.yaml)
(all keys: `charts/ai-platform/values.yaml`).

One Application per chart instead: in the overlay's `kustomization.yaml`, replace `../../base` with `../../base-split`
(Applications `ai-infra-dashboard` and `ai-platform-addons`).

## OpenShift GitOps

1. Mirror the `redhat-operators` catalog with the `openshift-gitops-operator` package (oc-mirror).
2. Install the operator. It creates the Argo CD instance `openshift-gitops`:

   ```bash
   oc apply -f deploy/argocd/operator/openshift-gitops.yaml
   oc -n openshift-gitops wait --for=condition=Ready pod --all --timeout=600s
   ```

3. [Push the charts](#push-the-charts-to-the-internal-registry) or mirror this repository to your Git server.
4. [Register the repository](#register-the-repository) in `openshift-gitops`.
5. Edit `deploy/argocd/overlays/openshift-oci/site.yaml` (or `openshift-git`), check the values below, then apply:

   ```bash
   oc apply -k deploy/argocd/overlays/openshift-oci
   ```

   This also applies ClusterRole `ai-platform-argocd-deployer`. The default OpenShift GitOps controller cannot write
   in other namespaces, create namespaces, ClusterRoles or SCCs. Without it, the Application shows a
   `ComparisonError ... forbidden`. The role has `bind` and `escalate` on RBAC: close to cluster-admin. Review it.
6. Open the Argo CD console (`oc -n openshift-gitops get route openshift-gitops-server`), check the diff, press Sync.
   Turn on `automated` in the Application once the diff is clean.

## Upstream Argo CD on Kubernetes

1. Install Argo CD from images in your mirror (namespace `argocd`). Its controller is cluster-admin by default.
2. Create Secret `grafana-admin` (key `password`) in `ai-infra-monitoring`. The overlay sets `grafana.adminSecret`:
   a password the chart generates would change on every render.
3. Push the charts or mirror the repository, and [register it](#register-the-repository) in `argocd`.
4. Edit `deploy/argocd/overlays/kubernetes-oci/site.yaml` (or `kubernetes-git`), then:

   ```bash
   kubectl apply -k deploy/argocd/overlays/kubernetes-oci
   ```

5. Check the diff in the Argo CD UI or `argocd app diff ai-platform`, then sync.

## Values to set

Argo CD renders charts with `helm template`. Helm `lookup` returns nothing, so set what `install.sh` detects or
`lookup` reads on a live cluster:

| Value | Why | Find it with |
| --- | --- | --- |
| `releaseImages: false` and `images.oauthProxy`, `images.cli` | `lookup` of the `openshift/` image streams is empty. Without them the pinned `registry.redhat.io` images are used: save them without `SKIP_REDHAT=1` (after `skopeo login registry.redhat.io`) and load them with `tools/images.sh`. `global.imageRegistry` also rewrites `images.*`. | `oc get istag -n openshift oauth-proxy:v4.4 cli:latest -o jsonpath='{..dockerImageReference}'` |
| `maas.gateway` | MaaS Gateway auto-detection uses `lookup`. Default: `openshift-ingress/maas-default-gateway`. | `oc get gateway -A` |
| `grafana.adminSecret` (Kubernetes) | A generated password changes on every render. | Your Secret name |
| `gpuOperatorNamespace`, `kueue.*`, `loki.*`, `storageClass`, `alertmanager` | `install.sh` detects them; Helm does not. | [Helm values](install.md#openshift-with-helm) |
| `backup.enabled`, `backup.snapshotClass` | Off by default. | `oc get volumesnapshotclass` |

With the umbrella chart, put dashboard values under `ai-infra-dashboard:`. With `base-split`, at the top level.

## Push the charts to the internal registry

`make package` (or the prod folder) has the chart `.tgz` files. Inside the closed network:

```bash
helm registry login registry.internal.example:5000
helm push ai-infra-dashboard-<chart-version>.tgz oci://registry.internal.example:5000/charts
helm push ai-platform-addons-<chart-version>.tgz oci://registry.internal.example:5000/charts
helm push ai-platform-<chart-version>.tgz oci://registry.internal.example:5000/charts
```

The umbrella chart carries its two dependencies inside it. Push the other two only for `base-split`.

## Register the repository

A Secret with label `argocd.argoproj.io/secret-type: repository` in the Argo CD namespace (`openshift-gitops`
or `argocd`):

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: internal-charts
  namespace: openshift-gitops
  labels:
    argocd.argoproj.io/secret-type: repository
stringData:
  name: internal-charts
  type: helm                 # Git mirror: type git, url https://git.internal.example/...
  url: registry.internal.example:5000/charts
  enableOCI: "true"
  username: <user>           # if the registry needs it
  password: <token>
```

Internal CA: add the registry or Git host to the `argocd-tls-certs-cm` ConfigMap (key = host name, value = CA in
PEM). On OpenShift GitOps, set it in the `ArgoCD` resource instead (`spec.tls.initialCerts`), or the operator
overwrites the ConfigMap. Never commit the password: create the Secret by hand or with your secrets tool.

## Check it

```bash
bash tests/test-argocd.sh        # renders every overlay, single and split; part of make check
```
