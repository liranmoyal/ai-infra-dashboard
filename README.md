# AI Infra Dashboard

GPU usage per client on OpenShift AI: who holds each GPU, how much they use it, and what it costs in GPU-hours.
Prometheus, Grafana, alerts and runbooks in one namespace (`ai-infra-monitoring`). Helm chart or `install.sh`,
air-gapped ready. Cluster-wide monitoring is left alone.

![OpenShift 4.20](https://img.shields.io/badge/OpenShift-4.20-EE0000?logo=redhatopenshift&logoColor=white)
![OpenShift AI 3.x](https://img.shields.io/badge/OpenShift%20AI-3.x-EE0000?logo=redhat&logoColor=white)
![NVIDIA DCGM](https://img.shields.io/badge/NVIDIA-DCGM-76B900?logo=nvidia&logoColor=white)
![Air-gapped](https://img.shields.io/badge/install-air--gapped%20tarball%20%7C%20Helm-555)

![GPU fleet dashboard](docs/images/gpu-fleet.png)

## What you get

- **GPU fleet**: every GPU, who holds it (user, namespace, pod, model), how busy it is, capacity forecast.
- **GPU clients**: GPU-hours per client (allocated, busy, idle) kept 180 days, and the teams wasting the most.
- **Serving and platform**: vLLM and llm-d latency, queue, errors, MaaS, OpenShift AI component health, Loki logs.
- **Alerts with runbooks**: idle GPUs, failing hardware (Xid, ECC, PCIe, heat), capacity, Kueue quota, SLO burn.
- **Any NVIDIA GPU** the NVIDIA GPU Operator exposes: GPU models and server names come from its DCGM metrics, so every GPU node and card shows up on its own, nothing is listed by hand. Also reads vLLM (KServe), llm-d and Kueue. Field notes for L40, RTX 6000 and B300 in [operations](docs/operations.md).

## Deploy

| Platform | Method | Command (as cluster-admin) | Details |
|----------|--------|----------------------------|---------|
| OpenShift | install.sh | `./install.sh` | [OpenShift](docs/install.md#openshift) |
| OpenShift | Helm | `helm install aid ai-infra-dashboard-<chart-version>.tgz -n ai-infra-monitoring --create-namespace` | [OpenShift](docs/install.md#openshift-with-helm) |
| Kubernetes | install.sh | `./install.sh --platform kubernetes` | [Kubernetes](docs/install.md#kubernetes) |
| Kubernetes | Helm | `helm install ... --set platform=kubernetes --set gpuOperatorNamespace=gpu-operator` | [Kubernetes](docs/install.md#kubernetes-with-helm) |
| Air-gapped | either | `tools/images.sh save` / `load REG`, then `--registry REG` or `--set global.imageRegistry=REG` | [Fast path](docs/install.md#fast-path-openshift-disconnected) |
| OpenShift or Kubernetes | Argo CD | `oc apply -k deploy/argocd/overlays/openshift-oci` (one Application for everything) | [Argo CD](docs/argocd.md) |

## Quick start

```bash
./install.sh                                # prints the Grafana URL; alerts go to the built-in Alertmanager
oc label namespace <ns> client=<team>        # who pays for each namespace; unlabelled GPU use shows as "unattributed"
```

Open the URL and sign in with your OpenShift login (dashboards are in the folder "GPU usage"). On new GPU hardware,
run the [day-one checklist](docs/operations.md#day-one-checklist).

## Docs

- [Deploy](docs/install.md): install.sh, Helm, air-gapped, upgrade, removal.
- [Operations](docs/operations.md): namespace labels, GPU models, backup, thresholds.
- [Runbooks](docs/runbooks.md): one section per alert.
- [Architecture](docs/architecture.md): data flow, GPU-hour accounting, alert layers, repo layout.
- [PromQL guide](docs/promql-guide.md): every recording rule, with queries to paste into Grafana Explore.
- [Limitations](docs/limitations.md): what was not verified. Tested on a sandbox only (OpenShift 4.20, L4 and T4 GPUs).
- [From Silicon to Token](https://silicontotoken.web.app/): AI infrastructure field guide (Hebrew).

License: [Apache 2.0](LICENSE)
