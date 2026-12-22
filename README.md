# AI Infra Dashboard

GPU usage per client on OpenShift AI: who holds each GPU, how busy it is, and what it costs in GPU-hours.
Prometheus, Grafana, alerts and runbooks in one namespace (`ai-infra-monitoring`). Helm chart or `install.sh`, air-gapped ready.

![GPU fleet dashboard](docs/images/gpu-fleet.png)

- **GPU fleet and clients**: every GPU, its holder (user, namespace, pod, model), load, and GPU-hours per client kept 180 days.
- **Serving and platform**: vLLM, llm-d, MaaS, Kueue, OpenShift AI health, Loki logs.
- **Alerts with runbooks**: idle GPUs, hardware faults, capacity, quota, SLO burn.
- **Any NVIDIA GPU** the GPU Operator's DCGM exporter exposes: nodes and cards are discovered from its metrics, nothing is listed by hand.

## Quick start

```bash
./install.sh                                 # wizard; prints the Grafana URL
oc label namespace <ns> client=<team>        # who pays for each namespace; otherwise "unattributed"
```

Kubernetes: `./install.sh --platform kubernetes`. Helm, air-gapped and Argo CD: [Deploy](docs/install.md).

## Docs

- [Deploy](docs/install.md): install.sh, Helm, air-gapped, Argo CD, add-ons, upgrade, removal.
- [Operations](docs/operations.md): tested versions, panels that need extras, labels, thresholds, backup, limitations.
- [Runbooks](docs/runbooks.md): one section per alert.
- [PromQL guide](docs/promql-guide.md): every recording rule.
- [From Silicon to Token](https://silicontotoken.web.app/): AI infrastructure field guide (Hebrew).

License: [Apache 2.0](LICENSE)
