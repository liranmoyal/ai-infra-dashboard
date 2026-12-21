# Limitations: what is not verified

Tested only on a sandbox: OpenShift 4.20 SNO on AWS, GPU Operator 26.7, dcgm-exporter 4.9, three GPU nodes (1x L4,
4x T4, 4x L4), four clients. Anything below is covered by docs and `promtool` tests only.

## Hardware

- **L40, RTX 6000 Ada / RTX PRO 6000 Blackwell, B300**: checked against NVIDIA docs and synthetic series
  (`rules/tests/gpu-models.test.yaml`). What only the cards can confirm: [operations.md](operations.md#gpu-models).
- **B300 NVLink**: the `DCGM_FI_DEV_NVLINK_*_TOTAL` fields, the NVLink row, `GpuNvlinkErrors`,
  `GpuNvlinkRecoveryFailed`. Unknown whether B300 reports the Hopper data-link counters, or how many per-link copies.
  No link up/down alert (dcgm-exporter 4.9 has no per-link status). [Day-one step 11](operations.md#day-one-checklist).
- **Shared GPUs** (time-slicing, MIG): not tested.

## Platforms and layouts

- **Kubernetes other than OpenShift**: kind without GPUs only (install, login, dashboards, rules load). No GPU
  attribution seen live.
- **llm-d on OpenShift AI 3.4.2**: checked on 3.5.6 and 3.6.0-ea.2, not 3.4.2.
- **OpenShift AI 3.6+** adds a NetworkPolicy per LLMInferenceService. Apply `examples/llm-d/networkpolicy.yaml` in
  each llm-d namespace, or the `llm-d` and `llm-d-epp` jobs time out (`up=0`).
- **Kueue**: one ClusterQueue per client tested. Quota on a Cohort is not counted.
- **Usernames** such as emails: rules and unit tests only.
- **Pod churn**: an hour is complete only if all of a client's GPUs were counted in 59 of 60 minutes. Many short pods
  may mean more incomplete hours (unmeasured).

## Alerts not seen firing live

- `GpuTemperature` thermal-margin fallback, `GpuFabricManagerDown`, MIG via `GPU_I_ID` (`GpuResourceNotCounted`),
  XIDs 137 and 144-150.
- `KueueReservedNotAllocated` and MIG or `nvidia.com/gpu.shared` capacity (`GpuResourceNotCounted`).
- Alerts from the [best-practice review](dev/best-practices-gaps-2026-12-15.md) (serving SLO burn, Kueue wait and
  evictions, lost GPU, ECC, row remap, PCIe, Prometheus meta alerts): evaluate without errors, never fired on a real fault.
- `ClientGpuIdle`: seen only pending (`for: 2h`).
- `PrometheusAggBackupStale`: sandbox kube-state-metrics had no `cronjobs`, so it never evaluated.
- An alert from Prometheus B reaching Alertmanager: `FinalizedHourMissingInAgg` never fired.

## Not covered by design

- **No owner label**: alerts name the client (namespace owner), not a person. Route by `client` in Alertmanager.
- **No host CPU, memory or disk I/O panels**: node-exporter belongs to the platform's monitoring.
- **Node name = DCGM hostname**: Serving panels link to GPU fleet `var-node` by the Kubernetes node name. If DCGM
  reports another host name, the link finds no node.

## Integrations and procedures

- **Production LokiStack**: sandbox LokiStack only (Logging and Loki Operator 6.6.3, `1x.demo`, ViaQ, MinIO,
  `examples/loki/`). Run `tools/loki-preflight.sh` first ([install.md](install.md#loki-token)).
- **XID lines in Loki**: no XID happened. The Xid and PCI address parsers were checked on a sample line only.
- **Your Alertmanager**: tested with `examples/alertmanager/` and the OpenShift built-in (`--alertmanager openshift`); others only by config.
- **Commands not run**: image mirroring, the Prometheus B restore swap and tar copy, the re-sync from A.
