# Alert runbooks

One section per alert, linked from `runbook_url` (`make check` fails on a missing one). Suppression: [inhibit rules](promql-guide.md#alertmanager-inhibit-rules-recommended).

```bash
q()  { oc -n ai-infra-monitoring exec prometheus-raw-0 -- promtool query instant http://localhost:9090 "$1"; }   # Prometheus A
qb() { oc -n ai-infra-monitoring exec prometheus-agg-0 -- promtool query instant http://localhost:9090 "$1"; }  # Prometheus B
```

`<driver pod>`: `oc -n nvidia-gpu-operator get pods -o wide --field-selector spec.nodeName=<node>`. "Overlay" = [dcgm-profiling](operations.md#day-one-checklist). `nvidia-smi` commands run in the driver pod.

Air-gapped (`install.sh` path): point the links at a mirror (GNU sed; macOS `sed -i ''`), then [apply again](install.md#upgrade-and-re-apply):

```bash
sed -i 's|https://github.com/liranmoyal/ai-infra-dashboard/blob/main/docs/runbooks.md|https://git.example.internal/ai-infra-dashboard/docs/runbooks.md|' rules/*.rules.yaml rules/agg/*.rules.yaml rules/tests/*.test.yaml tools/check-alerts.py
```

## Contents

[Hardware](#hardware) · [Workload](#workload) · [Serving](#serving) · [Scheduling](#scheduling) · [Accounting](#accounting) · [Platform](#platform) · [Monitoring](#monitoring)

## Hardware

### GpuXidHardware

- **Symptom:** new hardware or driver XID (not 13, 31, 43, 45, 94, 109, 137; 108, 147 ignored).
- **Check:** `q 'gpu:xid_new:code'`; `oc debug node/<node> -- chroot /host journalctl -k -b | grep -E 'NVRM|Xid'`.
- **Fix:** look up the code in the NVIDIA XID catalog. Drain before reset or reboot (`oc adm drain <node> --ignore-daemonsets --delete-emptydir-data`). Hardware case for 79 or a code that returns; 64 with GpuRowRemapFailed: RMA.

### GpuFabricManagerDown

- **Symptom:** NVSwitch systems: Fabric Manager status not 3 for 15m (1 not started, 2 starting, 4 failed, 5 unrecognized, 6 NVML too old); no peer-to-peer.
- **Check:** `q 'DCGM_FI_DEV_FABRIC_MANAGER_STATUS{job="dcgm-exporter"} != 3'`; `oc -n nvidia-gpu-operator logs <driver pod> | grep -i -E "fabric|nvlsm"`.
- **Fix:** fix the driver pod error (often driver upgrade or version mismatch); drain, restart the pod. Status 4 persists: hardware case.

### GpuMissingFromNode

- **Symptom:** capacity above allocatable `nvidia.com/gpu` for 10m: GPU off the bus or unhealthy.
- **Check:** `oc describe node <node> | grep nvidia.com/gpu`; kernel log for XID 79.
- **Fix:** drain, reboot; still missing: hardware case.

### GpuMissingFromMetrics

- **Symptom:** DCGM reports fewer GPUs than capacity for 15m (not in maintenance or on new nodes; wrong with MIG).
- **Check:** `q 'count by (node) (gpu:busy:ratio)'`; `nvidia-smi -L`.
- **Fix:** all listed: restart the node's dcgm-exporter pod. Else as GpuMissingFromNode.

### GpuRowRemapFailed

- **Symptom:** no spare memory rows (`DCGM_FI_DEV_ROW_REMAP_FAILED`=1, XID 64).
- **Check:** `nvidia-smi -q -d ROW_REMAPPER -i <gpu>` ("Remapping Failure Occurred: Yes").
- **Fix:** tell the owner (`client` label), drain, cordon, RMA.

### GpuRowRemapUncorrectable

- **Symptom:** rows remapped after an uncorrectable error in the last hour.
- **Check:** same command ("Pending: Yes" = waits for reset).
- **Fix:** reset when convenient (drain, `nvidia-smi --gpu-reset -i <gpu>`, or reboot).

### GpuPcieReplays

- **Symptom:** over 0.05 PCIe replays per second for 30m.
- **Check:** `q 'rate(DCGM_FI_DEV_PCIE_REPLAY_TOTAL{job="dcgm-exporter"}[15m]) > 0'` (one GPU or whole node?).
- **Fix:** next window: drain, reseat card or riser, check slot and cable.

### GpuEccDoubleBit

- **Symptom:** double-bit ECC errors in the last hour; results may be wrong. Needs overlay.
- **Check:** `nvidia-smi -q -d ECC -i <gpu>`; kernel log XID 48, 94, 95.
- **Fix:** warn the owner, drain, reset. Repeats: hardware case.

### GpuPcieLinkDegraded

- **Symptom:** fewer PCIe lanes than the widest link of the same `modelName` for 30m. Needs overlay.
- **Check:** `nvidia-smi --query-gpu=index,pcie.link.width.current,pcie.link.width.max --format=csv`.
- **Fix:** reseat card or riser. Blind if every GPU of a model is degraded.

### GpuNvlinkErrors

- **Symptom:** GPUs with NVLink: a link counter (CRC, replay, recovery) over 0.05 per second for 30m. Needs overlay.
- **Check:** `nvidia-smi nvlink -s -i <gpu>` and `nvlink -e -i <gpu>`; kernel log XID 144-150.
- **Fix:** persists: drain, hardware case.

### GpuNvlinkRecoveryFailed

- **Symptom:** failed NVLink recoveries in the last hour: link probably down. Needs overlay.
- **Check:** `nvidia-smi nvlink -s -i <gpu>` (links not Active); kernel log XID 144-150.
- **Fix:** drain, reset; link stays down: hardware case.

### GpuClockThrottle

- **Symptom:** reduced clocks for a fault `reason`. Critical: `hw_slowdown`, `hw_power_brake`. Warning: `sw_thermal_slowdown`, `hw_thermal_slowdown`. Needs overlay.
- **Check:** `q 'gpu:clocks_event_fault:info'`; `nvidia-smi -q -d PERFORMANCE -i <gpu>`.
- **Fix:** critical: drain, hardware case. Warning: check cooling.

### GpuTemperature

- **Symptom:** at or above 90% (critical, 5m) or 80% (warning, 10m) of the slowdown temperature.
- **Check:** `q 'gpu:temperature_to_slowdown:ratio'` (one GPU or whole node?).
- **Fix:** whole node: room or rack airflow. One GPU: fan, heatsink, blocked slot.

## Workload

### GpuXidApplication

- **Symptom:** XID that hits only the application (13, 31, 43, 45, 94, 109, 137).
- **Check:** `q 'gpu:xid_new:code'`; `oc -n <namespace> logs <pod> | grep -i -E "cuda|xid"`.
- **Fix:** tell the owner (13, 31, 43 are usually the application). 94 or 109: reset when convenient (drain first); for 109 see if 154 follows.

### GpuMemoryUsage

- **Symptom:** GPU memory at or above 90% (critical) or 80% (warning) for 15m. vLLM and llm-d pods skipped (they preallocate); critical skips workbenches too.
- **Check:** `q 'gpu:fb_used:ratio'`; `oc -n <namespace> exec <pod> -- nvidia-smi`.
- **Fix:** smaller batch or bigger GPU; look for leaks.

### GpuPodRestarting

- **Symptom:** container restarted 3+ times in 30m, or once with OOMKilled.
- **Check:** `oc -n <namespace> describe pod <pod>`; `oc -n <namespace> logs <pod> -c <container> --previous`.
- **Fix:** OOMKilled: raise the memory limit. vLLM: lower `max_model_len` or `max_num_seqs`. Else an application or GPU error.

## Serving

### VllmMetricsMissing

- **Symptom:** a Ready serving pod sends no metrics for 10m; its serving alerts cannot fire.
- **Check:** `q 'up{job=~"vllm|llm-d|llm-d-epp"} == 0'`; the pod's `prometheus.io/*` annotations.
- **Fix:** fix annotations or metrics port. llm-d: engine HTTPS port 8000, or the scheduler's metrics-reader token.

### VllmSaturated

- **Symptom:** requests queue in a vLLM pod for 10m.
- **Check:** `q 'pod:vllm_queued:count > 0'`.
- **Fix:** add replicas. Raise `max_num_seqs` only if KV cache use is low and preemptions are 0 ("Model memory per pod" panel).

### VllmPreempting

- **Symptom:** preemptions in every 5m window for 15m: KV cache too small.
- **Check:** `q 'sum by (namespace, pod, model_name) (rate(vllm:num_preemptions_total[5m]))'`.
- **Fix:** add replicas, lower `max_model_len` or `max_num_seqs`, or more GPU memory.

### ServingErrorBudgetBurn

- **Symptom:** engine errors (`finished_reason="error"`). Critical (2m): 6x what the 99% target (`serving:slo:ratio`) allows. Warning (15m): 3x over 1d and 2h with 20+ requests per hour; skipped while critical fires.
- **Check:** `q 'serving:request_errors:ratio_rate1d'`; `oc -n <namespace> logs <pod> | grep -i -E "cuda|out of memory|error"`.
- **Fix:** fix the logged cause ([CUDA error 803](operations.md#gpu-operator-driver-upgrades)). Restart a pod stuck in CUDA error; roll back recent changes.

### VllmTtftSlo

- **Symptom:** under 95% of requests got a first token within 2.5s (30m).
- **Check:** `q 'serving:ttft_good:ratio_rate30m'`; `q 'pod:vllm_queued:count > 0'`.
- **Fix:** add replicas; long prompts: agree new limits.

### VllmInterTokenLatencySlo

- **Symptom:** under 95% of tokens came within 0.1s of the previous (30m).
- **Check:** `q 'serving:itl_good:ratio_rate30m'`.
- **Fix:** add replicas or lower `max_num_seqs`.

### LlmdEppNoReadyEndpoints

- **Symptom:** the llm-d router sees no ready server in an InferencePool; all requests fail.
- **Check:** `oc -n <namespace> get inferencepool <name> -o yaml` (selector); `oc -n <namespace> get pods -l <selector>`.
- **Fix:** get engine pods Ready or fix the selector.

### LlmdEppErrors

- **Symptom:** over 5% of router requests failed server-side in 10m (over 0.1 req/s).
- **Check:** `q 'llmd:epp_errors:ratio_rate10m'`; router and engine logs.
- **Fix:** fix failing engines or add replicas. All failing: LlmdEppNoReadyEndpoints.

### LlmUserSpamming

- **Symptom:** a LiteLLM key over 10x its daily average and 1 req/s for 10m ([thresholds](operations.md#thresholds-to-tune)).
- **Check:** `q 'topk(5, gateway_key:requests:rate5m)'`; ask the owner.
- **Fix:** unplanned (retry loop, leaked key): block or rotate the key, add an rpm/tpm limit. Planned: ask to spread the load.

### LlmUserRateLimited

- **Symptom:** LiteLLM refused (429) over 20% of a key's requests for 15m.
- **Check:** `q 'gateway_key:rate_limited:ratio_rate5m > 0.2'`; the key's limits in LiteLLM.
- **Fix:** spam: tell the owner. Real work: raise the limit.

### LlmBudgetNearlyExhausted

- **Symptom:** a LiteLLM team or key under 10% of `max_budget`; at 0 requests are refused.
- **Check:** `q 'litellm_remaining_team_budget_metric'`, `q 'litellm_remaining_api_key_budget_metric'`.
- **Fix:** tell the owner; raise the budget if planned, else stop the key.

### LiteLLMDeploymentFailing

- **Symptom:** over 0.05 failures per second from one backend deployment for 10m.
- **Check:** `q 'sum by (api_base, exception_status) (rate(litellm_deployment_failure_responses_total[10m]))'`.
- **Fix:** fix the model pods or the `api_base`.

### LlamaStackNotReady

- **Symptom:** a LlamaStackDistribution not Ready for 15m.
- **Check:** `oc -n <namespace> get llamastackdistribution <name> -o yaml` (status.conditions); server logs.
- **Fix:** what the condition names: backing model down, missing Secret or ConfigMap, image pull, config.

### GuardrailsOrchestratorNotReady

- **Symptom:** a GuardrailsOrchestrator not Ready for 15m.
- **Check:** `oc -n <namespace> get guardrailsorchestrator <name> -o yaml`; orchestrator and detector logs.
- **Fix:** what the condition names: a generator or detector model not running, missing TLS secret, image pull.

### InferenceServiceNotReady

- **Symptom:** an InferenceService or LLMInferenceService `Ready=False` for 15m.
- **Check:** `oc -n <namespace> get inferenceservice <name> -o yaml` (or `llminferenceservice`); table "OpenShift AI parts not ready".
- **Fix:** what the message names: no free GPU (GpuPodUnschedulable), image pull, storage initializer, crash on load, route. To park a model: annotation `serving.kserve.io/stop=true` (no alert).

### MaasRateLimited

- **Symptom:** Limitador refused (429) over 20% of checked MaaS requests in a namespace for 15m.
- **Check:** `q 'maas_limit:limited:ratio_rate5m'`; `oc get tokenratelimitpolicy,ratelimitpolicy -A`.
- **Fix:** raise the subscription limit, move users to a larger one, or stop the looping client.

### MaasGatewayErrors

- **Symptom:** over 5% 5xx from the MaaS gateway for one backend over 10m (over 0.1 req/s).
- **Check:** `q 'maas_gateway:errors:ratio_rate5m'`; `oc -n openshift-ingress logs -l gateway.networking.k8s.io/gateway-name=maas-default-gateway`.
- **Fix:** model not ready: InferenceServiceNotReady; vLLM errors: ServingErrorBudgetBurn; Limitador or Authorino down: MaasPolicyEnforcerDown.

### MaasPolicyEnforcerDown

- **Symptom:** Limitador or Authorino has no healthy target for 5m while MaaS is configured: requests fail or go unlimited, tokens uncounted.
- **Check:** `q 'up{job=~"maas-limitador|maas-authorino"}'`; `oc -n kuadrant-system get pods,svc` (or `rh-connectivity-link`).
- **Fix:** get the pods running (Limitador may have lost Redis). Pods fine: fix the Kuadrant namespace PARAM in `manifests/base/config/prometheus-raw.yml`, or allow ingress from `ai-infra-monitoring` to port 8080; apply again.

## Scheduling

### KueueClientBlocked

- **Symptom:** a ClusterQueue reserved 90%+ of its GPU ceiling (quota plus borrowing) and workloads waited over 2h. Replaces KueueQuotaUsage.
- **Check:** `oc get clusterqueue <cluster_queue> -o yaml` (`status.pendingWorkloads`); `q 'cluster_queue:kueue_gpu_ceiling_reserved:ratio'`.
- **Fix:** raise quota or borrowing, lend through a cohort, or ask the team to finish idle jobs.

### KueueAdmissionWaitHigh

- **Symptom:** the slowest tenth of admitted workloads waited 30m+ in the last 2h.
- **Check:** `q 'cluster_queue:kueue_admission_wait_seconds:p90'`.
- **Fix:** raise quota or borrowing, or reclaim idle GPUs.

### KueueWorkloadsEvicted

- **Symptom:** over 2 workloads of a ClusterQueue evicted in 1h for one `reason` (Deactivated excluded).
- **Check:** `oc -n <namespace> describe workload <workload>` (eviction events).
- **Fix:** check priorities and cohort lending; ask the team to checkpoint.

### KueueQuotaUsage

- **Symptom:** a ClusterQueue reserved 80%+ of its GPU ceiling; nothing waits yet.
- **Check:** `q 'cluster_queue:kueue_gpu_ceiling_reserved:ratio'`.
- **Fix:** talk to the team about the quota.

### KueueReservedNotAllocated

- **Symptom:** an admitted pod unschedulable for 15m while pods Kueue does not manage hold GPUs.
- **Check:** `oc -n <namespace> describe pod <pod>`; table "Who is using which GPU" (pods without the `kueue.x-k8s.io/cluster-queue-name` label).
- **Fix:** move those pods under Kueue, or lower the quota to what Kueue controls.

### GpuPodUnschedulable

- **Symptom:** a GPU pod Unschedulable for 15m (Kueue-managed: KueueReservedNotAllocated; SchedulingGated: no alert).
- **Check:** `oc -n <namespace> describe pod <pod>`.
- **Fix:** free a GPU, lower the request, fix selector, toleration or taint; check fragmentation across nodes.

## Accounting

### ClientGpuIdle

- **Symptom:** a client's GPUs under 5% busy for 2h (overstated with `degraded="true"`).
- **Check:** `q 'gpu:owner:info{client="<client>"}'`.
- **Fix:** ask to stop idle workbenches and finished jobs, or scale idle models down.

### GpuSharedByMultiplePods

- **Symptom:** several pods on one GPU; usage split evenly, attribution invalid.
- **Check:** `q 'gpu:allocated:share < 1'`.
- **Fix:** turn off GPU sharing (time-slicing) on the node, or accept the split.

### GpuResourceNotCounted

- **Symptom:** MIG slices or renamed shared GPUs on a node, or DCGM reports MIG instances; only whole `nvidia.com/gpu` are counted.
- **Check:** `oc describe node <node> | grep nvidia.com/`.
- **Fix:** give the node whole GPUs, or extend the rules first.

### NamespaceWithoutOwner

- **Symptom:** GPU use in a namespace with no `client` label and no requester annotation.
- **Check:** `tools/attribute-namespaces.sh` (dry run).
- **Fix:** `oc label namespace <namespace> client=<client-name>`, or `tools/attribute-namespaces.sh --apply`.

### FinalizedHourMissing

- **Symptom:** A wrote no `client:gpu_hour_heartbeat_v1:1h` sample in 65m; the last hour has no finalized numbers.
- **Check:** `q 'count_over_time(client:gpu_hour_heartbeat_v1:1h[3h])'`; PrometheusRuleFailures for group `gpu-hourly-v1`.
- **Fix:** treat the hour as incomplete; fix rule evaluation. A restart of A at minute 0 also causes it.

### GpuFleetFullButIdle

- **Symptom:** a GPU model 90%+ allocated but busy below `capacity:busy_low:ratio` for 2h.
- **Check:** `q 'model:gpu_allocated_busy:ratio'`; idle clients on GPU clients.
- **Fix:** reclaim idle GPUs before buying more.

### KueueQuotaIdle

- **Symptom:** a client reserved 90%+ of its Kueue quota but most reserved GPUs are not busy for 2h.
- **Check:** `q 'client:kueue_gpu_reserved_not_busy:sum'`; `oc get workloads -n <namespace>`.
- **Fix:** ask to finish idle jobs before raising the quota.

### FinalizedHourMissingInAgg

- **Symptom:** B has no `client:gpu_hour_heartbeat_v1:1h` (or `_v2`) sample in 65m: the hour missed the long-term store.
- **Check:** `qb 'count_over_time(client:gpu_hour_heartbeat_v1:1h[3h])'` and the same with `q`.
- **Fix:** remote write failed, or A lacks the hour (FinalizedHourMissing). If that is quiet, [re-sync to B](operations.md#re-sync-prometheus-b-from-a) before A's retention drops it.

### WorkbenchGpuIdle

- **Symptom:** a workbench kept its GPUs under 5% busy for 2h.
- **Check:** `oc -n <namespace> get notebook <workbench>`.
- **Fix:** ask the owner to stop it (or `oc -n <namespace> annotate notebook <workbench> kubeflow-resource-stopped=$(date -u +%FT%TZ)`); enable idle culling.

## Platform

### GpuModelCapacity

- **Symptom:** 90%+ (critical) or 80%+ (warning) of a GPU model allocated; at critical new pods stay Pending.
- **Check:** `q 'model:gpu_allocated:ratio'`; `q 'model:gpu_allocated_busy:ratio'`.
- **Fix:** busy low: reclaim idle GPUs; else add nodes of this model.

### GpuDriverUpgradeStuck

- **Symptom:** `upgrade-failed`, or one in-progress `upgrade_state` over 1h; the node's GPUs are unusable.
- **Check:** `oc get node <node> -L nvidia.com/gpu-driver-upgrade-state`; `oc -n nvidia-gpu-operator logs <driver pod>`; `oc get pods -A -o wide --field-selector spec.nodeName=<node>` (pods blocking the drain).
- **Fix:** failed: fix the driver pod error. Stuck: a pod the drain cannot evict, such as KServe `emptyDir` ([deleteEmptyDir](operations.md#gpu-operator-driver-upgrades)) or a PodDisruptionBudget.

### GpuNodeMaintenanceLong

- **Symptom:** a GPU node cordoned or upgrading over 12h.
- **Check:** `oc get node <node> -L nvidia.com/gpu-driver-upgrade-state`.
- **Fix:** done: `oc adm uncordon <node>`; else finish the repair or upgrade.

### RhoaiComponentNotReady

- **Symptom:** a DataScienceCluster component `<Component>Ready` False for 15m.
- **Check:** `oc get dsc -o yaml`; `oc -n redhat-ods-operator logs deploy/rhods-operator`.
- **Fix:** what the message names (dependency operator such as Connectivity Link or Kueue, crashing pod, upgrade), or set it to Removed. KServe: InferenceServiceNotReady.

## Monitoring

### DcgmExporterDown

- **Symptom:** a DCGM exporter target down or no GPU metrics; usage uncounted.
- **Check:** `q 'up{job=~".*dcgm.*"} == 0'`; `oc -n nvidia-gpu-operator get pods -l app=nvidia-dcgm-exporter -o wide` and log.
- **Fix:** fix or restart the pod, or fix the job's namespace in `prometheus-raw.yml` and apply again.

### GpuNodeWithoutMetrics

- **Symptom:** pods request GPUs on a node with no DCGM metrics; hours incomplete.
- **Check:** `q 'pod:gpu_uncounted:count > 0'`.
- **Fix:** get dcgm-exporter running and scraped there.

### PrometheusStorage

- **Symptom:** a Prometheus PVC 90%+ (critical) or 80%+ (warning) full; a full one stops writing.
- **Check:** `q 'prometheus:storage_used:ratio'`; `oc -n ai-infra-monitoring exec prometheus-agg-0 -- df -h /prometheus`.
- **Fix:** grow the PVC (`oc -n ai-infra-monitoring edit pvc data-prometheus-raw-0` or `data-prometheus-agg-0`) and set `STORAGE_RAW` / `STORAGE_AGG` to match (`params.env` does not change an existing claim), or shorten retention.

### KubeStateMetricsDown

- **Symptom:** kube-state-metrics down: no attribution; hours finalize incomplete.
- **Check:** `oc -n ai-infra-monitoring logs deploy/kube-state-metrics`.
- **Fix:** `oc -n ai-infra-monitoring rollout restart deploy/kube-state-metrics`; fix the error.

### RemoteWriteToAggFailing

- **Symptom:** remote write A to B failing or stuck, or B down; billing samples are lost once A drops them.
- **Check:** `oc -n ai-infra-monitoring get pod prometheus-agg-0`; `oc -n ai-infra-monitoring logs prometheus-raw-0 | grep -i remote`.
- **Fix:** bring B back (disk full: PrometheusStorage; network policy). If FinalizedHourMissingInAgg fires, [re-sync](operations.md#re-sync-prometheus-b-from-a).

### PrometheusRuleFailures

- **Symptom:** a rule group failed or missed evaluations in 10m; a gap at minute 0 of `gpu-hourly-v1` loses a finalized hour.
- **Check:** `oc -n ai-infra-monitoring logs prometheus-raw-0 | grep -i rule` (or `prometheus-agg-0`); `oc adm top pod -n ai-infra-monitoring`.
- **Fix:** fix the rule (`make check`), or raise the CPU limit.

### KueueMetricsMissing

- **Symptom:** LocalQueues exist but the `kueue` job has no healthy target.
- **Check:** `q 'up{job="kueue"}'`; Kueue namespace PARAM in `manifests/base/config/prometheus-raw.yml`.
- **Fix:** fix the PARAM (or the Kueue metrics service) and apply again.

### LiteLLMDown

- **Symptom:** a LiteLLM pod exists but `/metrics` is unreadable.
- **Check:** `q 'up{job="litellm"}'`; `oc -n ai-infra-monitoring get secret litellm-metrics-token`.
- **Fix:** Secret missing or wrong (401): [fix it](operations.md#litellm-gateway). `prometheus` callback off (404): enable it. Over 20000 series: exclude labels.

### PrometheusBadConfig

- **Symptom:** the last config or rule reload failed; the old config stays.
- **Check:** `oc -n ai-infra-monitoring exec prometheus-raw-0 -- promtool check config /etc/prometheus/config/prometheus.yml` (or `prometheus-agg-0`).
- **Fix:** fix the hand-edited ConfigMap (`make check` on the source) and apply again.

### PrometheusNotificationsFailing

- **Symptom:** send errors to Alertmanager or dropped alerts.
- **Check:** `oc -n ai-infra-monitoring exec prometheus-raw-0 -- wget -qO- localhost:9090/api/v1/alertmanagers` (and `prometheus-agg-0`).
- **Fix:** fix Alertmanager or the `alerting` block (identical in both configs, [install.md](install.md#alertmanager)); apply again.

### PrometheusNotIngesting

- **Symptom:** a Prometheus appended no samples for 10m; the hour finalizes incomplete.
- **Check:** `oc -n ai-infra-monitoring logs prometheus-raw-0 | grep -i -E "scrape|storage|error"`; `df -h /prometheus` in the pod.
- **Fix:** fix the storage error (full or read-only disk: PrometheusStorage; corrupt WAL) or failing targets.

### PrometheusAggBackupStale

- **Symptom:** CronJob `prometheus-agg-backup` made no snapshot for over 26h.
- **Check:** `oc -n ai-infra-monitoring get jobs`; `oc -n ai-infra-monitoring get volumesnapshot -l app.kubernetes.io/managed-by=prometheus-agg-backup`.
- **Fix:** fix the cause (VolumeSnapshotClass, quota, CSI), then run one: `oc -n ai-infra-monitoring create job --from=cronjob/prometheus-agg-backup prometheus-agg-backup-manual` ([operations.md](operations.md#back-up-and-restore-prometheus-b)).

### AiInfraWatchdog

- **Symptom:** always-firing heartbeat of A; bad when it stops arriving (A or its Alertmanager path is down). Never inhibit.
- **Check:** `oc -n ai-infra-monitoring get pod prometheus-raw-0`; `oc -n ai-infra-monitoring exec prometheus-raw-0 -- wget -qO- localhost:9090/api/v1/alertmanagers`.
- **Fix:** route to a dead man's switch; when it stops, restore A or the path.

### AiInfraWatchdogAgg

- **Symptom:** same for B. Never inhibit.
- **Check:** same with `prometheus-agg-0`.
- **Fix:** route to a dead man's switch, separate from AiInfraWatchdog; restore B or the path.
