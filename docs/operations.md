# Operations

[Label namespaces](#label-namespaces-by-client) · [GPU models](#gpu-models) · [Day-one checklist](#day-one-checklist) ·
[Driver upgrades](#gpu-operator-driver-upgrades) · [Back up Prometheus B](#back-up-and-restore-prometheus-b) ·
[Thresholds](#thresholds-to-tune) · [Limitations](#limitations-what-is-not-verified) ·
[Architecture](#architecture-and-status) · Alerts: [runbooks.md](runbooks.md)

## Label namespaces by client

Usage goes to namespace label `client`, else annotation `openshift.io/requester`, else `client="unattributed"` (alert `NamespaceWithoutOwner`).

```bash
oc label namespace <name> client=<client-name>
tools/attribute-namespaces.sh            # dry run: lists namespaces by source
tools/attribute-namespaces.sh --apply    # labels namespaces with only the requester annotation
```

`--apply` never overwrites a label and skips requester values that are not valid labels (emails): label those by hand. `--include-system` adds `openshift-*` and `kube-*`.

## GPU models

Any NVIDIA GPU the GPU Operator's DCGM exporter exposes is counted, on every node. Rules and dashboards hold no model
names or limits: `modelName`, memory, power and temperature limits come from each GPU's own DCGM labels and series,
and thresholds are shares of each GPU's own limits. A new node needs no change.

| Capability | When missing |
|---|---|
| Profiling fields `DCGM_FI_PROF_*` (`dcgm-profiling` overlay) | Busy falls back to `GPU_UTIL`, `degraded="true"` |
| Slowdown temperature | Slowdown = current + `DCGM_FI_DEV_GPU_TEMP_MARGIN_CELSIUS`; neither: `GpuTemperature` blind for that model |
| NVLink counters (GPUs with NVLink) | No NVLink panels; PCIe-only GPUs never fire the NVLink alerts |
| NVSwitch systems | `GpuFabricManagerDown`: status neither 0 (no fabric) nor 3 (success) for 15m |
| MIG mode | `GpuResourceNotCounted` on series with `GPU_I_ID` |

- Keep `DCGM_FI_PROF_NVLINK_TX/RX_BYTES` off: dcgm-exporter 4.9.0 crashloops with them on some NVLink systems.
- **XIDs**: 13, 31, 43, 45, 94, 109, 137 only warn (`GpuXidApplication`); 108 and 147 never alert; 144-150, 154, 155 and unknown codes page as hardware.
- **Lost GPU**: `GpuMissingFromNode`, `GpuMissingFromMetrics` skip nodes in maintenance or younger than 30 minutes. A GPU missing from DCGM shows in `pod:gpu_uncounted:count` and `GpuNodeWithoutMetrics`.

### Day-one checklist

About 10 minutes, read-only, after installing with the profiling overlay. Queries go to Prometheus A:

```bash
q() { oc -n ai-infra-monitoring exec prometheus-raw-0 -- promtool query instant http://localhost:9090 "$1"; }
```

1. Exporter: `oc -n nvidia-gpu-operator get pods -l app=nvidia-dcgm-exporter` (no restarts); its log has no `profil|dcp|not supported|error` lines.
2. Models and counts: `q 'count by (modelName) (DCGM_FI_DEV_GPU_UTIL_RATIO{job="dcgm-exporter"})'` totals `q 'sum(kube_node_status_capacity{resource="nvidia_com_gpu"})'`.
3. Every field per model (each count equals that model's GPU count from step 2):
   ```bash
   q 'count by (modelName, __name__) ({job="dcgm-exporter", __name__=~"DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO|DCGM_FI_PROF_SM_UTIL_RATIO|DCGM_FI_DEV_FB_USED_BYTES|DCGM_FI_DEV_FB_CAPACITY_BYTES|DCGM_FI_DEV_BOARD_POWER_WATTS|DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS|DCGM_FI_DEV_GPU_TEMP_CELSIUS|DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS|DCGM_FI_DEV_GPU_TEMP_MARGIN_CELSIUS|DCGM_FI_DEV_CLOCKS_EVENT_REASONS|DCGM_FI_DEV_FABRIC_MANAGER_STATUS"})'
   ```
   GR_ENGINE missing: that model is `degraded="true"`. Slowdown or margin: at least one per GPU. Fabric Manager: NVSwitch systems only. `DCGM_FI_DEV_XID_ERROR` has no series until a first XID.
4. Derived series cover every GPU: `q 'count by (modelName, degraded) (gpu:busy:ratio)'`; `q 'count by (modelName) (gpu:temperature_to_slowdown:ratio)'`. Limits match the spec sheet: `q 'max by (modelName) (DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS)'`, `q 'max by (modelName) (DCGM_FI_DEV_FB_CAPACITY_BYTES)'`.
5. During a GPU job `q 'max by (modelName) (DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO)'` is above 0 and below `q 'max by (modelName) (DCGM_FI_DEV_GPU_UTIL_RATIO)'`.
6. Joins: `q 'count(DCGM_FI_DEV_GPU_UTIL_RATIO{pod!=""})'` equals `q 'sum(pod:gpu_requested:count)'`; with a multi-GPU pod running, `q 'pod:gpu_uncounted:count > 0'` and `q 'gpu:allocated:share < 1'` are empty.
7. NVSwitch systems: `q 'DCGM_FI_DEV_FABRIC_MANAGER_STATUS != 0'` is 3 on every GPU. MIG off (unless intended): `q 'count by (node) ({job="dcgm-exporter", GPU_I_ID!=""})'` is empty.
8. NVLink (GPUs with NVLink): `q 'count by (modelName, __name__) ({job="dcgm-exporter", UUID!="", __name__=~"DCGM_FI_DEV_NVLINK_.*_TOTAL"})'` equals the GPU count per reported field (empty for PCIe-only). During a multi-GPU job `q 'max by (modelName) (rate(DCGM_FI_DEV_NVLINK_TX_BYTES_TOTAL{UUID!=""}[5m]))'` is above 0. `q 'count by (__name__) ({job="dcgm-exporter", nvlink!=""})'` shows per-link copies (up to 18 per GPU; drop them in the scrape config if the series count hurts). On the node `nvidia-smi nvlink -s` shows every link Active.

## GPU Operator driver upgrades

Set `spec.driver.upgradePolicy.podDeletion.deleteEmptyDir: true` in the ClusterPolicy: KServe pods use `emptyDir` and block the upgrade otherwise. This package does not apply it.

Known issue: RHAIIS vLLM 3.2.4 images crash with CUDA error 803 on driver 595.x. After a driver upgrade, check the driver version first.

## Back up and restore Prometheus B

B (`prometheus-agg-0`, volume `data-prometheus-agg-0`) holds the only copy of up to six months of billing numbers; A cannot rebuild it after 30 days. With CSI snapshots install the [backup overlay](install.md#back-up-prometheus-b) (`PrometheusAggBackupStale` fires after 26 hours).

- **Restore**: scale `prometheus-agg` to 0, create PVC `data-prometheus-agg-0` (same size and class) with `dataSource: {apiGroup: snapshot.storage.k8s.io, kind: VolumeSnapshot, name: <snapshot>}`, scale to 1.
- **No snapshots**: `oc -n ai-infra-monitoring exec prometheus-agg-0 -- tar cf - -C /prometheus . > prometheus-agg-backup.tar`. Keep copies outside the cluster and practise a restore.
- A keeps finalized hours 30 days (`RETENTION_RAW`): do not delete its volume while B is missing hours.

### Re-sync Prometheus B from A

When `FinalizedHourMissingInAgg` fires but `FinalizedHourMissing` does not (A has the hour). Times are Unix milliseconds, a little wider than the gap:

```bash
NS=ai-infra-monitoring; FROM=<start-ms>; TO=<end-ms>
oc -n $NS exec prometheus-raw-0 -- promtool tsdb dump-openmetrics \
  --match='{__name__=~"client:.*_v[12]:1h"}' --min-time=$FROM --max-time=$TO /prometheus > finalized.om
oc -n $NS cp finalized.om prometheus-agg-0:/prometheus/finalized.om
oc -n $NS exec prometheus-agg-0 -- promtool tsdb create-blocks-from openmetrics /prometheus/finalized.om /prometheus
oc -n $NS exec prometheus-agg-0 -- rm /prometheus/finalized.om
```

B merges overlaps at the next compaction. Check the hour on the GPU clients dashboard.

## LiteLLM gateway

Optional. A scrapes job `litellm`; row "Gateway (LiteLLM)" of Serving fills; alerts LlmUserSpamming, LlmUserRateLimited, LlmBudgetNearlyExhausted, LiteLLMDeploymentFailing, LiteLLMDown ([runbooks](runbooks.md#llmuserspamming)). Without LiteLLM nothing fires.

1. Enable metrics (do not use `prometheus_metrics_config`: it emits only what it lists):

   ```yaml
   litellm_settings:
     callbacks: ["prometheus"]
     prometheus_initialize_budget_metrics: true   # budget gauges for every key and team
     prometheus_exclude_labels: [end_user, user_agent, client_ip, user_email]   # optional
   ```

2. From v1.85.0 `/metrics` needs an API key; in v1.114 only an admin role passes (401 otherwise). Create a read-only admin and store its key. The Secret is needed even with `require_auth_for_metrics_endpoint: false`.

   ```bash
   curl -s $LITELLM/user/new -H "Authorization: Bearer $MASTER_KEY" -H 'Content-Type: application/json' \
     -d '{"user_id": "metrics-reader", "user_role": "proxy_admin_viewer", "auto_create_key": false}'
   curl -s $LITELLM/key/generate -H "Authorization: Bearer $MASTER_KEY" -H 'Content-Type: application/json' \
     -d '{"user_id": "metrics-reader", "key_alias": "metrics-reader"}' | jq -r .key > litellm-key.txt
   oc -n ai-infra-monitoring create secret generic litellm-metrics-token --from-file=token=./litellm-key.txt
   ```

   If the target stays down, restart `prometheus-raw-0`.
3. `install.sh` finds the namespace from a Deployment labelled `app.kubernetes.io/name=litellm`, else uses `litellm`; port 4000.

- The `prometheus` callback may be "Enterprise only"; the budget alert needs a `max_budget`. Alerts are per key; a LiteLLM team is not the `client` label: name teams after clients.
- Row "Request path: who, model, GPU" joins a key to its server by `api_base` (KServe service or llm-d gateway path); other URLs (a Route, MaaS) are not joined.

## Sandbox playground

Demo only, chart `charts/ai-platform-addons`: [litellm](../charts/ai-platform-addons/templates/litellm.yaml) gateway; [mattermost](../charts/ai-platform-addons/templates/mattermost.yaml) with `/llm` [bot](../charts/ai-platform-addons/templates/bot.yaml) ([script](../charts/ai-platform-addons/files/llm-budget-bot.py); Mattermost username = LiteLLM user ID); [llm-sim](../charts/ai-platform-addons/templates/llm-sim.yaml) simulated users ([script](../charts/ai-platform-addons/files/sim.py)); [lifecycle](../charts/ai-platform-addons/templates/lifecycle.yaml) and [teams](../charts/ai-platform-addons/templates/teams.yaml) namespaces, Kueue queues, jobs ([script](../charts/ai-platform-addons/files/lifecycle.py)); [alertmanager](../examples/alertmanager/alertmanager.yaml) into Mattermost (`install.sh --alertmanager openshift,alertmanager`, port 9093).

## Thresholds to tune

After a rule change run `make check` and apply ([restart timing](install.md#upgrade-and-re-apply)).

| Alert / setting | Default (file in `rules/`) |
| --- | --- |
| `ClientGpuIdle` (`alerts.rules.yaml`) | `idle_threshold` 0.05, `idle_for` 2h |
| `WorkbenchGpuIdle` (`rhoai`) | busy under 0.05 for 2h; keep at or below your idle-culling timeout |
| `MaasRateLimited` / `MaasGatewayErrors` (`rhoai`) | over 0.2 refused, 15m / over 5% 5xx and 0.1 req/s, 10m |
| `RhoaiComponentNotReady`, `InferenceServiceNotReady` (`rhoai`) | 15m (raise for slow model loads) |
| Serving SLOs (`serving`) | `serving:slo:ratio` 99%; `serving:latency_slo:ratio` 95% with 2.5 s TTFT and 0.1 s inter-token (`le` literals in the `*_good` records) |
| `GpuNvlinkErrors` / `GpuPcieReplays` (`alerts`) | 0.05 per second (NVLink: 30m) |
| Capacity (`capacity`) | `capacity:warning:ratio` 80%, `capacity:critical:ratio` 90% |
| `VllmMetricsMissing` (`health`) | `vllm\|llm-d` image regex; change for other names |
| `LlmUserSpamming` (`gateway`) | 10x daily average and over 1 req/s, 10m |
| `LlmUserRateLimited` (`gateway`) | over 20% 429, over 0.05 req/s, 15m |
| `LlmBudgetNearlyExhausted` / `LiteLLMDeploymentFailing` (`gateway`) | under 10% left / 0.05 failures/s, 10m |
| `LlamaStackNotReady`, `GuardrailsOrchestratorNotReady` (`llamastack`) | 15m |
| Price per GPU-hour | `gpu_hour_price` variable on GPU clients (default 0, costs hidden); keep by changing the default in `tools/gen-dashboards.py` |
| "Reserved but doing nothing" colour | GPU fleet (`tools/gen-dashboards.py`): orange at 0.5 GPUs |

Tests for these are in `rules/tests/`.

- Llama Stack and Guardrails Orchestrator publish no Prometheus metrics in 3.4 (OTLP push); only the CR phase is watched (`config/ksm-crs.yaml`). For request metrics push OTLP to a collector and add a scrape job.
- Scrape limits: `llm-d-epp` drops `model_name` and fails above 5000 series; `litellm` fails above 20000 (LiteLLMDown fires).

## OpenShift AI and Models-as-a-Service

OpenShift AI's own monitoring and MaaS usage dashboard are not duplicated (per-user history and chargeback CSV stay there).

- **Suite state** (`manifests/base/config/ksm-crs.yaml`): DataScienceCluster `<Component>Ready`, InferenceService, LLMInferenceService, RayCluster; row "OpenShift AI and MaaS". A missing CRD is skipped.
- **Workload column** of "Which GPUs each team holds" (`workbench`, `inference`, `ray`, `training`, `other`) comes from pod labels (`notebook-name`, `ray.io/cluster`, `training.kubeflow.org/job-name`, `jobset.sigs.k8s.io/jobset-name`).
- **MaaS** (optional jobs `maas-limitador`, `maas-authorino`, `maas-gateway`): tokens and requests per subscription, refusals, gateway requests and 5xx. A user label needs MaaS `captureUser` (off by default, GDPR). Subscriptions do not map to clients.

With NetworkPolicies on Limitador and Authorino, allow ingress from `ai-infra-monitoring` to port 8080; gateway pods need 15090.

## Alert routing

Every alert has `severity` and `layer`. As in `examples/alertmanager/alertmanager.yaml`:

| Match | Send to | Repeat |
| --- | --- | --- |
| `alertname=~"AiInfraWatchdog\|AiInfraWatchdogAgg"` | dead man's switch | 1m |
| `severity="critical"` | on-call pager | 1h |
| `severity="warning"` | team channel | 12h |

Split by `layer` if teams split that way. Keep the [inhibit rules](promql-guide.md#alertmanager-inhibit-rules-recommended).

## Versions and panels

Tested together on the sandbox (2026-12-22). Older versions are not tested; the stack installs, but panels whose metric names changed stay empty.

| Component | Tested | Minimum for full panels |
|---|---|---|
| OpenShift | 4.20.49 | 4.20 (older not tested); any Kubernetes for the stack itself |
| OpenShift AI | 3.5.6, 3.6.0-ea.2 | 3.x (the suite-state row reads its CRDs) |
| NVIDIA GPU Operator | 26.7.3 (driver 595.91.07, CUDA 13.2) | the one that ships dcgm-exporter 4.x |
| dcgm-exporter | 4.7.0-4.9.0 (DCGM 4.7.0) | **4.x**: 3.x names (`DCGM_FI_DEV_FB_USED`, MiB) are not read, so every GPU panel is empty |
| vLLM | 0.35.0 (KServe and llm-d) | a release with `vllm:kv_cache_usage_perc` (older `vllm:gpu_cache_usage_perc` leaves the KV cache panels empty) |
| llm-d router (EPP) | RHOAI 3.6.0-ea.2 image | the OpenShift AI 3.x LLMInferenceService |
| LiteLLM | 1.114.2 | a release with `litellm_proxy_*` metrics and `callbacks: ["prometheus"]` |
| Kueue | Red Hat 1.5.1 | optional |
| Logging / Loki Operator | 6.6.4 | optional, 6.x (LokiStack with `application` and `infrastructure` tenants) |
| OpenShift GitOps | 1.23.0 | optional, for the Argo CD install |
| Shipped by the stack | Grafana 13.4.0, Prometheus 3.17.0, kube-state-metrics 2.21.0, oauth-proxy 4.20 | nothing to install |

### Panels that need something extra

| Panels | Need | Empty or wrong without it |
|---|---|---|
| Every GPU panel (fleet, teams, cards, VRAM) | dcgm-exporter 4.x | empty ("No DCGM data") |
| Profiling (SM, tensor, DRAM, PCIe, NVLink bytes) | the `dcgm-profiling` overlay and a GPU with profiling counters | "No profiling data" |
| Power limit | a driver that exports `DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS` | "Power limit counter not exported" |
| Slowdown temperature margin | `DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS` (not on every GPU) | falls back to the temperature limit |
| NVLink errors and recoveries | GPUs with NVLink; not checked on real NVLink hardware | no series on PCIe GPUs |
| Fabric Manager | NVSwitch systems | "not supported" on PCIe GPUs |
| MIG or time-slicing | **special adjustment**: not tested; MIG is seen through the `GPU_I_ID` label only | a shared card is counted as one GPU |
| VRAM used on a vLLM card | read with "vLLM KV cache used": vLLM reserves `gpu_memory_utilization` of the card at start | VRAM used looks full when idle |
| vLLM KV cache used | vLLM pods named `<name>-predictor-...` or `<name>-kserve-...` | "-" |
| llm-d rows | **special adjustment** on OpenShift AI 3.6+: `examples/llm-d/networkpolicy.yaml` in each llm-d namespace | jobs `llm-d`, `llm-d-epp` down |
| Gateway (LiteLLM) row, budgets | LiteLLM with the prometheus callback and Secret `litellm-metrics-token` ([LiteLLM gateway](#litellm-gateway)) | "LiteLLM not detected" |
| Teams quota and pending | Kueue | "Kueue not installed" |
| Logs (operator, kernel, node errors) | LokiStack and the `loki-token` Secret ([install.md](install.md#loki-token)) | "No error lines" |
| Llama Stack and Guardrails | the CRDs and a CR; **not checked on live data** | "not detected" |
| MaaS | the optional `maas-*` jobs; per-user needs MaaS `captureUser` | empty MaaS row |
| GPU fleet links from Serving | **special adjustment** if the Kubernetes node name differs from the DCGM `hostname` | the link finds no node |

## Limitations: what is not verified

Tested only on a sandbox ([versions](#versions-and-panels)): OpenShift 4.20 on AWS, three mixed-model GPU nodes, four clients. The rest is covered by docs and `promtool` tests only.

- **Other GPU models and features**: checked against NVIDIA docs and synthetic series (`rules/tests/gpu-models.test.yaml`). Real cards confirm `modelName` strings, profiling fields, slowdown vs margin, Fabric Manager values, XID and MIG labels.
- **NVLink**: unknown which counters a generation reports or how many per-link copies ([day-one step 8](#day-one-checklist)). No link up/down alert (dcgm-exporter 4.9 has no per-link status).
- **Shared GPUs** (time-slicing, MIG): not tested.
- **Kubernetes other than OpenShift**: kind without GPUs only. **llm-d on OpenShift AI 3.4.2**: checked on 3.5.6 and 3.6.0-ea.2.
- **OpenShift AI 3.6+** adds a NetworkPolicy per LLMInferenceService: apply `examples/llm-d/networkpolicy.yaml` in each llm-d namespace, or the `llm-d` and `llm-d-epp` jobs time out (`up=0`).
- **Kueue**: one ClusterQueue per client tested; Cohort quota is not counted. **Usernames** such as emails: unit tests only.
- **Pod churn**: an hour is complete only if all of a client's GPUs were counted in 59 of 60 minutes; many short pods may mean more incomplete hours (unmeasured).
- **Alerts never seen firing live**: `GpuTemperature` margin fallback, `GpuFabricManagerDown`, MIG via `GPU_I_ID` (`GpuResourceNotCounted`), XIDs 137 and 144-150, `KueueReservedNotAllocated`, serving SLO burn, Kueue wait and evictions, lost GPU, ECC, row remap, PCIe, Prometheus meta alerts, `PrometheusAggBackupStale`, B reaching Alertmanager (`FinalizedHourMissingInAgg`); `ClientGpuIdle` only pending.
- **Not covered by design**: no owner label (alerts name the client; route by `client`); no host CPU, memory or disk panels (platform monitoring); Serving panels link to GPU fleet by Kubernetes node name, so a different DCGM host name finds no node.
- **Production LokiStack**: sandbox only (Logging and Loki Operator 6.6.4, `1x.demo`, `examples/loki/`); run `tools/loki-preflight.sh` first ([install.md](install.md#loki-token)). **Your Alertmanager**: tested with `examples/alertmanager/` and the OpenShift built-in.
- **Commands not run**: image mirroring, the B restore swap and tar copy, the re-sync from A.

## Architecture and status

One namespace, `ai-infra-monitoring`; cluster-wide monitoring is untouched. See also the [PromQL guide](promql-guide.md), [install.md](install.md).

### 1. Components and data flow

- **Prometheus A**: scrapes everything (dcgm-exporter 30s, vLLM, llm-d, Kueue, LiteLLM, own kube-state-metrics), evaluates every rule. Raw, 30 days.
- **Prometheus B**: gets only finalized hourly series (`client:*_v1:1h`, `client:*_v2:1h`) by remote write, 180 days. Evaluates only its watchdog and "finalized hour missing".
- **Grafana**: reads A, B, Loki. OpenShift: oauth-proxy (anyone who can `get` the `grafana` service; others 403). Kubernetes: `admin` login.
- **kube-state-metrics**: own instance (allowlist: `client` label, `openshift.io/requester`, GPU node labels, Kueue LocalQueues). **Alertmanager**: address is a parameter; A and B both send.

### 2. From a GPU to a client's GPU-hour

- **Every minute (A)**: DCGM per GPU UUID, GPU to pod, pod to namespace to client give `gpu:assignment_info`, `gpu:allocated:share`, `gpu:busy:ratio`, then `client:gpu_allocated:count`, `client:gpu_busy:sum`, heartbeat `gpu:collection:up`.
- **Minute 0 of each UTC hour**: `sum_over_time(...[1h] offset 1m) / 60`. `client:gpu_hour_complete_v1:1h` is 1 only if collected in 59 of 60 minutes and all the client's GPUs (of that model for `_v2`) were counted; otherwise 0: excluded from totals, shown as a gap, never as zero. Then remote write to B.
- `_v1`: per client and workload type, models summed (tokens and Kueue quota only exist here). `_v2`: plus `modelName`, so hours of different models are never summed. Definitions are frozen: a change creates a new `_v`.
- **Terms**: allocated = GPU requests of running pods, joined by GPU UUID (a shared GPU is split); busy = `DCGM_FI_PROF_GR_ENGINE_ACTIVE`, falling back to `GPU_UTIL` (`degraded="true"`); idle = allocated minus busy; efficiency = `DCGM_FI_PROF_SM_ACTIVE` weighted by allocation (depth only, never called waste).

#### Who is the client?

Namespace label `client` (`attribution_source=label`), else annotation `openshift.io/requester` (`requester`), else `unattributed` (`none`). See [Label namespaces](#label-namespaces-by-client).

### 3. Alerts: layers and correlation

74 alerts (72 on A, 2 on B) in 7 layers: hardware 15, workload 4, serving 19, scheduling 6, accounting 9, platform 6, monitoring 15. Each has `layer`, `severity`, `dashboard` and a `runbook_url` into [runbooks.md](runbooks.md) (`tools/check-alerts.py` fails on a missing section).

- **Correlation lives in Alertmanager**: [inhibit rules](promql-guide.md#alertmanager-inhibit-rules-recommended) match the same GPU, node or pod across layers. A suppressed alert stays in Prometheus and in the Start here table below its cause. Only maintenance windows (`unless on (node) node:gpu_maintenance:info`) and warning-`unless`-critical are in rules. Serving SLO alerts are never inhibited.
- **By-design states never alert** (vLLM and llm-d memory preallocation, remote-write relabel drops, using your own Kueue quota, XIDs 108 and 147). **Absence is not health**: missing data has its own alerts, and "no data" is not "zero".

### 4. Dashboards

Generated by `tools/gen-dashboards.py` (never edit by hand; `make check` fails on drift): Start here, GPU fleet, GPU clients, Serving and platform.

### 5. Repository layout

`manifests/` (`base/params.env`: retention, storage, Loki; overlays `openshift`, `kubernetes`, `dcgm-profiling`, `agg-backup`), `charts/` (generated by `tools/gen-chart.py`, `make chart`), `rules/` (`agg/` for B, `tests/` promtool), `dashboards/` (generated), `tools/`, `examples/`, `fixtures/` (live metric dumps tests check names against), `scripts/build-package.sh` (air-gapped tarball, `.sha256`, digest-pinned `images.txt`). After changing rules or dashboards run `make check`; `make package` then `make test-package` for the tarball and chart.

### 6. What was tested, and where

Sandbox as in [Limitations](#limitations-what-is-not-verified), plus the versions in [Versions and panels](#versions-and-panels). Passed: tarball install and re-apply, per-GPU attribution (four clients, three nodes), finalized hours in B (2 minutes of A down marks the hour incomplete), KServe vLLM and llm-d (2,400 requests, all 200), Alertmanager delivery and inhibit, Grafana sign-in (200 allowed, 403 denied), every Loki panel, 126 rules with 0 errors.

### 7. Open items

1. Confirm NVLink counters on real NVLink hardware ([day-one checklist](#day-one-checklist), step 8).
