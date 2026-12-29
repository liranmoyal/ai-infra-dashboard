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

## Use it from an AI agent

The repo ships an [agent skill](https://github.com/liranmoyal/ai-infra-dashboard/tree/main/skills/gpu-usage-per-client) (the open `SKILL.md` format). Your agent installs the stack and then answers usage questions from Prometheus.

<p align="center">
  <img src="docs/images/demo.svg" width="800" alt="Demo: an AI agent installs ai-infra-dashboard with the gpu-usage-per-client skill, then reports GPU-hours and idle GPUs per team (synthetic test data)">
</p>

```bash
npx skills add liranmoyal/ai-infra-dashboard        # Claude Code, Codex, Cursor and other agents
# or copy skills/gpu-usage-per-client/ into your agent's skills folder (for example ~/.claude/skills/)
```

Then ask, for example:

- "Set up GPU usage monitoring per team on my cluster."
- "Which GPUs are held but idle right now?"
- "How many GPU-hours did each team use last week?"

Needs: cluster-admin, the NVIDIA GPU Operator with dcgm-exporter 4.x, a storage class, and `kubectl` or `oc` on the machine running the agent. The skill dry-runs `install.sh` first and asks before it applies anything. It never removes the stack or its GPU-hour history without an explicit yes. Tested on OpenShift 4.20; plain Kubernetes only on kind without GPUs.

## Docs

- [Deploy](docs/install.md): install.sh, Helm, air-gapped, Argo CD, add-ons, upgrade, removal.
- [Operations](docs/operations.md): tested versions, panels that need extras, labels, thresholds, backup, limitations.
- [Runbooks](docs/runbooks.md): one section per alert.
- [PromQL guide](docs/promql-guide.md): every recording rule.
- [From Silicon to Token](https://silicontotoken.web.app/): AI infrastructure field guide.

License: [Apache 2.0](LICENSE)
