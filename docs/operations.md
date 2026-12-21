# Operations

[Label namespaces](#label-namespaces-by-client) · [GPU models](#gpu-models) · [Day-one checklist](#day-one-checklist) ·
[Driver upgrades](#gpu-operator-driver-upgrades) · [Back up Prometheus B](#back-up-and-restore-prometheus-b) ·
[Thresholds](#thresholds-to-tune) · Alerts: [runbooks.md](runbooks.md)

## Label namespaces by client

Usage goes to the namespace label `client`, else the annotation `openshift.io/requester`, else `client="unattributed"`
(alert `NamespaceWithoutOwner`). Label every namespace that runs GPU workloads:

```bash
oc label namespace <name> client=<client-name>
tools/attribute-namespaces.sh            # dry run: lists namespaces by source, changes nothing
tools/attribute-namespaces.sh --apply    # labels namespaces that have only the requester annotation
```

Needs `oc`, `jq` and rights to read and label namespaces. `--apply` never overwrites a label and skips requester
values that are not valid labels (such as emails): label those by hand. `--include-system` adds `openshift-*` and `kube-*`.

## GPU models

Rules and dashboards hold no model names. Models, limits and profiling come from each GPU's own DCGM series, and
thresholds are shares of each GPU's own limits. Seen live: L4 and Tesla T4 (`modelName` "Tesla T4"), multi-GPU pods,
idle pods, free GPUs. A new GPU node's dcgm-exporter restarted 3 times until DCGM was up, then ran normally.

What NVIDIA documents for the target cards (checked 2026-12-14; the node label is `modelName` with dashes):

| `modelName` | Memory, power limit | Profiling (`DCGM_FI_PROF_*`) | Slowdown temperature | Other |
|---|---|---|---|---|
| `NVIDIA L40` | 48 GB, 300 W | Supported | Expected | PCIe, no NVLink, no MIG |
| `NVIDIA RTX 6000 Ada Generation` | 48 GB, 300 W | Some fields reported missing; busy falls back to `degraded="true"` | Expected | Workstation card, not in the GPU Operator list |
| `NVIDIA RTX PRO 6000 Blackwell Server Edition` | 96 GB, 400-600 W (cable can cap at 450 W) | Not stated | May be blank (margin instead) | GPU Operator supported; MIG up to 4 |
| `NVIDIA B300 SXM6 AC` (some boards `... SXM6 PC`) | 275040 MiB (288 GB), 1100 W | Not stated. Keep `DCGM_FI_PROF_NVLINK_TX/RX_BYTES` off: dcgm-exporter 4.9.0 crashloops on B200 with them | May be blank | 8 GPUs per HGX node, NVSwitch, Fabric Manager and nvlsm in the driver pod, MIG up to 7 |

"RTX 6000" is probably the RTX PRO 6000 Blackwell Server Edition. Both are handled the same way.

What the rules do:

- **Temperature**: without `DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS`, slowdown = current +
  `DCGM_FI_DEV_GPU_TEMP_MARGIN_CELSIUS`, so `GpuTemperature` keeps its 80/90% levels.
- **`GpuFabricManagerDown`**: status neither 0 (PCIe cards) nor 3 (success) for 15 minutes. Without the fabric,
  B300 GPUs lose peer-to-peer.
- **XIDs** follow NVIDIA's catalog. 13, 31, 43, 45, 94, 109 and 137 hit one application and only warn
  (`GpuXidApplication`). 108 and 147 are IGNORE and never alert. 144-150 (NVLink5), 154, 155 and unknown codes page as hardware.
- **Overlay fields**: `GpuEccDoubleBit`, `GpuPcieLinkDegraded` (width below the widest GPU of the same model),
  `GpuPcieReplays`, `GpuNvlinkErrors`, `GpuNvlinkRecoveryFailed` (critical). PCIe cards have no NVLink counters and
  stay quiet. `DCGM_FI_DEV_ROW_REMAP_PENDING` stays off (not in default counters).
- **Lost GPU**: `GpuMissingFromNode` (capacity above allocatable) and `GpuMissingFromMetrics` (fewer GPUs in DCGM
  than capacity). Both skip nodes in maintenance or younger than 30 minutes.
- **MIG** (single strategy keeps `nvidia.com/gpu`): `GpuResourceNotCounted` fires on series with `GPU_I_ID`.
- **8 GPUs per node, multi-GPU pods**: allocation joins on GPU UUID. A GPU missing from DCGM shows in
  `pod:gpu_uncounted:count` and `GpuNodeWithoutMetrics`.

Only the hardware can confirm: exact `modelName` strings; profiling fields per card (and whether B300 GR_ENGINE counts
both dies); slowdown vs margin; Fabric Manager values on B300; XID series labels in dcgm-exporter 4.9; MIG labels.

Sources: DCGM field list and `dcgm_structs.h` (github.com/NVIDIA/DCGM), NVIDIA XID catalog, GPU Operator 26.7 notes,
Fabric Manager guide, NVIDIA product pages, Oracle OCI B300 quick start.

### Day-one checklist

About 10 minutes, read-only, after installing with the profiling overlay. Queries go to Prometheus A:

```bash
q() { oc -n ai-infra-monitoring exec prometheus-raw-0 -- promtool query instant http://localhost:9090 "$1"; }
```

1. Exporter runs with the overlay: `oc -n nvidia-gpu-operator get pods -l app=nvidia-dcgm-exporter` (Running, no
   restarts), then `oc -n nvidia-gpu-operator logs -l app=nvidia-dcgm-exporter --tail=300 | grep -i -E "profil|dcp|not supported|error"`.
2. Models and counts: `q 'count by (modelName) (DCGM_FI_DEV_GPU_UTIL_RATIO{job="dcgm-exporter"})'` totals
   `q 'sum(kube_node_status_capacity{resource="nvidia_com_gpu"})'`. Write the real `modelName` strings into the table above.
3. Every field per model. Each count equals that model's GPU count from step 2:
   ```bash
   q 'count by (modelName, __name__) ({job="dcgm-exporter", __name__=~"DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO|DCGM_FI_PROF_SM_UTIL_RATIO|DCGM_FI_DEV_FB_USED_BYTES|DCGM_FI_DEV_FB_CAPACITY_BYTES|DCGM_FI_DEV_BOARD_POWER_WATTS|DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS|DCGM_FI_DEV_GPU_TEMP_CELSIUS|DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS|DCGM_FI_DEV_GPU_TEMP_MARGIN_CELSIUS|DCGM_FI_DEV_CLOCKS_EVENT_REASONS|DCGM_FI_DEV_FABRIC_MANAGER_STATUS"})'
   ```
   GR_ENGINE missing: busy is `degraded="true"` for that model. Slowdown or margin: at least one per GPU. Fabric
   Manager: B300 only. `DCGM_FI_DEV_XID_ERROR` has no series until a first XID.
4. Derived series cover every GPU: `q 'count by (modelName, degraded) (gpu:busy:ratio)'` and
   `q 'count by (modelName) (gpu:temperature_to_slowdown:ratio)'`. A model missing from the second has neither
   slowdown nor margin: `GpuTemperature` is blind for it.
5. Limits: `q 'max by (modelName) (DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS)'` (B300 about 1100, RTX PRO 450 or
   600, L40 and RTX 6000 Ada 300) and `q 'max by (modelName) (DCGM_FI_DEV_FB_CAPACITY_BYTES)'`.
6. Profiling is real: while a GPU job runs, `q 'max by (modelName) (DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO)'` is above 0
   and below `q 'max by (modelName) (DCGM_FI_DEV_GPU_UTIL_RATIO)'`.
7. B300 joins: `q 'count by (hostname, modelName) (DCGM_FI_DEV_GPU_UTIL_RATIO)'` is 8 per B300 node. With a multi-GPU
   pod running, `q 'pod:gpu_uncounted:count > 0'` and `q 'gpu:allocated:share < 1'` are empty, and
   `q 'count by (namespace, pod) (gpu:allocated:share)'` equals its GPU request.
8. Fabric: `q 'DCGM_FI_DEV_FABRIC_MANAGER_STATUS != 0'` is 3 on every B300 GPU;
   `oc -n nvidia-gpu-operator logs <driver pod> | grep -i -E "fabric|nvlsm"` on a B300 node shows both started.
9. MIG is off: `q 'count by (node) ({job="dcgm-exporter", GPU_I_ID!=""})'` is empty.
10. Pods are attached: `q 'count(DCGM_FI_DEV_GPU_UTIL_RATIO{pod!=""})'` equals `q 'sum(pod:gpu_requested:count)'`.
11. NVLink (B300): `q 'count by (modelName, __name__) ({job="dcgm-exporter", UUID!="", __name__=~"DCGM_FI_DEV_NVLINK_.*_TOTAL"})'`
    is 8 per B300 node for each field the card reports, and empty for L40 and RTX. Note which of `_CRC_ERROR`,
    `_REPLAY`, `_RECOVERY` appear. During a multi-GPU job,
    `q 'max by (modelName) (rate(DCGM_FI_DEV_NVLINK_TX_BYTES_TOTAL{UUID!=""}[5m]))'` is above 0 and the GPU fleet
    "GPU-to-GPU links (NVLink)" row shows lines. `q 'count by (__name__) ({job="dcgm-exporter", nvlink!=""})'` shows the
    per-link copies (up to 18 per GPU); drop them in the scrape config if the series count hurts. On the node,
    `nvidia-smi nvlink -s` lists every link Active and `nvidia-smi nvlink -e` agrees with the counters.

## GPU Operator driver upgrades

Set `spec.driver.upgradePolicy.podDeletion.deleteEmptyDir: true` in the GPU Operator ClusterPolicy. KServe pods use
`emptyDir`; without it the upgrade cannot evict them and gets stuck. This package does not apply it.

Known issue: RHAIIS vLLM 3.2.4 images crash with CUDA error 803 on driver 595.x. If model pods crash after a driver
upgrade, check the driver version first.

## Back up and restore Prometheus B

B (`prometheus-agg-0`, volume `data-prometheus-agg-0`) holds the only copy of up to six months of billing numbers. A
cannot rebuild it after 30 days. Install the [backup overlay](install.md#back-up-prometheus-b) if storage has CSI
snapshots. `PrometheusAggBackupStale` (warning) fires after 26 hours without a successful run.

- **Restore**: scale `prometheus-agg` to 0, create PVC `data-prometheus-agg-0` (same size and class) with
  `dataSource: {apiGroup: snapshot.storage.k8s.io, kind: VolumeSnapshot, name: <snapshot>}`, scale back to 1. A PVC
  from a snapshot was tested; the full swap was not.
- **No snapshots**: use your storage tools, or
  `oc -n ai-infra-monitoring exec prometheus-agg-0 -- tar cf - -C /prometheus . > prometheus-agg-backup.tar`.
- Keep copies outside the cluster and practise a restore.
- A keeps every finalized hour for `RETENTION_RAW` (30 days). Do not delete A's volume while B is missing hours.

### Re-sync Prometheus B from A

Not run yet (follows the `promtool` docs). Use it when `FinalizedHourMissingInAgg` fires on B but
`FinalizedHourMissing` does not fire on A: A has the hour, B never got it. Times are Unix milliseconds, a little wider than the gap:

```bash
NS=ai-infra-monitoring; FROM=<start-ms>; TO=<end-ms>
oc -n $NS exec prometheus-raw-0 -- promtool tsdb dump-openmetrics \
  --match='{__name__=~"client:.*_v[12]:1h"}' --min-time=$FROM --max-time=$TO /prometheus > finalized.om
oc -n $NS cp finalized.om prometheus-agg-0:/prometheus/finalized.om
oc -n $NS exec prometheus-agg-0 -- promtool tsdb create-blocks-from openmetrics /prometheus/finalized.om /prometheus
oc -n $NS exec prometheus-agg-0 -- rm /prometheus/finalized.om
```

B loads the blocks itself and merges overlaps at the next compaction. Check the hour on the GPU clients dashboard.

## LiteLLM gateway

Optional. vLLM does not know who sends a request; LiteLLM in front of it does. When it runs, A scrapes job
`litellm` and the "Gateway (LiteLLM)" row of Serving and platform fills (per key requests, tokens, errors, 429s,
spend, backend failures). Alerts: LlmUserSpamming, LlmUserRateLimited, LlmBudgetNearlyExhausted,
LiteLLMDeploymentFailing, LiteLLMDown ([runbooks](runbooks.md#llmuserspamming)). Without LiteLLM nothing fires.

1. Enable metrics in LiteLLM's `config.yaml`. `prometheus_exclude_labels` is optional: it drops caller-set or personal
   labels. Do not use `prometheus_metrics_config`: it emits only the metrics it lists.

   ```yaml
   litellm_settings:
     callbacks: ["prometheus"]
     prometheus_initialize_budget_metrics: true   # budget gauges for every key and team, not only active ones
     prometheus_exclude_labels: [end_user, user_agent, client_ip, user_email]
   ```

2. From LiteLLM v1.85.0, `/metrics` needs an API key, and in v1.114 only an admin role passes (a plain key gets 401).
   Use a read-only admin: create user `metrics-reader` with role `proxy_admin_viewer`, then a key for it, with the
   master key (UI: Internal Users, or the API below), and store the key. The Secret is needed even with
   `require_auth_for_metrics_endpoint: false`; then any value works.

   ```bash
   curl -s $LITELLM/user/new -H "Authorization: Bearer $MASTER_KEY" -H 'Content-Type: application/json' \
     -d '{"user_id": "metrics-reader", "user_role": "proxy_admin_viewer", "auto_create_key": false}'
   curl -s $LITELLM/key/generate -H "Authorization: Bearer $MASTER_KEY" -H 'Content-Type: application/json' \
     -d '{"user_id": "metrics-reader", "key_alias": "metrics-reader"}' | jq -r .key > litellm-key.txt
   oc -n ai-infra-monitoring create secret generic litellm-metrics-token --from-file=token=./litellm-key.txt
   ```

   The key goes only to pods in the LiteLLM namespace. If the target stays down, restart `prometheus-raw-0`.
3. `install.sh` finds the namespace from a Deployment labelled `app.kubernetes.io/name=litellm`, else the job uses
   `litellm`. It scrapes container port 4000.

- Licence: some LiteLLM pages mark the `prometheus` callback "Enterprise only". Check yours.
- The budget alert needs keys or teams with a `max_budget`.
- Alerts and panels are per LiteLLM key. A LiteLLM team is not the `client` label and nothing joins them. Name teams after clients.
- Request path (row "Request path: who, model, GPU"): LiteLLM's `api_base` names the KServe service
  (`http://<isvc>[-predictor].<namespace>.svc...`) or the llm-d inference gateway path (`https://<gateway>/<namespace>/<isvc>/v1`),
  and the pods are named `<isvc>-predictor-...` (KServe) or `<isvc>-kserve-<hash>-<hash>` (llm-d). That joins each key
  to a model server, its GPUs and the namespace's `client`. A backend on another URL (a Route, MaaS) is not joined.
  GPUs held per key = its share of the server's answered requests times the server's GPUs (requests, not tokens).

## Sandbox playground

A full demo environment for a sandbox, not for production. Each file's header has its commands.

| Example | What it adds |
| --- | --- |
| [litellm](../examples/litellm/litellm.yaml) | LiteLLM gateway in front of the KServe and llm-d models. |
| [mattermost](../examples/mattermost/mattermost.yaml) | Chat. `/llm` ([bot](../examples/mattermost/llm-budget-bot.yaml)) answers a user's tokens, spend and budget left; a question in free text is answered by a model on OpenShift AI. The Mattermost username is the LiteLLM user ID. |
| [llm-sim](../examples/llm-sim/llm-sim.yaml) | People with LiteLLM keys: steady, bursty, a tool-calling agent, a spammer with a small budget, a nightly batch, plus chat and `/llm` in Mattermost. |
| [lifecycle](../examples/lifecycle/lifecycle.yaml) | Team namespaces and Kueue queues ([teams](../examples/lifecycle/teams.yaml)); batch jobs and notebooks that come and go. |
| [alertmanager](../examples/alertmanager/alertmanager.yaml) | Alerts into the Mattermost `alerts` channel (Slack format to an incoming webhook). Run `install.sh` with `--alertmanager openshift,alertmanager` (port 9093 by default). |

## Thresholds to tune

Placeholders for the team to decide. After a rule change run `make check` and apply ([restart timing](install.md#upgrade-and-re-apply)).

| What | Where | Default |
| --- | --- | --- |
| `ClientGpuIdle` | `rules/alerts.rules.yaml` (and `rules/tests/alerts.test.yaml`) | `idle_threshold` 0.05, `idle_for` 2h |
| `WorkbenchGpuIdle` | `rules/rhoai.rules.yaml` (and `rules/tests/rhoai.test.yaml`) | busy below 0.05 for 2h; keep at or below your workbench idle-culling timeout |
| `MaasRateLimited` | `rules/rhoai.rules.yaml` | over 0.2 of checked requests refused for 15m |
| `MaasGatewayErrors` | `rules/rhoai.rules.yaml` | over 5% 5xx with over 0.1 requests per second, 10m |
| `RhoaiComponentNotReady`, `InferenceServiceNotReady` | `rules/rhoai.rules.yaml` | 15m; raise it if large models load slowly |
| Serving success SLO | `serving:slo:ratio`, top of `rules/serving.rules.yaml` | 99% |
| Serving latency SLO | `serving:latency_slo:ratio`; limits are `le` literals in the two `*_good` records | 95%; 2.5 s time to first token, 0.1 s inter-token. Set per workload |
| `GpuNvlinkErrors` | `rules/alerts.rules.yaml` | 0.05 errors per second on one counter for 30 minutes |
| `GpuPcieReplays` | `rules/alerts.rules.yaml` | 0.05 replays per second |
| Capacity levels | `capacity:warning:ratio`, `capacity:critical:ratio` in `rules/capacity.rules.yaml` | 80%, 90% |
| `VllmMetricsMissing` image match | `vllm\|llm-d` regex in `rules/health.rules.yaml` | change if your image has another name |
| "Reserved but doing nothing" colour | GPU fleet dashboard (`tools/gen-dashboards.py`) | orange at 0.5 GPUs fleet-wide |
| `LlmUserSpamming` | `rules/gateway.rules.yaml` (and `rules/tests/gateway.test.yaml`) | 10x the key's daily average and above 1 request per second, 10 minutes |
| `LlmUserRateLimited` | `rules/gateway.rules.yaml` | over 20% of a key's requests refused (429), above 0.05 requests per second, 15 minutes |
| `LlmBudgetNearlyExhausted` | `rules/gateway.rules.yaml` | under 10% of budget left |
| `LiteLLMDeploymentFailing` | `rules/gateway.rules.yaml` | 0.05 failures per second from one deployment, 10 minutes |
| Price per GPU-hour (Cost row) | `gpu_hour_price` variable on the GPU clients dashboard; to keep it, change the default in `tools/gen-dashboards.py` or save a copy | 0 (costs hidden) |
| `LlamaStackNotReady`, `GuardrailsOrchestratorNotReady` | `rules/llamastack.rules.yaml` | 15 minutes not Ready |

- Llama Stack and the Guardrails Orchestrator publish no Prometheus metrics in 3.4 (OTLP push), so only the custom
  resource phase is watched (`config/ksm-crs.yaml`; table in the Serving row "Llama Stack and Guardrails"). For
  request metrics, push OTLP to a collector and add a scrape job. Detector models are attributed by namespace.
- The `llm-d-epp` job drops the `model_name` label and fails the scrape above 5000 series. The `litellm` job fails
  above 20000 series (LiteLLMDown fires); `prometheus_exclude_labels` keeps it far below.

## OpenShift AI and Models-as-a-Service

OpenShift AI's own monitoring (DSCInitialization `monitoring`, the MaaS usage dashboard) is neither needed nor
duplicated. Per-user usage history and chargeback CSV stay there. This stack correlates the same counters with GPUs and clients.

- **Suite state** (`manifests/base/config/ksm-crs.yaml`): DataScienceCluster `<Component>Ready` conditions,
  InferenceService and LLMInferenceService `Ready`, RayCluster state. `rhoai_object:ready:bool` joins them with the
  client; the row "OpenShift AI and MaaS" lists what is not ready. A missing CRD is skipped until it appears.
- **What holds a GPU**: the Workload column of "Which GPUs each team holds" tells `workbench`, `inference`, `ray`,
  `training`, `other` apart from pod labels (`notebook-name`, `ray.io/cluster`, `training.kubeflow.org/job-name`,
  `jobset.sigs.k8s.io/jobset-name`). `WorkbenchGpuIdle` names the idle workbench.
- **MaaS** (optional jobs `maas-limitador`, `maas-authorino`, `maas-gateway`): tokens and requests per subscription
  (`authorized_hits`, `authorized_calls`), refusals (`limited_calls`), requests and 5xx at the `maas-default-gateway`
  Envoy. A user label needs MaaS `captureUser` (off by default, GDPR). Subscriptions are not mapped to clients.
- Not covered: Data Science Pipelines, Model Registry, TrustyAI/Guardrails and Llama Stack objects beyond their
  DataScienceCluster condition; Training jobs and RayJobs beyond the GPUs their pods hold; Authorino latency (`up` only).

With NetworkPolicies on Limitador and Authorino, allow ingress from `ai-infra-monitoring` to port 8080. Gateway pods need port 15090.

## Alert routing

Every alert has `severity` and `layer`. Suggested routes (as in `examples/alertmanager/alertmanager.yaml`):

| Match | Send to | Repeat |
| --- | --- | --- |
| `alertname=~"AiInfraWatchdog\|AiInfraWatchdogAgg"` | dead man's switch (alert when it stops) | 1m |
| `severity="critical"` | on-call pager | 1h |
| `severity="warning"` | team channel | 12h |

Split by `layer` if teams split that way (for example `layer="hardware"`). Keep the
[inhibit rules](promql-guide.md#alertmanager-inhibit-rules-recommended).
