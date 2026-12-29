---
name: gpu-usage-per-client
description: Install GPU usage and GPU-hour accounting per client (team, namespace) on Kubernetes or OpenShift AI, then answer questions about it - who holds each GPU, how busy it is, idle GPUs, and GPU-hours per client over any period. Use when the user wants GPU monitoring, GPU chargeback/showback, GPU-hours per team, or idle-GPU detection on a cluster with NVIDIA GPUs.
---

# GPU usage per client on Kubernetes

This skill drives [ai-infra-dashboard](https://github.com/liranmoyal/ai-infra-dashboard) (Apache-2.0): Prometheus, Grafana, recording rules and alerts in one namespace, `ai-infra-monitoring`. It has two jobs:

1. **Install** the stack on the user's cluster.
2. **Answer** usage questions by querying its Prometheus.

Pick the job from the request. If the stack is already installed (`kubectl get ns ai-infra-monitoring` succeeds and pod `prometheus-raw-0` is Running), go straight to **Answer**.

## Requirements (state these to the user before installing)

- A Kubernetes cluster, or OpenShift 4.20 with OpenShift AI 3.x.
- **cluster-admin** for the install.
- NVIDIA GPU Operator with **dcgm-exporter 4.x**. 3.x metric names are not read and every GPU panel stays empty.
- A `ReadWriteOnce` storage class with room for 50 Gi + 10 Gi.
- On the machine running the agent: `kubectl` (or `oc`), `bash`, `python3`, `git`. `helm` 3.8+ only for the Helm path.
- Optional, each fills extra panels: Kueue, LokiStack, LiteLLM, vLLM / llm-d, OpenShift AI Models-as-a-Service.

**Tested on**: OpenShift 4.20 on AWS with real GPUs. Plain Kubernetes was tested on kind without GPUs only. Tell the user this when the target is not OpenShift.

**Network access**: cloning the repo from github.com and pulling the container images listed in `images.txt` (quay.io, docker.io, registry.redhat.io on OpenShift). Nothing calls the internet at run time. For air-gapped clusters, follow `docs/install.md#air-gapped` in the repo.

## Safety rules (always)

- Run every install with `--dry-run` first, show the user what will be created, and apply only after they say yes.
- Never run the uninstall, delete PVCs, or delete namespace `ai-infra-monitoring` unless the user explicitly asks. Warn first: **this deletes all GPU-hour history**.
- `--with-profiling` patches the GPU Operator ClusterPolicy and restarts the DCGM exporter. Ask before using it, and skip it if `kubectl get clusterpolicy -o jsonpath='{.items[0].spec.dcgmExporter.config}'` is not empty.
- Never print Secret values. Refer to Secrets by name only.
- Avoid applying within 5 minutes of the full hour (hh:00); a restart there can mark that hour incomplete.

## Job 1: Install

1. **Check prerequisites** (read-only):
   ```bash
   kubectl auth can-i '*' '*' --all-namespaces            # must be yes
   kubectl get pods -A -l app=nvidia-dcgm-exporter         # note the namespace
   kubectl get pods -A -l app=nvidia-dcgm-exporter -o jsonpath='{.items[0].spec.containers[0].image}'
   # tag is <DCGM>-<exporter>-<os>; both parts must start with 4 (e.g. 4.7.0-4.9.0-ubuntu22.04)
   kubectl get storageclass
   kubectl api-resources --api-group=route.openshift.io    # any output = OpenShift
   ```
   Stop and explain if a requirement is missing.

2. **Get the code.** If the current directory is already a checkout of ai-infra-dashboard (it has `install.sh` and `manifests/`), use it and do not clone again. Otherwise clone, pinned to the latest tag if one exists:
   ```bash
   git clone https://github.com/liranmoyal/ai-infra-dashboard.git && cd ai-infra-dashboard
   TAG=$(git tag --sort=-v:refname | head -1); [ -n "$TAG" ] && git checkout "$TAG"
   ```

3. **Dry run, then apply.** `install.sh` detects the platform, GPU Operator, Kueue, LokiStack and storage.
   - OpenShift: `./install.sh --non-interactive --storage-class <sc> --dry-run`
   - Kubernetes: `./install.sh --platform kubernetes --non-interactive --storage-class <sc> --dry-run`
     Add `--ingress-host <host>` for an Ingress; without it Grafana is reached by port-forward.
   - Add `--with-backup` only if the cluster has a VolumeSnapshotClass and the user wants daily snapshots of the billing data.

   Show the summary, ask, then run the same command without `--dry-run` and with `--yes`. Keep the generated `site.env`; re-running with `--config site.env --yes` is safe.

4. **Attribute namespaces to clients.** Usage is charged to namespace label `client`, else the annotation `openshift.io/requester`, else `client="unattributed"`. List GPU namespaces and ask the user which client owns each, then:
   ```bash
   kubectl label namespace <ns> client=<team>
   ```
   `tools/attribute-namespaces.sh` lists namespaces by source (dry run); `--apply` labels those that only have the requester annotation.

5. **Hand over**: give the Grafana URL that `install.sh` printed. On Kubernetes the login is `admin` with the password in Secret `grafana-admin` (tell the user how to read it themselves; do not print it). Dashboards are in folder "GPU usage". Suggest the day-one checklist in `docs/operations.md` and routing the `AiInfraWatchdog` alert to a dead man's switch.

## Job 2: Answer usage questions

Query Prometheus A (raw, 30 days) or B (hourly billing numbers, 180 days) from inside the pods; no port-forward needed:

```bash
qa() { kubectl -n ai-infra-monitoring exec prometheus-raw-0 -c prometheus -- promtool query instant http://localhost:9090 "$1"; }
qb() { kubectl -n ai-infra-monitoring exec prometheus-agg-0 -c prometheus -- promtool query instant http://localhost:9090 "$1"; }
```

Pick queries from [references/queries.md](references/queries.md). Rules for correct answers:

- **GPU-hours over a period** come from B, from the `_v2` series, **within one GPU model**. Never sum hours across models; report per model.
- **Count only complete hours.** An hour without `client:gpu_hour_complete_v2:1h == 1` is a gap, not zero. Say how many hours were incomplete.
- `degraded="true"` or non-zero `client:gpu_busy_hours_degraded_v2:1h` means "busy" used the rough GPU_UTIL fallback (no profiling overlay). Mention it.
- Efficiency is a ratio: compute it as weighted hours divided by allocated hours over the range, never by averaging hourly ratios.
- `client="unattributed"` means a namespace has no owner; suggest labelling it.
- If the user set a price per GPU-hour, multiply; otherwise report hours only and offer to apply a price they give.

Answer in plain language first (a short table per client and model), then show the query used.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Every GPU panel empty, "No DCGM data" | dcgm-exporter 3.x, or wrong `gpuOperatorNamespace` |
| Volumes stay `Pending` | Storage class missing or wrong; re-run with `--storage-class` |
| `ImagePullBackOff` | Image not reachable; mirror with `tools/images.sh` (see `docs/install.md`) |
| Busy numbers marked degraded | Profiling overlay not applied (`--with-profiling`, ask first) |
| Many incomplete hours | Collection gaps or many short pods; see `docs/operations.md#limitations-what-is-not-verified` |
| MIG or time-sliced GPUs | Not tested; a shared card may count as one GPU. Tell the user. |

Alert runbooks: `docs/runbooks.md`. Every recording rule: `docs/promql-guide.md`.
