# Queries

The right-now and period queries below are covered by `rules/tests/skill-queries.test.yaml` in the repo.

`qa` = Prometheus A (raw, 30 days). `qb` = Prometheus B (finalized hourly series, 180 days). Both are defined in SKILL.md.

For a range, replace `30d` with the period the user asked for. `promtool query instant` evaluates at "now"; for a past window use `promtool query instant --time=<RFC3339> ...`.

## Right now (A)

Who holds each GPU, with model and workload:
```promql
gpu:assignment_info
```
Labels: `UUID, gpu, modelName, hostname, namespace, pod, client, workload_type, model, served_model`. A GPU nobody holds has no `pod` and `model="-"`.

GPUs held per client:
```promql
sum by (client) (client:gpu_allocated:count)
```

Busy GPUs per client (0..N):
```promql
sum by (client) (client:gpu_busy:sum)
```

Idle-but-held GPUs per client:
```promql
sum by (client) (client:gpu_allocated:count) - sum by (client) (client:gpu_busy:sum)
```

How busy each GPU is (0..1; `degraded="true"` = GPU_UTIL fallback):
```promql
gpu:busy:ratio
```

Free GPUs per model (no result for a model = none free):
```promql
count by (modelName) (gpu:busy:ratio unless on (UUID) gpu:assignment_info{pod!=""})
```

GPUs held per client and model:
```promql
count by (client, modelName) (gpu:assignment_info{pod!=""})
```

Pods holding a GPU that is not counted (attribution gap):
```promql
pod:gpu_uncounted:count > 0
```

## Over a period (B)

Each hourly series has one sample per hour, written about 20 s after the full UTC hour. Plain `sum_over_time(x[30d])` counts each sample once and is correct. To join two hourly series (for example to keep complete hours only), use an aligned 1h subquery and read each sample with `last_over_time(x[1h] offset -59m)`, the same trick the dashboards use; a bare series inside a subquery is stale at hh:00:00 and returns nothing.

GPU-hours allocated per client and model, complete hours only:
```promql
sum by (client, modelName) (
  sum_over_time((
      last_over_time(client:gpu_allocated_hours_v2:1h[1h] offset -59m)
    and on (client, modelName)
      (last_over_time(client:gpu_hour_complete_v2:1h[1h] offset -59m) == 1)
  )[30d:1h])
)
```
Sum over `workload_type` is fine; summing across `modelName` is not.

All GPU-hours, complete or not (compare with the above to see what the gaps cost):
```promql
sum by (client, modelName) (sum_over_time(client:gpu_allocated_hours_v2:1h[30d]))
```

Busy and idle GPU-hours: same queries with `client:gpu_busy_hours_v2:1h` or `client:gpu_idle_hours_v2:1h`.

Incomplete hours per client and model (report these as gaps):
```promql
sum by (client, modelName) (
    count_over_time(client:gpu_hour_complete_v2:1h[30d])
  - sum_over_time(client:gpu_hour_complete_v2:1h[30d])
)
```
Hours seen minus complete hours. An hour with no sample at all is also a gap; compare the hours seen with the hours in the period.

Efficiency over the period (ratio of sums, never an average of ratios):
```promql
  sum by (client, modelName) (sum_over_time(client:gpu_efficiency_weighted_hours_v2:1h[30d]))
/
  (sum by (client, modelName) (sum_over_time(client:gpu_efficiency_allocated_hours_v2:1h[30d])) > 0)
```
Clients without profiling data drop out instead of showing NaN.

Busy hours that used the rough fallback:
```promql
sum by (client, modelName) (sum_over_time(client:gpu_busy_hours_degraded_v2:1h[30d]))
```

GPU-hours by workload type (workbench, inference, ray, training, other):
```promql
sum by (client, workload_type, modelName) (sum_over_time(client:gpu_allocated_hours_v2:1h[30d]))
```

Tokens served per client (vLLM, `_v1` only, models summed):
```promql
sum by (client) (sum_over_time(client:vllm_tokens_v1:1h[30d]))
```

## Notes

- `_v2` starts on the date it was deployed. Older hours exist only as `_v1` (no `modelName`). If the range starts before `_v2` exists, say so.
- B keeps 180 days; A keeps finalized hours for 30 days and can refill B (`docs/operations.md#re-sync-prometheus-b-from-a`).
- Hours are UTC.
