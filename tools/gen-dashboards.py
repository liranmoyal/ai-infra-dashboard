#!/usr/bin/env python3
"""Generates the GPU usage dashboards: dashboards/{start-here,gpu-fleet,gpu-clients,serving-platform}.json.

Raw metric and label names live once, in the constants below. Expressions that several panels
need, or long joins, are recording rules in rules/dashboard.rules.yaml (group gpu-dashboard).
After a change:
    python3 tools/gen-dashboards.py dashboards && make test-dashboards
Usage: gen-dashboards.py OUTDIR [start-here|gpu-fleet|gpu-clients|serving-platform ...]
"""
import functools
import json
import os
import re
import subprocess
import sys

# ---------- names (dcgm-exporter 4.9.0, sandbox capture 2026-12-14) ----------
M_UTIL = "DCGM_FI_DEV_GPU_UTIL_RATIO"  # 0..1; every GPU has it, so it also fills the variables
M_FB_CAP = "DCGM_FI_DEV_FB_CAPACITY_BYTES"
M_POWER = "DCGM_FI_DEV_BOARD_POWER_WATTS"
M_POWER_LIMIT = "DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS"  # not in the default counters
M_TEMP = "DCGM_FI_DEV_GPU_TEMP_CELSIUS"
M_SLOWDOWN = "DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS"  # not in the default counters
HOST = "hostname"  # DCGM node label (lowercase in 4.x)
COMPLETE = "client:gpu_hour_complete_v1:1h"
COVERAGE = "client:gpu_hour_coverage_v1:1h"  # 0..1 share of the hour Prometheus A was up
HEARTBEAT = "client:gpu_hour_heartbeat_v1:1h"  # same share, cluster-wide, written every hour even with no GPU allocated
TOKENS = "client:vllm_tokens_v1:1h"  # vLLM tokens in the hour per client, namespace, model_name, type
CLIENT_SEL = '{client=~"$client"}'

RAW = {"type": "prometheus", "uid": "prometheus-raw"}
AGG = {"type": "prometheus", "uid": "prometheus-agg"}
LOKI_INFRA = {"type": "loki", "uid": "${loki_infra}"}
LOKI_APP = {"type": "loki", "uid": "${loki_app}"}
MIXED = {"type": "datasource", "uid": "-- Mixed --"}
TAGS = ["gpu-usage"]
LINKS = [{"type": "link", "title": "Start here", "url": "/d/start-here/start-here", "icon": "dashboard",
          "tags": [], "asDropdown": False, "includeVars": False, "keepTime": True, "targetBlank": False},
         {"type": "dashboards", "tags": TAGS, "asDropdown": True, "title": "GPU dashboards",
          "includeVars": True, "keepTime": True}]
TILE_H = 4  # every stat tile is this high; a row of n tiles splits the 24 columns evenly (the last takes any remainder)


class Layout:
    def __init__(self):
        self.x = self.y = self.rowh = 0
        self.id = 0
        self.panels = []
        self.target = self.panels  # a collapsed row keeps its panels inside the row

    def full(self):
        """No ragged lines: every line of panels fills the 24 columns, at one height."""
        line = [q for q in self.target if q["gridPos"]["y"] == self.y and q["type"] != "row"]
        assert self.x in (0, 24), f"ragged line ending with {self.target[-1].get('title')}: {self.x}/24 columns"
        assert len({q["gridPos"]["h"] for q in line}) <= 1, f"mixed heights in line: {[q['title'] for q in line]}"

    def add(self, p, w, h):
        if self.x + w > 24:
            self.full()
            self.x, self.y, self.rowh = 0, self.y + self.rowh, 0
        self.id += 1
        p["id"] = self.id
        p["gridPos"] = {"h": h, "w": w, "x": self.x, "y": self.y}
        self.x += w
        self.rowh = max(self.rowh, h)
        self.target.append(p)

    def tiles(self, *ps):
        """One full-width line of equal stat tiles."""
        for i, p in enumerate(ps):
            self.add(p, 24 // len(ps) + (24 % len(ps) if i == len(ps) - 1 else 0), TILE_H)

    def row(self, title, collapsed=False):
        if self.panels:
            self.full()
        self.x, self.y, self.rowh = 0, self.y + self.rowh, 0
        p = {"type": "row", "title": title, "collapsed": collapsed, "panels": []}
        self.target = self.panels
        self.add(p, 24, 1)
        self.x, self.y, self.rowh = 0, self.y + 1, 0
        if collapsed:
            self.target = p["panels"]


# Grafana variables that are not valid PromQL outside a string; swapped for unused durations (or, for the price,
# an unused number) while formatting.
GRAFANA_DURATIONS = {"$__rate_interval": "997ms", "$__range": "991ms", "$__interval": "983ms", "$tz": "977ms",
                     "$gpu_hour_price": "987654.321"}
_STR = r'"(?:[^"\\]|\\.)*"'
_STR_ARGS = re.compile(rf"^\s*{_STR}(?:,\s*{_STR})*,?$")


@functools.lru_cache(maxsize=None)
def promql(expr):
    """The query laid out by promtool's PromQL formatter (one operation per line once it is long), with
    consecutive string arguments (label_replace) kept on one line. promtool also rejects an invalid query."""
    q = expr
    for var, dur in GRAFANA_DURATIONS.items():
        assert dur not in expr, f"placeholder {dur} already in {expr}"
        q = q.replace(var, dur)
    r = subprocess.run(["promtool", "--experimental", "promql", "format", q], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"invalid PromQL: {expr}\n{r.stderr}")
    q = r.stdout.rstrip("\n")
    for var, dur in GRAFANA_DURATIONS.items():
        q = q.replace(dur, var)
    out = []
    for line in q.split("\n"):
        if _STR_ARGS.match(line) and out and _STR_ARGS.match(out[-1]) and out[-1].endswith(","):
            out[-1] += " " + line.strip()
        else:
            out.append(line)
    return "\n".join(out)


def t(expr, legend="", ref="A", ds=RAW, instant=False, fmt=None, interval=None):
    d = {"refId": ref, "datasource": ds, "expr": promql(expr), "legendFormat": legend or "__auto",
         "range": not instant, "instant": instant}
    if fmt:
        d["format"] = fmt
    if interval:
        d["interval"] = interval
    return d


def lt(expr, ref="A", ds=LOKI_INFRA, legend="", qtype="range"):
    return {"refId": ref, "datasource": ds, "expr": expr, "legendFormat": legend, "queryType": qtype}


# ---------- panel help: the first part of every (i) tooltip ----------
# One short line per panel title; the panel's own desc (one short note, if needed) follows.
PANEL_HELP = {
    # GPU fleet
    "GPUs in the cluster": "GPUs reporting now; fewer than you own means one is missing.",
    "GPUs reserved": "GPUs held by running pods now; a shared GPU counts once.",
    "How hard the GPUs work": "Average share of time the GPUs are busy.",
    "Reserved but doing nothing": "Reserved GPUs sitting idle now, in whole GPUs; lower is better.",
    "Who is using which GPU": "One row per GPU: where it sits in the server (index, PCI bus id), its user and pod, VRAM used and free; click a name to drill in. vLLM reserves most of the card at start, so VRAM used is high even when idle: vLLM KV cache used is the real load.",
    "GPU models at a glance": "Per GPU model: count, reserved, busy, and reserved share now and in 30 days.",
    "Busy by GPU model": "Average busy share per GPU model over time.",
    "Will we run out of GPUs?": "Reserved share per GPU model; dashed line = 30-day trend guess.",
    "Busy, each GPU": "Busy share per GPU; dashed orange = rough estimate.",
    "Real work, each GPU": "Share of compute cores working (SM active); needs profiling turned on.",
    "Memory used, each GPU": "GPU memory used; model servers keep this high on purpose.",
    "Power, each GPU": "Power draw versus the GPU's limit; near 100% means power-capped.",
    "Temperature, each GPU": "GPU temperature; a steady climb points at cooling trouble.",
    "Link traffic, each GPU": "GPU-to-GPU (NVLink) traffic per second; not yet verified on hardware.",
    "Link errors, each GPU": "GPU-to-GPU (NVLink) errors per second; 0 is healthy.",
    "GPU servers": "Every GPU node; red 'NO DCGM DATA' means its usage is not counted.",
    # GPU clients
    "Reserved": "GPU-hours held by all teams in the time range.",
    "Used": "Share of reserved GPU-hours that did work; low means idle GPUs.",
    "Wasted": "Reserved GPU-hours that sat idle; lower is better.",
    "No owner": "Share of reserved GPU-hours with no team; high means namespaces need owners.",
    "Data age": "Time since the last hourly total; over 2 hours means collection stopped.",
    "Top 10 wasting teams": "Teams with the most idle GPU-hours in the time range.",
    "Used vs wasted per hour": "Busy and idle GPU-hours each hour; gaps are incomplete hours.",
    "GPU-hours per team": "Per team: reserved, busy and idle GPU-hours, and data coverage.",
    "GPUs held vs working": "GPUs each team holds versus GPUs doing work; far apart means idle.",
    "Which GPUs each team holds": "One row per GPU the selected teams hold, with live use. vLLM KV cache used is the real load on a vLLM card (VRAM used includes vLLM's upfront reservation).",
    "Cost of idle GPUs": "Idle GPU-hours times the price per GPU-hour.",
    "Cost per team": "Reserved and idle GPU-hours times the price per GPU-hour.",
    "Cost per million tokens": "Reserved GPU cost per million tokens processed.",
    "Quota reserved but idle": "Quota GPUs (Kueue) reserved but not busy now; 0 is good.",
    "Quota vs use over time": "Quota, reserved and busy GPUs per team over time.",
    "Jobs waiting for a GPU": "Jobs waiting in the queue per team; long waits mean quota is short.",
    "Quota and use per team": "Per team now: quota, reserved, admitted, held and busy GPUs.",
    "Text generated per second": "Tokens per second per team and model, live.",
    "Tokens per team and model": "Total tokens per team and model in the time range; click a model.",
    "Wasted GPU-hours per day": "Idle GPU-hours per team per day.",
    "How owners are found": "How namespaces get a team: label, project requester, or none.",
    "Per team and GPU model": "GPU-hours per team split by GPU model, for per-model pricing.",
    "Real work per team": "Share of compute cores working (SM active) on each team's GPUs.",
    "Hours with gaps": "Hours with missing data, left out of totals; 0 is good.",
    "Which hours are complete": "Green = complete hour, red = incomplete and left out of totals.",
    # Serving and platform
    "Requests per second": "Finished requests per second; 0 during traffic means serving is down.",
    "Time to first word": "Wait for the first word, slowest 5% of requests (p95 TTFT).",
    "Requests waiting": "Requests queued in the model servers; above 0 for long means overloaded.",
    "Model memory, fullest pod": "Working memory (KV cache) of the fullest pod; high alone is fine.",
    "Answers by outcome": "Finished requests by reason; orange = cut short, red = failed.",
    "Time to first word, per model": "Wait for the first word per model: typical (p50), p95, p99.",
    "Running vs waiting": "Requests running and waiting per model; long waiting means overloaded.",
    "Total time per answer": "Total request time per model: typical (p50), p95, p99.",
    "Text produced per second": "Prompt and generated tokens per second per model.",
    "Model memory per pod": "Working memory (KV cache) per pod; click a line for its node.",
    "Time waiting in line": "Time requests wait before starting; rises before the first-word wait does.",
    "Requests bumped for memory": "Requests evicted for lack of memory (preemptions); above 0 means pressure.",
    "Time between words": "Time between streamed words (inter-token latency); a rise means overload.",
    "Requests waiting per pod": "Requests waiting in each pod; above 0 for long means add capacity.",
    "Prompt reuse": "Share of prompt tokens served from cache (prefix cache); higher is faster and cheaper.",
    "Where the time goes": "Average time per request waiting, reading the prompt and writing the answer.",
    "Tokens per request": "Average prompt and answer length; a jump points at one heavy client.",
    "Usage per model in the time range": "What each model served in the picked time range, counted on the model servers: every caller, with or without LiteLLM.",
    "Gateway usage per model in the time range": "What went through LiteLLM per model name in the picked time range: requests, tokens, spend, and how many keys used it.",
    "Tokens per second, per model": "Prompt tokens read and tokens generated per second by each model.",
    "Requests per second, per model": "Finished requests per second for each model.",
    "Model servers: load and GPUs": "Each KServe model server: owning team, traffic, share through LiteLLM, queue, memory, first-word wait, GPUs.",
    "Who drives each model": "Each LiteLLM key per model server: requests, its share of that server, and the GPUs it keeps busy.",
    "LiteLLM vs direct traffic": "Requests per model server: all, and through LiteLLM; the gap is callers that skip the gateway.",
    "GPUs held per key": "Model-server GPUs held on behalf of each LiteLLM key: its share of the server's requests times the server's GPUs. Held, not busy.",
    "Model servers behind the router": "Model servers the llm-d router can use; 0 means nothing can serve.",
    "Router traffic and rejections": "Requests per second through the llm-d router, and its rejections.",
    "Router delay": "Request time through the llm-d router: p50, p95, p99.",
    "Gateway users": "Each LiteLLM key: traffic, error share, refusals and last-hour spend.",
    "Gateway requests": "LiteLLM requests: answered, refused (rate limit 429 or budget 422), client mistakes (other 4xx), failed (5xx).",
    "Gateway backend failures and fallbacks": "Failed backend calls, and requests moved to a fallback model.",
    "Gateway backends down": "Each LiteLLM backend: 0 healthy, 1 partly failing, 2 down.",
    "Gateway time vs model time": "Average request time through LiteLLM and of the model call alone; the gap is the gateway.",
    "Team budgets": "Each LiteLLM team: its budget, what is left, and the share used; at 100% its keys are refused.",
    "Key budgets": "Each LiteLLM key with a budget: the budget, what is left, and the share used.",
    "Gateway users in the time range": "Per key and user over the selected time range: requests, tokens, spend, refusals (limit or budget).",
    "Spend per team": "LiteLLM spend per team, per hour.",
    "Llama Stack and Guardrails status": "Phase of each Llama Stack and Guardrails deployment.",
    "OpenShift AI parts not ready": "OpenShift AI components, model servers and Ray clusters not ready.",
    "MaaS requests, rate-limited, errors": "MaaS gateway requests, rate-limit refusals (429) and server errors (5xx).",
    "Top MaaS users and subscriptions": "Tokens and requests per MaaS subscription in the time range.",
    "What exactly is down": "Scrape targets down and component pods not ready; empty is good.",
    "Pods that keep restarting": "Component pods that restarted in the time range; empty is good.",
    "Node errors by kind": "Error lines in node logs over time, by kind.",
    "Latest GPU and kernel errors": "Newest node error lines, with GPU error code (Xid) when present.",
    "GPU address lookup": "Maps a GPU address from a log line to its GPU and node.",
    "Operator warnings and errors": "Operator and serving log lines with the chosen severity words.",
    # Start here (the per-layer tiles get their help from START_LAYERS)
    "Firing alerts": "Every firing alert, likeliest root cause first.",
}
_HELP_USED = set()


def describe(title, desc=""):
    """Panel tooltip: one short plain sentence, then the panel's own short note (desc), if any."""
    _HELP_USED.add(title)
    return " ".join(x for x in (PANEL_HELP[title], desc) if x)


# decimals per unit, so the same kind of number shows the same precision on every panel
DECIMALS = {"percentunit": 1, "watt": 0, "celsius": 0, "bytes": 1, "Bps": 1, "s": 1, "reqps": 2, "short": 0, "none": 1,
            "suffix: GPU-h": 1}
BY_NAME = {"mode": "palette-classic-by-name"}  # a series keeps its colour (e.g. one client) in every panel


def panel(kind, title, targets, desc="", unit=None, ds=RAW, defaults=None, overrides=None,
          options=None, transformations=None, noValue=None, decimals=None, links=None, **extra):
    """noValue = the text shown when the query returns nothing; say why (e.g. 'No vLLM pods').
    links = data links on every value (series or stat)."""
    fd = {"unit": unit} if unit else {}
    if decimals is not None or unit in DECIMALS:
        fd["decimals"] = DECIMALS[unit] if decimals is None else decimals
    if noValue is not None:
        fd["noValue"] = noValue
    if links:
        fd["links"] = links
    fd.update(defaults or {})
    if unit == "percentunit":  # a share: 0..1; an open-ended one (max None) gets 1 as a soft max only
        fd.setdefault("min", 0)
        if fd.get("max", 1) is None:
            del fd["max"]
            fd.setdefault("custom", {})["axisSoftMax"] = 1
        else:
            fd.setdefault("max", 1)
    assert kind != "stat" or fd.get("noValue") or fd.get("mappings"), f"stat {title!r} needs noValue or mappings"
    p = {"type": kind, "title": title, "description": describe(title, desc), "datasource": ds, "targets": targets,
         "fieldConfig": {"defaults": fd, "overrides": overrides or []}, "options": options or {}}
    if transformations:
        p["transformations"] = transformations
    p.update(extra)
    return p


def legend(calcs=("lastNotNull", "mean", "max"), sort_by="Mean"):
    """Table legend under the graph, busiest series first; tooltip lists all series, highest first."""
    return {"legend": {"showLegend": True, "displayMode": "table", "placement": "bottom", "calcs": list(calcs),
                       "sortBy": sort_by, "sortDesc": True},
            "tooltip": {"mode": "multi", "sort": "desc"}}


def ts(title, targets, desc="", unit=None, ds=RAW, minmax=None, overrides=None, bars=False, steps=None,
       noValue=None, decimals=None, **extra):
    custom = {"spanNulls": False, "showPoints": "never", "lineWidth": 1, "fillOpacity": 10, "gradientMode": "opacity"}
    if bars:
        custom.update({"drawStyle": "bars", "fillOpacity": 60, "stacking": {"mode": "none"}})
    d = {"custom": custom, "color": BY_NAME}
    if steps:
        d["thresholds"] = {"mode": "absolute", "steps": steps}
        custom["thresholdsStyle"] = {"mode": "line+area"}
    if minmax:
        d["min"], d["max"] = minmax
    return panel("timeseries", title, targets, desc, unit, ds, d, overrides, legend(),
                 noValue=noValue, decimals=decimals, **extra)


def stat_options(text_mode="value", spark=False):
    """Every tile looks the same: coloured value (colour only from thresholds), centred, optional sparkline."""
    return {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}, "colorMode": "value",
            "graphMode": "area" if spark else "none", "textMode": text_mode, "justifyMode": "center",
            "wideLayout": True, "showPercentChange": False}


def stat(title, expr, desc="", unit=None, ds=RAW, steps=None, noValue=None, mappings=None, targets=None,
         text_mode="value", spark=False, decimals=None):
    """spark=True runs the query over the time range (not instant) to draw a sparkline under the current value."""
    d = {"thresholds": {"mode": "absolute", "steps": steps or TXT}, "color": {"mode": "thresholds"}}
    if mappings:
        d["mappings"] = mappings
    return panel("stat", title, targets or [t(expr, instant=not spark, ds=ds)], desc, unit, ds, d,
                 options=stat_options(text_mode, spark), noValue=noValue, decimals=decimals)


def table(title, targets, rename, desc="", ds=RAW, overrides=None, noValue=None, cell_noValue=None, widths=None,
          merge=True):
    """targets are instant table queries merged into one row per series key. Only the `rename` columns show, in
    that order, so internal labels (__name__, job, instance, info values) stay hidden. noValue = text for an
    empty table, cell_noValue = text for an empty cell, widths = {column: pixels}."""
    # Recorded series keep __name__, different in each query, and merge would not join their rows.
    tr = [{"id": "organize", "options": {"excludeByName": {"__name__": True}}}, {"id": "merge", "options": {}}] if merge else []
    tr.append({"id": "filterFieldsByName", "options": {"include": {"names": list(rename)}}})
    tr.append({"id": "organize", "options": {"excludeByName": {}, "renameByName": rename,
                                             "indexByName": {k: i for i, k in enumerate(rename)}}})
    if cell_noValue is None and merge and len(targets) > 1:
        cell_noValue = "-"  # else an empty cell shows the whole-table noValue text
    ovr = [] if cell_noValue is None else [
        {"matcher": {"id": "byRegexp", "options": ".*"}, "properties": [{"id": "noValue", "value": cell_noValue}]}]
    ovr += overrides or []
    ovr += [{"matcher": {"id": "byName", "options": rename[k]}, "properties": [{"id": "custom.width", "value": w}]}
            for k, w in (widths or {}).items()]
    return panel("table", title, targets, desc, None, ds, {"custom": {"align": "auto", "minWidth": 80}}, ovr,
                 {"showHeader": True, "cellHeight": "sm"}, tr, noValue=noValue)


def unit_override(name, unit):
    """Table column unit, with the same decimals as panels of that unit."""
    props = [{"id": "unit", "value": unit}] + ([{"id": "decimals", "value": DECIMALS[unit]}] if unit in DECIMALS else [])
    return {"matcher": {"id": "byName", "options": name}, "properties": props}


def link_override(name, url, title=None):
    """Table column whose cells open url (Grafana data link variables allowed)."""
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": "links", "value": [{"title": title or f"Open {name} ${{__value.raw}}", "url": url}]}]}


def money(name):
    """Table cost column: plain number with cents (the currency is whatever the price was typed in)."""
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": "unit", "value": "short"}, {"id": "decimals", "value": 2}]}


def qvar(name, label, query, ds=RAW, all_value=".+", refresh=1):
    """all_value None = 'All' lists every value (needed where the value goes to Loki, which rejects a wildcard).
    refresh 1 = on load; 2 = on time range change, only for a list that depends on the range."""
    v = {"type": "query", "name": name, "label": label, "datasource": ds, "definition": query,
         "query": {"qryType": 1, "query": query, "refId": "PrometheusVariableQueryEditor-VariableQuery"},
         "refresh": refresh, "sort": 1, "multi": True, "includeAll": True,
         "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
         "options": [], "regex": "", "hide": 0}
    if all_value:
        v["allValue"] = all_value
    return v


def nsvar(name, label, pod_regex, fallback):
    """Hidden namespace setting: where pods named pod_regex run (kube-state-metrics), else fallback (OpenShift name)."""
    q = (f'query_result(count by (namespace) (kube_pod_info{{pod=~"{pod_regex}"}})'
         f' or on() label_replace(vector(1), "namespace", "{fallback}", "", ""))')
    v = qvar(name, label, q)
    v["query"]["qryType"] = 3
    v.update(multi=False, includeAll=False, regex='/namespace="([^"]+)"/', hide=2,
             current={"selected": True, "text": fallback, "value": fallback},
             description=f"Detected from the pods {pod_regex}; {fallback} when none run.")
    return v


def textvar(name, label, value, desc=""):
    return {"type": "textbox", "name": name, "label": label, "query": value, "description": desc, "hide": 0,
            "current": {"text": value, "value": value}, "options": [{"selected": True, "text": value, "value": value}]}


def annotation(name, expr, color, title, text, tags):
    return {"name": name, "datasource": RAW, "enable": True, "iconColor": color, "expr": promql(expr), "step": "1m",
            "titleFormat": title, "textFormat": text, "tagKeys": tags, "useValueForTime": False}


# The same markers on every dashboard, so one incident lines up across layers. A run of samples shows as a region.
ANNOTATIONS = {"list": [
    # DCGM sets namespace and pod while a pod holds the GPU; `or` keeps an Xid on a GPU with no owner series.
    annotation("New GPU Xid", "gpu:xid_new:code * on (UUID) group_left (client) gpu:owner:info or on (UUID) gpu:xid_new:code",
               "red", "Xid {{hostname}} GPU {{gpu}}", "{{namespace}}/{{pod}} client {{client}}", "hostname,client,pod"),
    annotation("GPU node maintenance", "node:gpu_maintenance_active:info", "blue", "GPU maintenance {{node}}",
               "Driver upgrade or cordon: alerts of this node are expected", "node"),
    annotation("Critical alerts", 'ALERTS{alertstate="firing", severity="critical"}', "orange", "{{alertname}}",
               "{{namespace}} {{pod}} {{node}} {{UUID}}", "layer"),
]}


def dashboard(uid, title, desc, lay, variables, time_from="now-24h", timezone="browser", refresh="1m"):
    lay.full()
    live = refresh == "1m"  # live dashboards also offer 30s
    return {"uid": uid, "title": title, "description": desc, "tags": TAGS, "editable": True,
            "schemaVersion": 39, "version": 1, "graphTooltip": 1, "timezone": timezone,
            "time": {"from": time_from, "to": "now"}, "refresh": refresh,
            "annotations": ANNOTATIONS, "links": LINKS,
            "timepicker": {"refresh_intervals": ["30s"] * live + ["1m", "5m", "15m", "1h"]},
            "templating": {"list": variables}, "panels": lay.panels}


def or_zero(expr, base):
    """0 instead of no data only when `base` has data, so missing data never shows as zero."""
    return f"({expr}) or 0 * {base}"


GREEN_RED = [{"color": "green", "value": None}, {"color": "red", "value": 1}]


def capacity_level(name):
    """The alert threshold recorded in rules/capacity.rules.yaml, so panels and alerts share one number."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rules", "capacity.rules.yaml")
    m = re.search(rf"record: {re.escape(name)}\n\s+expr: \|\n\s+vector\(([0-9.]+)\)", open(path).read())
    assert m, f"{name} not found in rules/capacity.rules.yaml"
    return float(m.group(1))


# one palette for meaning: green = fine, orange (amber) = warning, red = act; everything else is neutral text
CAP_STEPS = [{"color": "green", "value": None}, {"color": "orange", "value": capacity_level("capacity:warning:ratio")},
             {"color": "red", "value": capacity_level("capacity:critical:ratio")}]
# busy below capacity:busy_low:ratio = GPUs doing little work (the level GpuFleetFullButIdle and KueueQuotaIdle use)
BUSY_STEPS = [{"color": "orange", "value": None}, {"color": "green", "value": capacity_level("capacity:busy_low:ratio")}]


def cap_override(name):
    """Table column as a percentage, coloured green / amber / red at the alert levels."""
    return {"matcher": {"id": "byName", "options": name}, "properties": [
        {"id": "unit", "value": "percentunit"},
        {"id": "thresholds", "value": {"mode": "absolute", "steps": CAP_STEPS}},
        {"id": "custom.cellOptions", "value": {"type": "color-text"}}]}


TXT = [{"color": "text", "value": None}]

# ---------- shared GPU variables (filled from the data, never a model list) ----------
GPU_VARS = [
    qvar("model", "GPU model", f"label_values({M_UTIL}, modelName)"),
    qvar("node", "Node", f'label_values({M_UTIL}{{modelName=~"$model"}}, {HOST})'),
    qvar("gpu", "GPU (UUID)", f'label_values({M_UTIL}{{modelName=~"$model", {HOST}=~"$node"}}, UUID)'),
]
GPU_VARS[2]["hide"] = 2  # a filter nobody needs on the bar; var-gpu in a URL still works
F = f'modelName=~"$model", {HOST}=~"$node", UUID=~"$gpu"'
LEG = f"{{{{{HOST}}}}} GPU {{{{gpu}}}} ({{{{modelName}}}})"
DEGRADED_OVR = {"matcher": {"id": "byRegexp", "options": ".*degraded=true.*"},
                "properties": [{"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
                               {"id": "color", "value": {"mode": "fixed", "fixedColor": "orange"}}]}
LIMIT_OVR = [unit_override("Memory", "bytes"), unit_override("Power cap", "watt"),
             unit_override("Slows at", "celsius")]
LIMIT_NAMES = {"Value #L1": "Memory", "Value #L2": "Power cap", "Value #L3": "Slows at"}


def limit_targets(by):
    return [t(f"max by ({by}) ({M_FB_CAP}{{{F}}})", ref="L1", instant=True, fmt="table"),
            t(f"max by ({by}) ({M_POWER_LIMIT}{{{F}}})", ref="L2", instant=True, fmt="table"),
            t(f"max by ({by}) ({M_SLOWDOWN}{{{F}}})", ref="L3", instant=True, fmt="table")]


def assignment_table(title, sel, desc, noValue):
    """One row per GPU (or per pod on a shared GPU) from gpu:assignment_info, plus live busy, VRAM used/free and where the card sits (index, PCI bus id, device)."""
    rename = {HOST: "Node", "gpu": "GPU #", "pci_bus_id": "PCI slot (bus id)", "device": "Device", "modelName": "GPU model", "UUID": "UUID", "client": "User",
              "attribution_source": "Attribution", "namespace": "Namespace", "pod": "Pod",
              "workload_type": "Workload", "model": "Model", "served_model": "Served model (vLLM)",
              "model_source": "Model source",
              "Value #B": "Busy", "Value #C": "VRAM used", "Value #D": "VRAM free", "Value #E": "VRAM used %", "Value #F": "vLLM KV cache used"}
    links = {"User": "/d/gpu-clients/gpu-clients?${__url_time_range}&var-client=${__value.raw}",
             "Pod": "/d/serving-platform/serving-platform?${__url_time_range}"
                    "&var-serving_ns=${__data.fields.namespace}&var-vllm_pod=${__value.raw}",
             "UUID": f"/d/gpu-fleet/gpu-fleet?${{__url_time_range}}&var-node=${{__data.fields.{HOST}}}&var-gpu=${{__value.raw}}"}
    return table(title, [
        t(f"gpu:assignment_info{{{sel}}}", ref="A", instant=True, fmt="table"),
        t(f"max by (UUID) (gpu:busy:ratio{{{sel}}})", ref="B", instant=True, fmt="table"),
        # VRAM per GPU, kept to the GPUs in A (the gpu:fb_* series carry no client label)
        t(f"max by (UUID, pci_bus_id, device) (gpu:fb_used:bytes) and on (UUID) gpu:assignment_info{{{sel}}}", ref="C", instant=True, fmt="table"),
        t(f'max by (UUID) (gpu:fb_free:bytes) and on (UUID) gpu:assignment_info{{{sel}}}',
          ref="D", instant=True, fmt="table"),
        t(f'max by (UUID) (gpu:fb_used:bytes / gpu:fb_capacity:bytes) and on (UUID) gpu:assignment_info{{{sel}}}',
          ref="E", instant=True, fmt="table"),
        # vLLM reserves the card at start, so VRAM used is always high; the KV cache fill is the real load
        t(f'gpu:vllm_kv_cache_used:ratio and on (UUID) gpu:assignment_info{{{sel}}}', ref="F", instant=True, fmt="table"),
    ], rename, desc=desc, noValue=noValue, cell_noValue="-", widths={"UUID": 330, "pod": 280, "model_source": 260},
        overrides=[unit_override("Busy", "percentunit"), unit_override("VRAM used", "bytes"),
                   unit_override("VRAM free", "bytes"), unit_override("VRAM used %", "percentunit"),
                   unit_override("vLLM KV cache used", "percentunit")]
        + [link_override(col, url) for col, url in links.items()])



# ---------- 1. GPU fleet ----------
NO_DCGM = "No DCGM data for this selection"


def fleet():
    L = Layout()
    gpus = f"count(group by (UUID) (gpu:busy:ratio{{{F}}}))"
    share = 'model:gpu_allocated:ratio{modelName=~"$model"}'
    # A falling line goes below 0, and a removed model keeps a projection from old samples: clamp, keep current models.
    forecast = f"clamp(predict_linear({share}[$__range], 30 * 86400), 0, 2) and on (modelName) {share}"
    L.row("Overview")
    L.tiles(
        stat("GPUs in the cluster", gpus, "", "short", noValue=NO_DCGM),
        stat("GPUs reserved", or_zero(f"sum(gpu:allocated:share{{{F}}})", gpus), "", "none", noValue=NO_DCGM,
             spark=True),
        stat("How hard the GPUs work", f"avg(max by (UUID) (gpu:busy:ratio{{{F}}}))", "", "percentunit",
             steps=BUSY_STEPS, noValue=NO_DCGM, spark=True),
        stat("Reserved but doing nothing",
             or_zero(f"sum((1 - gpu:busy:ratio{{{F}}}) * ignoring (degraded, client, workload_type) "
                     f"gpu:allocated:share{{{F}}})", gpus),
             "", "none",
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.5}], noValue=NO_DCGM, spark=True))
    L.add(assignment_table("Who is using which GPU", F, "", NO_DCGM), 24, 8)
    L.add(table("GPU models at a glance", [
        t(f"count by (modelName) (group by (UUID, modelName) (gpu:busy:ratio{{{F}}}))", ref="A", instant=True, fmt="table"),
        t(f"sum by (modelName) (gpu:allocated:share{{{F}}})", ref="B", instant=True, fmt="table"),
        t(f"avg by (modelName) (gpu:busy:ratio{{{F}}})", ref="C", instant=True, fmt="table"),
        t(f"avg by (modelName) (gpu:efficiency:ratio{{{F}}})", ref="D", instant=True, fmt="table"),
        t(f'count by (modelName) (gpu:busy:ratio{{{F}, degraded="true"}})', ref="E", instant=True, fmt="table"),
        t(share, ref="G", instant=True, fmt="table"),
        t(forecast, ref="H", instant=True, fmt="table"),
    ] + limit_targets("modelName"),
        dict({"modelName": "Model", "Value #A": "GPUs", "Value #B": "Reserved", "Value #G": "Reserved %",
              "Value #H": "In 30 days", "Value #C": "Busy",
              "Value #D": "Real work", "Value #E": "Fallback"}, **LIMIT_NAMES),
        noValue=NO_DCGM, cell_noValue="n/a",
        overrides=LIMIT_OVR + [unit_override(n, "percentunit") for n in ("Busy", "Real work")]
        + [unit_override(n, "short") for n in ("GPUs", "Fallback")] + [unit_override("Reserved", "none")]
        + [cap_override("Reserved %"), cap_override("In 30 days")]), 24, 6)

    L.row("Busy over time", collapsed=True)
    L.add(ts("Busy by GPU model", [t(f"avg by (modelName) (gpu:busy:ratio{{{F}}})", "{{modelName}}")],
             "", "percentunit", minmax=(0, 1), steps=BUSY_STEPS, noValue=NO_DCGM), 24, 8)

    L.row("Capacity forecast", collapsed=True)
    L.add(ts("Will we run out of GPUs?", [
        t(share, "{{modelName}}", "A"), t(forecast, "{{modelName}} in 30 days", "B")],
        "", "percentunit", minmax=(0, None), steps=CAP_STEPS, noValue=NO_DCGM,
        overrides=[{"matcher": {"id": "byRegexp", "options": ".* in 30 days"},
                    "properties": [{"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}}]}]), 24, 8)

    L.row("Per GPU", collapsed=True)
    L.add(ts("Busy, each GPU", [t(f"max by ({HOST}, UUID, gpu, degraded) (gpu:busy:ratio{{{F}}})",
                                  f"{{{{{HOST}}}}} GPU {{{{gpu}}}} degraded={{{{degraded}}}}")],
             "", "percentunit", minmax=(0, 1), steps=BUSY_STEPS, overrides=[DEGRADED_OVR], noValue=NO_DCGM), 12, 8)
    L.add(ts("Real work, each GPU", [t(f"gpu:efficiency:ratio{{{F}}}", LEG)],
             "", "percentunit", minmax=(0, 1), noValue="No profiling data (dcgm-profiling overlay off)"), 12, 8)
    L.add(ts("Memory used, each GPU", [t(f"gpu:fb_used:bytes{{{F}}} / {M_FB_CAP}{{{F}}}", LEG)],
             unit="percentunit", minmax=(0, 1), steps=CAP_STEPS, noValue=NO_DCGM), 12, 8)
    L.add(ts("Power, each GPU", [t(f"{M_POWER}{{{F}}} / {M_POWER_LIMIT}{{{F}}}", LEG)],
             unit="percentunit", minmax=(0, None), noValue="Power limit counter not exported"), 12, 8)
    L.add(ts("Temperature, each GPU", [t(f"{M_TEMP}{{{F}}}", LEG)], unit="celsius", noValue=NO_DCGM), 24, 8)

    # NVLink5 counters of the dcgm-profiling overlay; UUID!="" drops the per-link copies (gpu_uuid, nvlink labels).
    L.row("GPU-to-GPU links (NVLink)", collapsed=True)
    nvl = f'{F}, UUID!=""'
    no_nvl = "No NVLink data (PCIe GPUs, or overlay fields off)"
    L.add(ts("Link traffic, each GPU", [
        t(f"rate(DCGM_FI_DEV_NVLINK_{field}_BYTES_TOTAL{{{nvl}}}[$__rate_interval])", f"{LEG} {name}", ref)
        for ref, field, name in (("A", "TX", "send"), ("B", "RX", "receive"))],
        "", "Bps", minmax=(0, None), noValue=no_nvl), 12, 8)
    errs = (("CRC_ERROR", "CRC errors"), ("REPLAY", "replays"), ("RECOVERY", "recovery errors"),
            ("RECOVERY_SUCCESSFUL", "successful recoveries"), ("RECOVERY_FAILED", "failed recoveries"))
    L.add(ts("Link errors, each GPU",
             [t(f"rate(DCGM_FI_DEV_NVLINK_{f}_TOTAL{{{nvl}}}[$__rate_interval])", f"{LEG} {name}", chr(65 + i))
              for i, (f, name) in enumerate(errs)],
             "", "short", minmax=(0, None), noValue=no_nvl, decimals=2), 12, 8)

    L.row("Setup check", collapsed=True)
    gpu_nodes = 'kube_node_labels{label_nvidia_com_gpu_count!=""}'
    dcgm_nodes = f'label_replace(group by (UUID, {HOST}) (gpu:busy:ratio), "node", "$1", "{HOST}", "(.*)")'
    no_gpu_nodes = "No GPU nodes labelled (kube-state-metrics)"
    L.add(table("GPU servers", [
        t(f"max by (node, label_nvidia_com_gpu_product, label_nvidia_com_gpu_count, label_nvidia_com_gpu_memory, "
          f"label_node_kubernetes_io_instance_type) ({gpu_nodes})", ref="A", instant=True, fmt="table"),
        t(f"count by (node) ({dcgm_nodes})", ref="B", instant=True, fmt="table"),
        t('sum by (node) (kube_node_status_allocatable{resource="nvidia_com_gpu"})', ref="C", instant=True, fmt="table"),
        t('max by (node) (kube_node_status_capacity{resource="cpu"})', ref="D", instant=True, fmt="table"),
        t('max by (node) (kube_node_status_capacity{resource="memory"})', ref="E", instant=True, fmt="table"),
    ], {"node": "Node", "label_node_kubernetes_io_instance_type": "Instance type",
        "label_nvidia_com_gpu_product": "GPU model (node label)", "label_nvidia_com_gpu_count": "GPU count",
        "label_nvidia_com_gpu_memory": "GPU memory (MiB)", "Value #B": "GPUs reporting DCGM",
        "Value #C": "GPUs allocatable", "Value #D": "CPU cores", "Value #E": "Memory"},
        noValue=no_gpu_nodes,
        overrides=[unit_override("Memory", "bytes"), unit_override("GPUs allocatable", "short"),
                   unit_override("CPU cores", "short"),
                   {"matcher": {"id": "byName", "options": "GPUs reporting DCGM"},
                    # red only on the empty cell; a count shows in the normal text colour
                    "properties": [{"id": "noValue", "value": "NO DCGM DATA"},
                                   {"id": "mappings", "value": [{"type": "special", "options": {
                                       "match": "null", "result": {"text": "NO DCGM DATA", "color": "red"}}}]},
                                   {"id": "thresholds", "value": {"mode": "absolute", "steps": TXT}},
                                   {"id": "custom.cellOptions", "value": {"type": "color-text"}}]}]), 24, 8)
    return dashboard("gpu-fleet", "GPU fleet",
                     "Who holds each GPU and how busy the fleet is.", L, GPU_VARS, time_from="now-6h")


# ---------- 2. GPU clients: finalized (_v1, prometheus-agg) and live attribution ----------
# Track A writes one sample per hour at HH:00:SS (SS < 60s) holding the hour that just
# ended. At an hour-aligned time T, last_over_time(x[1h] offset -59m) reads (T-1m, T+59m],
# i.e. exactly the sample stamped T:00:SS = the hour [T-1h, T). A plain lookup at T would
# miss it (the sample is newer than T and the previous one is ~1h old, past the 5m lookback).
def hour(sel):
    return f"last_over_time({sel}[1h] offset -59m)"


COMPLETE_H = f"min({hour(COMPLETE)})"
COMPLETE_CLIENT = COMPLETE + '{client=~"$client"}'
HEARTBEAT_H = f"max({hour(HEARTBEAT)})"
COVERAGE_CLIENT = COVERAGE + '{client=~"$client"}'


def fin(m, sel='client=~"$client"', v=1):
    """value of the hour ending at T, complete hours only (incomplete hours become gaps).
    v=2: the per GPU model series, each kept only where its own client and model hour is complete."""
    name = m if m in ("efficiency", "busy_hours_degraded") else m + "_hours"
    on = "client" if v == 1 else "client, modelName"
    return f"({hour(f'client:gpu_{name}_v{v}:1h{{{sel}}}')} and on({on}) ({hour(f'client:gpu_hour_complete_v{v}:1h')} == 1))"


def cost(expr):
    """expr x the price per GPU-hour; nothing (not 0) while the price is 0, so the panels say to set it."""
    return f"({expr}) * $gpu_hour_price and on () (vector($gpu_hour_price) > 0)"


def total(m, sel='client=~"$client"', by="client", v=1):
    agg = f"sum by ({by})" if by else "sum"
    return f"{agg} (sum_over_time({fin(m, sel, v)}[$__range:1h]))"


def daily(m):
    return f"sum by (client) (sum_over_time({fin(m)}[1d:1h] offset $tz))"


def missing_hours(rng):
    """hours in the range, counted from the first heartbeat Prometheus B holds (so hours before the install are not
    missing), minus hours whose heartbeat shows complete collection (same 59/60 rule as client:gpu_hour_complete_v1:1h):
    an hour with no heartbeat at all counts as missing, an idle hour does not. With no heartbeat in B at all, every
    hour of the range counts; the `or vector(0)` makes "no complete hour" count every hour as missing."""
    wall = f"count_over_time(vector(1)[{rng}:1h])"
    # 180d = Prometheus B retention: nothing older can exist.
    since_first = f"(floor((time() - min_over_time(timestamp({HEARTBEAT_H})[180d:1h])) / 3600) + 1)"
    return (f"(({since_first} < {wall}) or {wall}) - "
            f"(count_over_time(({HEARTBEAT_H} >= 59 / 60)[{rng}:1h]) or vector(0))")


GPUH = "suffix: GPU-h"
UNATT = 'client="unattributed"'
NO_FIN = "No finalized hours in this range yet"
DEGRADED_LIVE_OVR = {"matcher": {"id": "byRegexp", "options": ".*DEGRADED.*"},
                     "properties": [{"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
                                    {"id": "color", "value": {"mode": "fixed", "fixedColor": "orange"}}]}
HOURLY = {"interval": "1h", "maxDataPoints": 5000}
TZ = [("UTC-8", -8), ("UTC-7", -7), ("UTC-6", -6), ("UTC-5", -5), ("UTC-4", -4), ("UTC-3", -3), ("UTC", 0),
      ("UTC+1", 1), ("UTC+2", 2), ("UTC+3", 3), ("UTC+4", 4), ("UTC+5", 5), ("UTC+7", 7), ("UTC+8", 8),
      ("UTC+9", 9), ("UTC+10", 10)]


def tz_var():
    # bar at UTC midnight of date D must cover local day D: the 1d window must end at the
    # local midnight after D, i.e. offset = -(24 - tz) hours.
    opts = [(name, f"-{24 - h}h") for name, h in TZ]
    return {"type": "custom", "name": "tz", "label": "Day starts at (time zone)",
            "description": "Shifts daily totals so a day runs from local midnight to local midnight.",
            "query": ", ".join(f"{n} : {v}" for n, v in opts), "multi": False, "includeAll": False, "hide": 0,
            "current": {"selected": True, "text": "UTC", "value": "-24h"},
            "options": [{"selected": n == "UTC", "text": n, "value": v} for n, v in opts]}


def fixed(name, color, regex=False):
    return {"matcher": {"id": "byRegexp" if regex else "byName", "options": name},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}]}


def clients():
    L = Layout()
    unatt = total("allocated", UNATT, by=None)
    all_alloc = total("allocated", "", by=None)
    unatt_or_zero = or_zero(unatt, all_alloc)
    no_alloc = "No GPU held by these clients right now"
    no_kueue = "Kueue not installed, or no quota for these clients"

    L.row("Summary")
    L.tiles(
        stat("Reserved", all_alloc, "", GPUH, AGG, noValue=NO_FIN),
        stat("Used", f'{total("busy", "", by=None)} / {all_alloc}', "",
             "percentunit", AGG, steps=BUSY_STEPS, noValue=NO_FIN),
        stat("Wasted", total("idle", "", by=None), "", GPUH, AGG, noValue=NO_FIN),
        stat("No owner", f"{unatt_or_zero} / {all_alloc}",
             "", "percentunit", AGG,
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.05}], noValue=NO_FIN),
        # one finalized sample per hour: look back a day so a stopped series turns orange, then red.
        stat("Data age", f"time() - max(max_over_time(timestamp({HEARTBEAT})[1d:1m]))",
             "", "s", AGG,
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": 7200}, {"color": "red", "value": 10800}],
             noValue="No hour finalized in 24h", decimals=0))

    L.row("Who wastes GPUs")
    L.add(panel("bargauge", "Top 10 wasting teams",
                [t(f'topk(10, {total("idle", "")})', "{{client}}", ds=AGG, instant=True)],
                "", GPUH, AGG, {"color": BY_NAME},
                # a ranking, not a share of a limit: no unfilled track
                options={"orientation": "horizontal", "displayMode": "basic", "showUnfilled": False,
                         "valueMode": "text", "namePlacement": "left",
                         "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}},
                noValue=NO_FIN), 12, 7)
    L.add(ts("Used vs wasted per hour", [
        t(f"sum({fin('busy')})", "used", "A", AGG, interval="1h"),
        t(f"sum({fin('idle')})", "wasted", "B", AGG, interval="1h")], "", GPUH, AGG,
        overrides=[fixed("used", "green"), fixed("wasted", "orange")], noValue=NO_FIN, **HOURLY), 12, 7)
    L.add(table("GPU-hours per team", [
        t(total("allocated"), ref="A", ds=AGG, instant=True, fmt="table"),
        t(total("busy"), ref="B", ds=AGG, instant=True, fmt="table"),
        t(total("busy_hours_degraded"), ref="G", ds=AGG, instant=True, fmt="table"),
        t(total("idle"), ref="C", ds=AGG, instant=True, fmt="table"),
        t(f'{total("busy")} / {total("allocated")}', ref="D", ds=AGG, instant=True, fmt="table"),
        t(f'{total("efficiency_weighted")} / {total("efficiency_allocated")}', ref="E", ds=AGG, instant=True, fmt="table"),
        t(f"sum by (client) (count_over_time(({hour(COMPLETE_CLIENT)} == 0)[$__range:1h]))",
          ref="F", ds=AGG, instant=True, fmt="table"),
        t(f"avg by (client) (avg_over_time({hour(COVERAGE_CLIENT)}[$__range:1h]))", ref="H", ds=AGG, instant=True, fmt="table"),
    ], {"client": "Client", "Value #A": "Reserved", "Value #B": "Used", "Value #G": "Used (fallback)",
        "Value #C": "Wasted", "Value #D": "Used %", "Value #E": "Real work",
        "Value #F": "Gap hours", "Value #H": "Coverage"},
        ds=AGG, noValue=NO_FIN, cell_noValue="0", 
        overrides=[unit_override(n, GPUH) for n in ("Reserved", "Used", "Wasted", "Used (fallback)")] +
                  [unit_override(n, "percentunit") for n in ("Used %", "Real work", "Coverage")] +
                  [unit_override("Gap hours", "short")] +
                  [{"matcher": {"id": "byName", "options": "Used (fallback)"},
                    "properties": [{"id": "custom.cellOptions", "value": {"type": "color-text"}},
                                   {"id": "color", "value": {"mode": "fixed", "fixedColor": "orange"}}]}]), 24, 7)

    L.row("Right now", collapsed=True)
    L.add(ts("GPUs held vs working", [
        t('sum by (client) (client:gpu_allocated:count{client=~"$client"})', "{{client}} held", "A"),
        t('sum by (client) (client:gpu_busy:sum{client=~"$client"})', "{{client}} working", "B"),
        t('sum by (client) (client:gpu_busy_degraded:sum{client=~"$client"})',
          "{{client}} working DEGRADED (from GPU_UTIL)", "C")],
        "", "none", overrides=[DEGRADED_LIVE_OVR], noValue=no_alloc), 24, 8)
    L.add(assignment_table("Which GPUs each team holds", 'client=~"$client"', "", no_alloc), 24, 8)

    L.row("Cost", collapsed=True)
    no_price = "Set the price per GPU-hour above"
    tokens = (f"sum by (client) (sum_over_time(({hour(TOKENS + CLIENT_SEL)} and on (client) "
              f"({hour(COMPLETE)} == 1))[$__range:1h])) > 0")
    L.add(stat("Cost of idle GPUs", cost(total("idle", by=None)), "", "short", AGG, noValue=no_price,
               decimals=2), 6, 8)
    L.add(table("Cost per team", [
        t(cost(total("allocated")), ref="A", ds=AGG, instant=True, fmt="table"),
        t(cost(total("idle")), ref="B", ds=AGG, instant=True, fmt="table"),
        t(f'({cost(total("idle"))}) / ({cost(total("allocated"))})', ref="C", ds=AGG, instant=True, fmt="table"),
    ], {"client": "Client", "Value #A": "Allocated cost", "Value #B": "Idle cost", "Value #C": "Idle share"},
        ds=AGG, noValue=no_price, cell_noValue="0",
        overrides=[money("Allocated cost"), money("Idle cost"), unit_override("Idle share", "percentunit")]), 10, 8)
    L.add(table("Cost per million tokens", [
        t(f'({cost(total("allocated"))}) / ({tokens}) * 1e6', ref="A", ds=AGG, instant=True, fmt="table"),
    ], {"client": "Client", "Value": "Cost per 1M tokens"}, ds=AGG, merge=False,
        noValue=no_price + " (or no vLLM tokens)", overrides=[money("Cost per 1M tokens")]), 8, 8)

    L.row("Quota vs use (Kueue)", collapsed=True)
    csel = '{client=~"$client"}'
    L.add(stat("Quota reserved but idle", f"sum(client:kueue_gpu_reserved_not_busy:sum{csel})",
               "", "none",
               steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.5}], noValue=no_kueue), 6, 8)
    L.add(ts("Quota vs use over time", [
        t(f"sum by (client, flavor) (client:kueue_gpu_quota:sum{csel})", "{{client}} {{flavor}} quota", "A"),
        t(f"sum by (client, flavor) (client:kueue_gpu_reserved:sum{csel})", "{{client}} {{flavor}} reserved", "B"),
        t(f"sum by (client) (client:gpu_busy:sum{csel})", "{{client}} used", "C")], unit="none",
        noValue=no_kueue), 18, 8)
    L.add(ts("Jobs waiting for a GPU", [
        t(f"sum by (client, status) (client:kueue_pending_workloads:sum{csel})", "{{client}} {{status}}")],
        "", "short", noValue="Nothing pending (or Kueue not installed)"), 12, 8)
    L.add(table("Quota and use per team", [
        t(f"sum by (client) (client:kueue_gpu_quota:sum{csel})", ref="A", instant=True, fmt="table"),
        t(f"sum by (client) (client:kueue_gpu_reserved:sum{csel})", ref="B", instant=True, fmt="table"),
        t(f"sum by (client) (client:kueue_gpu_admitted:sum{csel})", ref="C", instant=True, fmt="table"),
        t(f"sum by (client) (client:gpu_allocated:count{csel})", ref="D", instant=True, fmt="table"),
        t(f"sum by (client) (client:gpu_busy:sum{csel})", ref="E", instant=True, fmt="table"),
        t(f"sum by (client) (client:kueue_pending_workloads:sum{csel})", ref="F", instant=True, fmt="table"),
        t(f"sum by (client) (client:kueue_gpu_reserved:sum{csel}) / sum by (client) (client:kueue_gpu_quota:sum{csel} > 0)",
          ref="G", instant=True, fmt="table"),
    ], {"client": "Client", "Value #A": "Quota", "Value #B": "Reserved", "Value #G": "Reserved (% of quota)",
        "Value #C": "Admitted (Kueue)",
        "Value #D": "Allocated (all pods)", "Value #E": "Busy", "Value #F": "Pending workloads"},
        noValue="No quota and no GPU pods for these clients", cell_noValue="-",
        overrides=[unit_override(n, "none") for n in ("Quota", "Reserved", "Admitted (Kueue)", "Allocated (all pods)", "Busy")]
        + [unit_override("Pending workloads", "short"), cap_override("Reserved (% of quota)")]), 12, 8)

    L.row("Tokens", collapsed=True)
    no_tokens = "No vLLM token traffic for these clients"
    tok_h = f"({hour(TOKENS + CLIENT_SEL)} and on () ({HEARTBEAT_H} >= 59 / 60))"
    L.add(ts("Text generated per second", [
        t('sum by (client, model_name, type) (client:vllm_tokens:rate5m{client=~"$client"})',
          "{{client}} {{model_name}} {{type}}")],
        "", "short", decimals=1, noValue=no_tokens), 12, 8)
    L.add(table("Tokens per team and model", [
        t(f"sum by (client, namespace, model_name, type) (sum_over_time({tok_h}[$__range:1h]))", ref="A", ds=AGG,
          instant=True, fmt="table")],
        {"client": "Client", "namespace": "Namespace", "model_name": "Model", "type": "Type", "Value": "Tokens"},
        ds=AGG, merge=False, overrides=[unit_override("Tokens", "short"), link_override(
            "Model", "/d/serving-platform/serving-platform?${__url_time_range}"
                     "&var-serving_ns=${__data.fields.namespace}&var-vllm_model=${__value.raw}")],
        noValue=no_tokens), 12, 8)

    L.row("More detail", collapsed=True)
    L.add(ts("Wasted GPU-hours per day", [t(daily("idle"), "{{client}}", ds=AGG, interval="1d")],
             "", GPUH, AGG, bars=True, noValue=NO_FIN, interval="1d", maxDataPoints=400), 16, 8)
    pie = {"pieType": "donut", "legend": {"displayMode": "table", "placement": "right", "values": ["value", "percent"]},
           "tooltip": {"mode": "multi", "sort": "desc"},
           "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}
    L.add(panel("piechart", "How owners are found",
                [t("count by (attribution_source) (namespace:client:info)", "{{attribution_source}}", instant=True)],
                "", "short", defaults={"color": BY_NAME}, overrides=[fixed("none", "orange")], options=pie,
                noValue="No namespaces found"), 8, 8)
    by_model = "client, modelName"
    L.add(table("Per team and GPU model", [
        t(total("allocated", by=by_model, v=2), ref="A", ds=AGG, instant=True, fmt="table"),
        t(total("busy", by=by_model, v=2), ref="B", ds=AGG, instant=True, fmt="table"),
        t(total("idle", by=by_model, v=2), ref="C", ds=AGG, instant=True, fmt="table"),
        t(f'{total("busy", by=by_model, v=2)} / {total("allocated", by=by_model, v=2)}', ref="D", ds=AGG, instant=True,
          fmt="table"),
        t(f"sum by ({by_model}) (count_over_time(({hour('client:gpu_hour_complete_v2:1h' + CLIENT_SEL)} == 0)[$__range:1h]))",
          ref="F", ds=AGG, instant=True, fmt="table"),
    ], {"client": "Client", "modelName": "GPU model", "Value #A": "Reserved", "Value #B": "Used", "Value #C": "Wasted",
        "Value #D": "Used %", "Value #F": "Gap hours"},
        ds=AGG, noValue="No per-model hours in this range", cell_noValue="0",
        overrides=[unit_override(n, GPUH) for n in ("Reserved", "Used", "Wasted")] +
                  [unit_override("Used %", "percentunit"), unit_override("Gap hours", "short")]),
        24, 8)
    L.add(ts("Real work per team",
             [t(f"sum by (client) {fin('efficiency_weighted')} / sum by (client) {fin('efficiency_allocated')}",
                "{{client}}", ds=AGG, interval="1h")],
             "", "percentunit", AGG, minmax=(0, 1),
             noValue="No profiling data (dcgm-profiling overlay off)", **HOURLY), 24, 8)

    L.row("Data quality", collapsed=True)
    L.add(stat("Hours with gaps", missing_hours("$__range"), "", "short", AGG, steps=GREEN_RED,
               noValue="No data from Prometheus B"), 6, 6)
    L.add(panel("state-timeline", "Which hours are complete", [t(COMPLETE_H, "finalized hour", ds=AGG, interval="1h")],
                "", None, AGG,
                {"mappings": [{"type": "value", "options": {"0": {"text": "INCOMPLETE", "color": "red"},
                                                            "1": {"text": "complete", "color": "green"}}}],
                 "color": {"mode": "thresholds"},
                 "thresholds": {"mode": "absolute", "steps": [{"color": "red", "value": None}, {"color": "green", "value": 1}]}},
                options={"showValue": "never", "mergeValues": True, "legend": {"showLegend": False},
                         "tooltip": {"mode": "multi", "sort": "desc"}},
                noValue=NO_FIN, decimals=0, **HOURLY), 18, 6)

    # refresh 2: the clients listed are those with finalized hours in the selected range
    variables = [qvar("client", "Client", "label_values(client:gpu_allocated_hours_v1:1h, client)", ds=AGG,
                      all_value=".*", refresh=2), tz_var(),
                 textvar("gpu_hour_price", "Price per GPU-hour (0 = hide costs)", "0", "Used by the Cost row; 0 hides the costs.")]
    return dashboard("gpu-clients", "GPU clients",
                     "GPU-hours each team reserved, used and wasted.",
                     L, variables, time_from="now-30d", timezone="utc", refresh="15m")


# ---------- 3. Serving and platform ----------
# vLLM names checked on a live vLLM v0.35.0 pod (aid-demo, 2026-12-14) and in fixtures/vllm.prom.
VSEL = 'namespace=~"$serving_ns", model_name=~"$vllm_model", pod=~"$vllm_pod"'
# llm-d scheduler (EPP) names checked on OpenShift AI 3.5.6 (llm-d-router v0.10.0, aid-llmd, 2026-12-14) and in
# fixtures/llm-d.prom. The llm-d vLLM engine is in the vLLM panels above (same vllm: names, llm-d scrape job).
LSEL = 'namespace=~"$llmd_ns"'
OPS_NS = "$gpu_operator_ns|$nfd_ns|$rhoai_operator_ns|$rhoai_apps_ns|${llmd_ns:pipe}"
# Component readiness tiles were dropped: "What exactly is down" lists every not-ready component pod, and the
# "OpenShift AI parts not ready" table covers the OpenShift AI operator, KServe and llm-d (DSC and Ready conditions).
# Loki: label names and tenants are variables; node journal lines have an empty namespace label.
NODE_LOGS = '{${log_type_label}="${infra_log_type}", ${ns_label}="", ${host_label}=~`${node:regex}`}'
# Namespace names only, no wildcards: the LokiStack gateway answers 400 to a wildcard namespace matcher in the
# application tenant for a non-admin token.
OPS_SEL = ('${ns_label}!="", '
           '${ns_label}=~`${gpu_operator_ns}|${nfd_ns}|${rhoai_operator_ns}|${rhoai_apps_ns}|${serving_ns:pipe}|${llmd_ns:pipe}`')
OPS_LOGS = {"app": '{${log_type_label}="${app_log_type}", ' + OPS_SEL + "}",
            "infra": '{${log_type_label}="${infra_log_type}", ' + OPS_SEL + "}"}
SEVERITY = " |~ `(?i)(${severity:pipe})`"
# \bXid\b: case-insensitive "Xid" alone matched "sandboxID" in every CRI-O journal line on the sandbox.
# SXid: NVSwitch errors (HGX), logged by the nvidia-nvswitch driver.
KERNEL_TYPES = [("NVRM", "NVRM"), ("Xid / SXid", r"\bXid\b|SXid|nvidia-nvswitch.*error"),
                ("fallen off the bus", "fallen off the bus"),
                ("ECC / uncorrectable", r"\bECC\b|uncorrectable"),
                ("PCIe / AER", "AER:|PCIe Bus Error|pcieport.*error"),
                ("thermal / power throttling", "clock throttled|temperature above threshold|thermal event|power limit notification"),
                ("out of memory", "out of memory|oom-kill|invoked oom-killer"),
                ("disk / filesystem", r"I/O error|EXT4-fs error|XFS \(.*\):.*(error|corrupt)|blk_update_request")]
KERNEL_RE = "|".join(p for _, p in KERNEL_TYPES)
XID = {13: "Graphics engine exception", 31: "GPU memory page fault", 32: "Invalid or corrupted push buffer stream",
       43: "GPU stopped processing (often an application fault)", 45: "Preemptive cleanup after earlier errors",
       48: "Double-bit ECC error", 61: "Internal micro-controller breakpoint or warning",
       62: "Internal micro-controller halt", 63: "ECC page retirement or row remapping event",
       64: "ECC page retirement or row remapping failure", 74: "NVLink error", 79: "GPU has fallen off the bus",
       92: "High single-bit ECC error rate", 94: "Contained ECC error", 95: "Uncontained ECC error",
       108: "Ignored by NVIDIA (not fatal)", 109: "Context switch timeout (read with 154)",
       119: "GSP RPC timeout", 120: "GSP error", 137: "NVLink privilege error (illegal peer access)",
       **{c: "NVLink5 error" for c in range(144, 151)},
       147: "Ignored by NVIDIA (not fatal)", 154: "GPU recovery action changed", 155: "Hardware or driver error"}
XID_OVR = {"matcher": {"id": "byName", "options": "xid"},
           "properties": [{"id": "mappings", "value": [{"type": "value", "options": {
               str(k): {"text": f"{k}: {v}"} for k, v in XID.items()}}]}]}
NO_LOGS = {"noValue": "NO LOGS FOUND", "mappings": [{"type": "value", "options": {"0": {"text": "NO LOGS FOUND", "color": "red"}}}]}
BARS = {"custom": {"drawStyle": "bars", "fillOpacity": 60}, "color": BY_NAME}


def quantiles(metric, by, sel, qs=(0.5, 0.95, 0.99)):
    return [t(f"histogram_quantile({q}, sum by (le, {by}) (rate({metric}_bucket{{{sel}}}[$__rate_interval])))",
              f"p{int(q * 100)} {{{{{by}}}}}", chr(65 + i)) for i, q in enumerate(qs)]


def count_lines(sel, rng, by=None, filt=""):
    agg = f"sum by ({by})" if by else "sum"
    return f"{agg} (count_over_time({sel}{filt} [{rng}]))"


def rhoai_maas(L):
    """OpenShift AI suite readiness and Models-as-a-Service traffic (rules/rhoai.rules.yaml, job maas-limitador)."""
    no_maas = "MaaS not detected (no Limitador or MaaS gateway metrics)"
    L.row("OpenShift AI and MaaS", collapsed=True)
    L.add(table("OpenShift AI parts not ready", [t("rhoai_object:ready:bool == 0", ref="A", instant=True, fmt="table")],
                {"kind": "Kind", "client": "User", "namespace": "Namespace", "name": "Name", "reason": "Reason"},
                noValue="All ready (or OpenShift AI not detected)", cell_noValue="-"), 24, 6)
    L.add(ts("MaaS requests, rate-limited, errors", [
        t("sum(maas_gateway:requests:rate5m)", "requests", "A"),
        t("sum(maas_limit:limited:rate5m)", "rate-limited (429)", "B"),
        t('sum(maas_gateway:requests:rate5m{code_class="5xx"})', "server errors (5xx)", "C")],
        unit="reqps", overrides=[fixed("rate-limited.*", "orange", regex=True), fixed("server errors.*", "red", regex=True)],
        noValue=no_maas), 12, 8)
    mlim = '{job="maas-limitador"}'
    L.add(table("Top MaaS users and subscriptions", [
        t(f"topk(20, sum by (subscription, user) (increase(authorized_hits_total{mlim}[$__range])))",
          ref="A", instant=True, fmt="table"),
        t(f"sum by (subscription, user) (increase(authorized_calls_total{mlim}[$__range]))", ref="B", instant=True, fmt="table")],
        {"subscription": "Subscription", "user": "User", "Value #A": "Tokens", "Value #B": "Requests"},
        noValue=no_maas, cell_noValue="-",
        overrides=[unit_override("Tokens", "short"), unit_override("Requests", "short")]), 12, 8)


def with_node(expr):
    """Per-pod series plus the node the pod runs on (kube-state-metrics); without it the series stay, nodeless.
    Assumes the Kubernetes node name equals the DCGM hostname (docs/operations.md)."""
    return (f"{expr} * on (namespace, pod) group_left (node) group by (namespace, pod, node) (kube_pod_info{{node!=\"\"}})"
            f" or on (namespace, pod) {expr}")


NODE_LINK = [{"title": "GPUs on node ${__field.labels.node}",
              "url": "/d/gpu-fleet/gpu-fleet?${__url_time_range}&var-node=${__field.labels.node}"}]


def serving_platform():
    L = Layout()
    no_vllm = "No vLLM pods in the selected namespaces"
    no_req = "No requests in this time range"
    no_llmd = "llm-d not installed (no scheduler metrics)"
    ops_ready = f'pod:status_ready:bool{{namespace=~"{OPS_NS}"}}'
    L.row("Overview")
    L.tiles(
        stat("Requests per second", f"sum(rate(vllm:request_success_total{{{VSEL}}}[$__rate_interval]))",
             "", "reqps",
             noValue=no_vllm, spark=True),
        stat("Time to first word", "histogram_quantile(0.95, sum by (le) "
             f"(rate(vllm:time_to_first_token_seconds_bucket{{{VSEL}}}[$__rate_interval])))",
             "", "s", noValue=no_req, spark=True),
        stat("Requests waiting", f"sum(vllm:num_requests_waiting{{{VSEL}}})",
             "", "short", noValue=no_vllm, spark=True),
        stat("Model memory, fullest pod", f"max(vllm:kv_cache_usage_perc{{{VSEL}}})",
             "", "percentunit", steps=CAP_STEPS,
             noValue=no_vllm, spark=True))

    L.row("Usage per model")
    by_model = "sum by (namespace, model_name)"
    gen = f"{by_model} (increase(vllm:generation_tokens_total{{{VSEL}}}[$__range]))"
    usage = table("Usage per model in the time range", [
        t(f"{by_model} (increase(vllm:request_success_total{{{VSEL}}}[$__range]))", ref="A", instant=True, fmt="table"),
        t(f"{by_model} (increase(vllm:prompt_tokens_total{{{VSEL}}}[$__range]))", ref="B", instant=True, fmt="table"),
        t(gen, ref="C", instant=True, fmt="table"),
        t(f"{gen} / ignoring (namespace, model_name) group_left () sum({gen})", ref="D", instant=True, fmt="table")],
        {"namespace": "Namespace", "model_name": "Model", "Value #A": "Requests", "Value #B": "Prompt tokens",
         "Value #C": "Generated tokens", "Value #D": "Share of generated"},
        overrides=[unit_override("Requests", "short"), unit_override("Prompt tokens", "short"),
                   unit_override("Generated tokens", "short"), unit_override("Share of generated", "percentunit")],
        noValue=no_req)
    usage["options"]["sortBy"] = [{"displayName": "Generated tokens", "desc": True}]
    L.add(usage, 12, 8)
    gw, gsel = "sum by (requested_model)", '{requested_model!=""}'
    gw_usage = table("Gateway usage per model in the time range", [
        t(f"{gw} (increase(litellm_proxy_total_requests_metric_total{gsel}[$__range])) > 0", ref="A", instant=True, fmt="table"),
        t(f"{gw} (increase(litellm_total_tokens_metric_total{gsel}[$__range]))", ref="B", instant=True, fmt="table"),
        t(f"{gw} (increase(litellm_spend_metric_total{gsel}[$__range]))", ref="C", instant=True, fmt="table"),
        t(f"count by (requested_model) (sum by (requested_model, api_key_alias) (increase(litellm_proxy_total_requests_metric_total{gsel}[$__range])) > 0)",
          ref="D", instant=True, fmt="table")],
        {"requested_model": "LiteLLM model", "Value #A": "Requests", "Value #B": "Tokens", "Value #C": "Spend",
         "Value #D": "Keys using it"},
        overrides=[unit_override("Requests", "short"), unit_override("Tokens", "short"), money("Spend"),
                   unit_override("Keys using it", "short")],
        noValue="LiteLLM not detected")
    gw_usage["options"]["sortBy"] = [{"displayName": "Requests", "desc": True}]
    L.add(gw_usage, 12, 8)
    L.add(ts("Tokens per second, per model", [
        t(f"sum by (model_name) (rate(vllm:prompt_tokens_total{{{VSEL}}}[$__rate_interval]))", "{{model_name}} prompt", "A"),
        t(f"sum by (model_name) (rate(vllm:generation_tokens_total{{{VSEL}}}[$__rate_interval]))", "{{model_name}} generated", "B")],
        unit="short", noValue=no_vllm), 12, 8)
    L.add(ts("Requests per second, per model", [
        t(f"sum by (model_name) (rate(vllm:request_success_total{{{VSEL}}}[$__rate_interval]))", "{{model_name}}")],
        unit="reqps", noValue=no_vllm), 12, 8)

    L.row("Trends")
    L.add(ts("Answers by outcome", [
        t(f"sum by (model_name, finished_reason) (rate(vllm:request_success_total{{{VSEL}}}[$__rate_interval]))",
          "{{model_name}} {{finished_reason}}")],
        "", "reqps",
        overrides=[fixed(".*(repetition|length)", "orange", regex=True), fixed(".*(abort|error)", "red", regex=True)],
        noValue=no_vllm), 12, 8)
    L.add(ts("Time to first word, per model", quantiles("vllm:time_to_first_token_seconds", "model_name", VSEL),
             unit="s", noValue=no_req), 12, 8)

    L.row("Request path: who, model, GPU")
    ns = 'namespace=~"$serving_ns"'
    def by_isvc(agg, expr):
        return f"{agg} by (namespace, isvc, client) ({expr} * on (namespace, pod) group_left (isvc, client) pod:isvc:info)"
    gw_share = (f"clamp_max(sum by (namespace, isvc) (gateway_key_isvc:requests:rate5m{{{ns}}}) / on (namespace, isvc) "
                f"sum by (namespace, isvc) (isvc:requests:rate5m{{{ns}}} > 0), 1)")
    servers = table("Model servers: load and GPUs", [
        t(f"isvc:requests:rate5m{{{ns}}}", ref="A", instant=True, fmt="table"),
        t(f"isvc:requests:rate5m{{{ns}}} * 0 + on (namespace, isvc) group_left () {gw_share} "
          f"or isvc:requests:rate5m{{{ns}}} * 0", ref="B", instant=True, fmt="table"),
        t(by_isvc("sum", f"vllm:num_requests_waiting{{{ns}}}"), ref="C", instant=True, fmt="table"),
        t(by_isvc("max", f"vllm:kv_cache_usage_perc{{{ns}}}"), ref="D", instant=True, fmt="table"),
        t("histogram_quantile(0.95, " + by_isvc("sum", f"rate(vllm:time_to_first_token_seconds_bucket{{{ns}}}[5m])")
          .replace("by (namespace, isvc, client)", "by (namespace, isvc, client, le)", 1) + ")", ref="E", instant=True, fmt="table"),
        t(f"isvc:gpus:sum{{{ns}}}", ref="F", instant=True, fmt="table"),
        t(f"isvc:gpu_busy:avg{{{ns}}}", ref="G", instant=True, fmt="table")],
        {"namespace": "Namespace", "isvc": "Model server", "client": "Team", "Value #A": "Requests/s",
         "Value #B": "Via LiteLLM", "Value #C": "Waiting", "Value #D": "Memory, fullest pod", "Value #E": "First word p95",
         "Value #F": "GPUs", "Value #G": "GPUs busy"},
        overrides=[unit_override("Requests/s", "reqps"), unit_override("Via LiteLLM", "percentunit"),
                   unit_override("Waiting", "short"), unit_override("Memory, fullest pod", "percentunit"),
                   unit_override("First word p95", "s"), unit_override("GPUs", "short"),
                   unit_override("GPUs busy", "percentunit")],
        noValue="No KServe or llm-d vLLM model servers (pods named <name>-predictor-... or <name>-kserve-...)")
    servers["options"]["sortBy"] = [{"displayName": "Requests/s", "desc": True}]
    L.add(servers, 24, 7)
    keys_by_model = table("Who drives each model", [
        t(f"gateway_key_isvc:requests:rate5m{{{ns}}}", ref="A", instant=True, fmt="table"),
        # clamp: LiteLLM and vLLM counters drift apart after a restart, never show over 100%
        t(f"clamp_max(gateway_key_isvc:requests:rate5m{{{ns}}} / on (namespace, isvc) group_left () "
          f"sum by (namespace, isvc) (isvc:requests:rate5m{{{ns}}} > 0), 1)", ref="B", instant=True, fmt="table"),
        t(f"gateway_key_isvc:gpus:share{{{ns}}}", ref="C", instant=True, fmt="table")],
        {"api_key_alias": "Key", "team_alias": "LiteLLM team", "isvc": "Model server", "namespace": "Namespace",
         "Value #A": "Requests/s", "Value #B": "Share of the server", "Value #C": "GPUs held for it"},
        overrides=[unit_override("Requests/s", "reqps"), unit_override("Share of the server", "percentunit"),
                   unit_override("GPUs held for it", "short")],
        noValue="No LiteLLM traffic to KServe model servers in the last 5 minutes")
    keys_by_model["options"]["sortBy"] = [{"displayName": "GPUs held for it", "desc": True}]
    L.add(keys_by_model, 24, 7)
    L.add(ts("LiteLLM vs direct traffic", [
        t(f"sum by (namespace, isvc) (isvc:requests:rate5m{{{ns}}})", "{{isvc}} all", "A"),
        t(f"sum by (namespace, isvc) (gateway_key_isvc:requests:rate5m{{{ns}}})", "{{isvc}} via LiteLLM", "B")],
        unit="reqps", noValue=no_vllm), 12, 8)
    L.add(ts("GPUs held per key", [
        t(f"sum by (api_key_alias) (gateway_key_isvc:gpus:share{{{ns}}})", "{{api_key_alias}}")],
        unit="short", decimals=2, noValue="No LiteLLM traffic to KServe model servers"), 12, 8)

    L.row("Platform health", collapsed=True)
    L.add(table("What exactly is down", [
        t("up == 0", ref="A", instant=True, fmt="table"),
        t(f"{ops_ready} == 0", ref="B", instant=True, fmt="table")],
        {"job": "Job", "instance": "Instance", "namespace": "Namespace", "pod": "Pod"},
        merge=False,
        noValue="All targets up, all component pods ready"), 24, 7)
    L.add(table("Pods that keep restarting", [
        t(f'sum by (namespace, pod) (increase(kube_pod_container_status_restarts_total{{namespace=~"{OPS_NS}"}}[$__range])) > 0',
          ref="A", instant=True, fmt="table")], {"namespace": "Namespace", "pod": "Pod", "Value": "Restarts"},
        merge=False,
        overrides=[unit_override("Restarts", "short")], noValue="No restarts in this time range"), 24, 7)

    L.row("vLLM diagnostics", collapsed=True)
    L.add(ts("Running vs waiting", [
        t(f"sum by (model_name) (vllm:num_requests_running{{{VSEL}}})", "{{model_name}} running", "A"),
        t(f"sum by (model_name) (vllm:num_requests_waiting{{{VSEL}}})", "{{model_name}} waiting", "B")],
        unit="short", noValue=no_vllm), 12, 8)
    L.add(ts("Total time per answer", quantiles("vllm:e2e_request_latency_seconds", "model_name", VSEL), unit="s",
             noValue=no_req), 12, 8)
    L.add(ts("Text produced per second", [
        t(f"sum by (model_name) (rate(vllm:prompt_tokens_total{{{VSEL}}}[$__rate_interval]))", "{{model_name}} prompt", "A"),
        t(f"sum by (model_name) (rate(vllm:generation_tokens_total{{{VSEL}}}[$__rate_interval]))",
          "{{model_name}} generation", "B")], unit="short", decimals=1, noValue=no_vllm), 12, 8)
    L.add(ts("Model memory per pod",
             [t(with_node(f"max by (namespace, pod) (vllm:kv_cache_usage_perc{{{VSEL}}})"), "{{pod}} ({{node}})")],
             unit="percentunit", minmax=(0, 1), steps=CAP_STEPS, noValue=no_vllm, links=NODE_LINK), 12, 8)
    L.add(ts("Time waiting in line", quantiles("vllm:request_queue_time_seconds", "model_name", VSEL),
             unit="s", noValue=no_req), 12, 8)
    L.add(ts("Requests bumped for memory", [
        t(with_node(f"sum by (namespace, pod) (rate(vllm:num_preemptions_total{{{VSEL}}}[$__rate_interval]))"),
          "{{pod}} ({{node}})")],
        "", "short", decimals=2, noValue=no_vllm, links=NODE_LINK), 12, 8)
    L.add(ts("Time between words",
             quantiles("vllm:inter_token_latency_seconds", "model_name", VSEL), unit="s", noValue=no_req), 12, 8)
    L.add(ts("Requests waiting per pod",
             [t(with_node(f"sum by (namespace, pod) (vllm:num_requests_waiting{{{VSEL}}})"), "{{pod}} ({{node}})")],
             unit="short", noValue=no_vllm, links=NODE_LINK), 12, 8)

    def mean(m, legend, ref, by="model_name", sel=VSEL):
        return t(f"sum by ({by}) (rate({m}_sum{{{sel}}}[$__rate_interval])) / "
                 f"sum by ({by}) (rate({m}_count{{{sel}}}[$__rate_interval]))", legend, ref)
    L.add(ts("Prompt reuse", [
        t(f"sum by (model_name) (rate(vllm:prefix_cache_hits_total{{{VSEL}}}[$__rate_interval])) / "
          f"sum by (model_name) (rate(vllm:prefix_cache_queries_total{{{VSEL}}}[$__rate_interval]))", "{{model_name}}")],
        unit="percentunit", minmax=(0, 1), noValue=no_req), 8, 8)
    L.add(ts("Where the time goes", [
        mean("vllm:request_queue_time_seconds", "{{model_name}} waiting", "A"),
        mean("vllm:request_prefill_time_seconds", "{{model_name}} reading prompt", "B"),
        mean("vllm:request_decode_time_seconds", "{{model_name}} writing answer", "C")], unit="s", noValue=no_req), 8, 8)
    L.add(ts("Tokens per request", [
        mean("vllm:request_prompt_tokens", "{{model_name}} prompt", "A"),
        mean("vllm:request_generation_tokens", "{{model_name}} answer", "B")], unit="short", decimals=0,
        noValue=no_req), 8, 8)

    L.row("llm-d router", collapsed=True)
    L.add(stat("Model servers behind the router", f"sum(llm_d_epp_ready_endpoints{{{LSEL}}})", "", "short", noValue=no_llmd), 6, 8)
    L.add(ts("Router traffic and rejections", [
        t(f"sum by (target_model_name) (rate(llm_d_epp_request_total{{{LSEL}}}[$__rate_interval]))", "{{target_model_name}}", "A"),
        t(f"sum by (error_code) (rate(llm_d_epp_request_error_total{{{LSEL}}}[$__rate_interval]))", "error {{error_code}}", "B")],
        "", "reqps", overrides=[fixed("error.*", "red", regex=True)], noValue=no_llmd), 9, 8)
    L.add(ts("Router delay",
             quantiles("llm_d_epp_request_duration_seconds", "target_model_name", LSEL), "", "s",
             noValue=no_llmd), 9, 8)

    L.row("Gateway (LiteLLM)", collapsed=True)
    no_litellm = "LiteLLM not detected"
    keys = table("Gateway users", [
        t("gateway_key:requests:rate5m > 0", ref="A", instant=True, fmt="table"),
        t("gateway_key:tokens:rate5m and gateway_key:requests:rate5m > 0", ref="B", instant=True, fmt="table"),
        t("gateway_key:errors:ratio_rate5m and gateway_key:requests:rate5m > 0", ref="C", instant=True, fmt="table"),
        t("gateway_key:rate_limited:ratio_rate5m and gateway_key:requests:rate5m > 0", ref="D", instant=True, fmt="table"),
        t("gateway_key:spend:increase1h and gateway_key:requests:rate5m > 0", ref="E", instant=True, fmt="table")],
        {"api_key_alias": "Key", "team_alias": "Team", "user": "User", "Value #A": "Requests/s", "Value #B": "Tokens/s",
         "Value #C": "Errors", "Value #D": "Refused (429)", "Value #E": "Spend (1h)"},
        overrides=[unit_override("Requests/s", "reqps"), unit_override("Tokens/s", "short"),
                   unit_override("Errors", "percentunit"), unit_override("Refused (429)", "percentunit"),
                   money("Spend (1h)")], noValue=no_litellm)
    keys["options"]["sortBy"] = [{"displayName": "Requests/s", "desc": True}]
    L.add(keys, 24, 8)
    req = "litellm_proxy_total_requests_metric_total"
    L.add(ts("Gateway requests", [
        t(f'sum(rate({req}{{status_code=~"2.."}}[$__rate_interval]))', "served", "A"),
        t(f'sum(rate({req}{{status_code=~"429|422"}}[$__rate_interval]))', "refused (limit or budget)", "B"),
        t(f'sum(rate({req}{{status_code=~"4..", status_code!~"429|422"}}[$__rate_interval]))', "client mistakes (4xx)", "D"),
        t(f'sum(rate({req}{{status_code=~"5.."}}[$__rate_interval]))', "failed (5xx)", "C")],
        unit="reqps", overrides=[fixed("refused.*", "orange", regex=True), fixed("client.*", "yellow", regex=True),
                                 fixed("failed.*", "red", regex=True)],
        noValue=no_litellm), 12, 8)
    L.add(ts("Gateway backend failures and fallbacks", [
        t("sum by (litellm_model_name, api_base) (rate(litellm_deployment_failure_responses_total[$__rate_interval]))",
          "{{api_base}} failed", "A"),
        t("sum by (requested_model, fallback_model) (rate(litellm_deployment_successful_fallbacks_total[$__rate_interval]))",
          "{{requested_model}} -> {{fallback_model}}", "B"),
        t("sum by (requested_model, fallback_model) (rate(litellm_deployment_failed_fallbacks_total[$__rate_interval]))",
          "{{requested_model}} -> {{fallback_model}} failed too", "C")],
        "", "reqps", overrides=[fixed(".*failed.*", "red", regex=True)],
        noValue=no_litellm), 12, 8)
    L.add(ts("Gateway backends down", [
        t("max by (litellm_model_name, api_base) (litellm_deployment_state)", "{{litellm_model_name}} {{api_base}}")],
        unit="short", minmax=(0, 2), steps=[{"color": "green", "value": None}, {"color": "orange", "value": 1},
                                            {"color": "red", "value": 2}], noValue=no_litellm), 12, 8)
    L.add(ts("Gateway time vs model time", [
        mean("litellm_request_total_latency_metric", "{{model_group}} total", "A", "model_group", ""),
        mean("litellm_llm_api_latency_metric", "{{model_group}} model", "B", "model_group", "")],
        unit="s", noValue=no_litellm), 12, 8)

    def budgets(title, by, name, left, cap):
        capped = f"max by ({by}) ({cap}) > 0"
        used = f"1 - min by ({by}) ({left}) / ({capped})"
        b = table(title, [t(capped, ref="A", instant=True, fmt="table"),
                          t(f"clamp_min(min by ({by}) ({left}), 0) and on ({by}) ({capped})", ref="B", instant=True, fmt="table"),
                          t(used, ref="C", instant=True, fmt="table")],
                  {by: name, "Value #A": "Budget", "Value #B": "Left", "Value #C": "Used"},
                  overrides=[money("Budget"), money("Left"), unit_override("Used", "percentunit")],
                  noValue="No LiteLLM budgets set")
        b["options"]["sortBy"] = [{"displayName": "Used", "desc": True}]
        return b
    L.add(budgets("Team budgets", "team_alias", "Team", "litellm_remaining_team_budget_metric",
                  "litellm_team_max_budget_metric"), 12, 8)
    L.add(budgets("Key budgets", "api_key_alias", "Key", "litellm_remaining_api_key_budget_metric",
                  "litellm_api_key_max_budget_metric"), 12, 8)
    who = "api_key_alias, team_alias, user"
    active = f"sum by ({who}) (increase({req}[$__range])) > 0"
    users = table("Gateway users in the time range", [
        t(active, ref="A", instant=True, fmt="table"),
        t(f"sum by ({who}) (increase(litellm_total_tokens_metric_total[$__range])) and ({active})", ref="B", instant=True, fmt="table"),
        t(f"sum by ({who}) (increase(litellm_spend_metric_total[$__range])) and ({active})", ref="C", instant=True, fmt="table"),
        t(f'sum by ({who}) (increase({req}{{status_code=~"429|422"}}[$__range])) and ({active})', ref="D", instant=True, fmt="table")],
        {"api_key_alias": "Key", "team_alias": "Team", "user": "User", "Value #A": "Requests", "Value #B": "Tokens",
         "Value #C": "Spend", "Value #D": "Refused"},
        overrides=[unit_override("Requests", "short"), unit_override("Tokens", "short"), money("Spend"),
                   unit_override("Refused", "short")], noValue=no_litellm, cell_noValue="0")
    users["options"]["sortBy"] = [{"displayName": "Tokens", "desc": True}]
    L.add(users, 24, 8)
    L.add(ts("Spend per team", [
        t("sum by (team_alias) (increase(litellm_spend_metric_total[1h]))", "{{team_alias}}", interval="1h")],
        unit="short", decimals=2, bars=True, noValue=no_litellm), 24, 8)
    L.row("Llama Stack and Guardrails", collapsed=True)
    L.add(table("Llama Stack and Guardrails status", [
        t("llamastack:distribution_phase:info", ref="A", instant=True, fmt="table"),
        t("guardrails:orchestrator_phase:info", ref="B", instant=True, fmt="table")],
        {"client": "Client", "namespace": "Namespace", "name": "Name", "phase": "Phase"},
        merge=False, noValue="Llama Stack not detected / Guardrails not detected"), 24, 7)
    rhoai_maas(L)

    L.row("GPU and system errors (logs)", collapsed=True)
    log_legend = legend(calcs=("sum", "max"), sort_by="Total")
    L.add(panel("timeseries", "Node errors by kind",
                [lt(count_lines(NODE_LOGS, "$__interval", filt=f" |~ `(?i)({p})`"), chr(65 + i), legend=name)
                 for i, (name, p) in enumerate(KERNEL_TYPES)],
                "",
                "short", LOKI_INFRA, BARS, options=log_legend, noValue="No error lines (or no node logs)"), 24, 8)
    L.add(panel("table", "Latest GPU and kernel errors", [lt(
        f"{NODE_LOGS} |~ `(?i)({KERNEL_RE})` | regexp `Xid \\(PCI:[^)]+\\): (?P<xid>\\d+)` "
        "| regexp `(?P<pci_dom>[0-9a-fA-F]{4}):(?P<pci_bus>[0-9a-fA-F]{2}):(?P<pci_dev>[0-9a-fA-F]{2})` "
        '| label_format pci_bus_id="{{if .pci_bus}}0000{{.pci_dom}}:{{upper .pci_bus}}:{{upper .pci_dev}}.0{{end}}"')],
        "", None, LOKI_INFRA, {}, [XID_OVR, {"matcher": {"id": "byName", "options": "pci_bus_id"}, "properties": [
            {"id": "links", "value": [{"title": "Show this GPU (to be verified)",
                                       "url": "/d/serving-platform?${__url_time_range}&${node:queryparam}&var-pci_bus_id=${__value.raw}"}]}]}],
        options={"showHeader": True, "cellHeight": "sm"}, noValue="No kernel error lines in this time range",
        transformations=[{"id": "extractFields", "options": {"source": "labels", "replace": False}},
                         {"id": "organize", "options": {"excludeByName": {
                             "labels": True, "id": True, "tsNs": True, "labelTypes": True,
                             "pci_dom": True, "pci_bus": True, "pci_dev": True}}},
                         {"id": "sortBy", "options": {"sort": [{"field": "Time", "desc": True}]}}]), 24, 8)
    L.add(panel("logs", "Operator warnings and errors", [
        lt(OPS_LOGS["app"] + SEVERITY, "A", LOKI_APP), lt(OPS_LOGS["infra"] + SEVERITY, "B", LOKI_INFRA)],
        "", None, MIXED,
        options={"showTime": True, "sortOrder": "Descending", "wrapLogMessage": True, "enableLogDetails": True},
        noValue="No operator lines with these severity words"), 24, 10)
    L.add(table("GPU address lookup", [
        t(f'max by ({HOST}, gpu, UUID, modelName, pci_bus_id) ({M_UTIL}{{{HOST}=~"$node", pci_bus_id=~"(?i)$pci_bus_id"}})',
          instant=True, fmt="table")], {HOST: "Node", "gpu": "GPU", "UUID": "UUID", "modelName": "Model", "pci_bus_id": "pci_bus_id"},
        merge=False, noValue="No DCGM data for these nodes", widths={"UUID": 330}), 24, 7)

    loki_var = {"type": "datasource", "query": "loki", "regex": "", "current": {"text": "loki", "value": "loki"},
                "description": "Loki data source for this tenant. With LokiStack each tenant is its own data source path."}
    sev = ["error", "fatal", "panic", "warn"]
    variables = [
        # all_value None: these two reach the Loki namespace matcher, where a wildcard gets a 400 (OPS_SEL)
        qvar("serving_ns", "Namespace", "label_values(vllm:num_requests_running, namespace)", all_value=None),
        qvar("vllm_model", "Model", 'label_values(vllm:num_requests_running{namespace=~"$serving_ns"}, model_name)'),
        qvar("vllm_pod", "Pod",
             'label_values(vllm:num_requests_running{namespace=~"$serving_ns", model_name=~"$vllm_model"}, pod)'),
        qvar("llmd_ns", "llm-d namespace", "label_values(llm_d_epp_ready_endpoints, namespace)", all_value=None),
        nsvar("gpu_operator_ns", "GPU Operator namespace",
              "nvidia-(dcgm-exporter|device-plugin-daemonset|operator-validator)-.*", "nvidia-gpu-operator"),
        nsvar("nfd_ns", "NFD namespace",
              "nfd-(master|worker|controller-manager)-.*|.*node-feature-discovery-(master|worker)-.*", "openshift-nfd"),
        nsvar("rhoai_operator_ns", "OpenShift AI operator namespace",
              "rhods-operator-.*|opendatahub-operator-controller-manager-.*", "redhat-ods-operator"),
        nsvar("rhoai_apps_ns", "OpenShift AI applications namespace", "kserve-controller-manager-.*",
              "redhat-ods-applications"),
        qvar("node", "Node", f"label_values({M_UTIL}, {HOST})"),
        dict(loki_var, name="loki_infra", label="Loki tenant: infrastructure"),
        dict(loki_var, name="loki_app", label="Loki tenant: application",
             current={"text": "loki-application", "value": "loki-application"}),
        textvar("log_type_label", "LogQL label: log type", "log_type"),
        textvar("infra_log_type", "log type value: infrastructure", "infrastructure"),
        textvar("app_log_type", "log type value: application", "application"),
        textvar("host_label", "LogQL label: node", "kubernetes_host"),
        textvar("ns_label", "LogQL label: namespace", "kubernetes_namespace_name"),
        textvar("pod_label", "LogQL label: pod", "kubernetes_pod_name"),
        {"type": "custom", "name": "severity", "label": "Log severity", "query": ",".join(sev), "multi": True,
         "includeAll": False, "current": {"text": sev[:3], "value": sev[:3]},
         "options": [{"text": s, "value": s, "selected": s != "warn"} for s in sev]},
        textvar("pci_bus_id", "GPU PCI address (regex)", ".*"),
    ]
    # Install-time settings, not filters: hidden from the bar (still set by URL var-<name>= or Dashboard settings > Variables).
    for v in variables:
        if v["type"] in ("textbox", "datasource") or v["name"] == "llmd_ns":
            v["hide"] = 2
    return dashboard("serving-platform", "Serving and platform",
                     "Model serving health, platform status and GPU error logs.",
                     # 6h, not 24h: the kernel-error LogQL queries time out on the LokiStack gateway over 24h
                     L, variables, time_from="now-6h")


# ---------- 4. Start here: one tile per alert layer and every firing alert, root causes first ----------
# One line per tile: title, alert `layer` regex, key number (name, query, unit, text when empty), link (dashboard uid,
# panel title or None). A new layer (gateway, MaaS) is one more line here and one in layer:rank:info.
START_LAYERS = [
    ("Hardware", "hardware", "GPUs reporting", "count(group by (UUID) (gpu:busy:ratio))", "short", "No DCGM data",
     ("gpu-fleet", None)),
    ("Platform", "platform", "GPU nodes in maintenance",
     or_zero("count(node:gpu_maintenance_active:info)", 'count(kube_node_labels{label_nvidia_com_gpu_count!=""})'),
     "short", "No GPU nodes labelled", ("serving-platform", "What exactly is down")),
    ("GPU workloads", "workload", "GPUs reserved", or_zero("sum(gpu:allocated:share)", "count(gpu:busy:ratio)"), "none",
     "No DCGM data", ("gpu-fleet", "Who is using which GPU")),
    ("Scheduling", "scheduling", "Unschedulable GPU pods",
     or_zero("count(group by (namespace, pod) (kube_pod_status_unschedulable == 1) and on (namespace, pod) "
             'kube_pod_container_resource_requests{resource="nvidia_com_gpu"} > 0)', "count(kube_pod_info)"),
     "short", "No kube-state-metrics data", ("gpu-clients", "Quota and use per team")),
    ("Serving", "serving", "Requests per second", "sum(rate(vllm:request_success_total[5m]))", "reqps", "No vLLM pods",
     ("serving-platform", None)),
    ("Clients and cost", "accounting", "Reserved GPUs idle",
     or_zero("sum((1 - gpu:busy:ratio) * ignoring (degraded, client, workload_type) gpu:allocated:share)",
             "count(gpu:busy:ratio)"), "none", "No DCGM data", ("gpu-clients", "GPU-hours per team")),
    ("Monitoring", "monitoring", "Targets down", or_zero("count(up == 0)", "count(up)"), "short",
     "Prometheus A not answering", ("serving-platform", "What exactly is down")),
]
STATUS = {"0": {"text": "OK", "color": "green"}, "1": {"text": "Warning", "color": "orange"},
          "2": {"text": "Critical", "color": "red"}}
# 0 = critical, 1 = warning, 2 = info, per firing alert (severity none, the watchdog, is left out)
ALERT_SEV = ('(ALERTS{alertstate="firing", severity="critical"} * 0) or (ALERTS{alertstate="firing", severity="warning"} * 0 + 1)'
             ' or (ALERTS{alertstate="firing", severity="info"} * 0 + 2)')


@functools.lru_cache(maxsize=None)
def built_dashboard(uid):
    return BUILDERS[uid]()


def layer_link(uid, title):
    """URL of a dashboard, opened on one panel when that panel sits in an open row (a collapsed row has no top id)."""
    dash = built_dashboard(uid)
    every = [q["title"] for p in dash["panels"] for q in [p] + p.get("panels", [])]
    assert title is None or title in every, f"no panel {title!r} on {uid}"
    top = {p["title"]: p["id"] for p in dash["panels"] if p["type"] != "row"}
    return f"/d/{uid}/{uid}?${{__url_time_range}}" + (f"&viewPanel={top[title]}" if title in top else "")


def start_here():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rules", "dashboard.rules.yaml")
    ranked = re.findall(r'"layer", "(\w+)"', open(path).read())
    for layer in ranked:  # every layer of layer:rank:info has exactly one tile
        assert sum(bool(re.fullmatch(r, layer)) for _, r, *_ in START_LAYERS) == 1, f"layer {layer}: not one tile"
    L = Layout()
    status_ovr = {"matcher": {"id": "byName", "options": "Status"}, "properties": [
        {"id": "mappings", "value": [{"type": "value", "options": STATUS}]}, {"id": "decimals", "value": 0},
        {"id": "thresholds", "value": {"mode": "absolute", "steps": [{"color": "green", "value": None},
                                                                     {"color": "orange", "value": 1},
                                                                     {"color": "red", "value": 2}]}}]}
    tile_h = 3
    for title, regex, key, query, unit, empty, (uid, target) in START_LAYERS:
        firing = f'ALERTS{{alertstate="firing", layer=~"{regex}", severity="%s"}}'
        PANEL_HELP[title] = f"Alert status and one key number ({key}); click to open {built_dashboard(uid)['title']}."
        L.id += 1
        L.panels.append(dict(panel(
            "stat", title, [t(f"max(2 * {firing % 'critical'} or {firing % 'warning'}) or vector(0)", "Status", "A",
                              instant=True),
                            t(query, key, "B", instant=True)],
            unit=unit, noValue=empty, links=[{"title": f"Open {built_dashboard(uid)['title']}", "url": layer_link(uid, target)}],
            defaults={"thresholds": {"mode": "absolute", "steps": TXT}, "color": {"mode": "thresholds"}},
            # fixed sizes: auto-size shrinks the status text in tiles whose key-number name is long
            overrides=[status_ovr], options={**stat_options("value_and_name"), "text": {"titleSize": 14, "valueSize": 28}}),
            id=L.id, gridPos={"h": tile_h, "w": 8, "x": 0, "y": tile_h * (L.id - 1)}))
    order = f"({ALERT_SEV}) + on (layer) group_left () (10 * layer:rank:info) or ({ALERT_SEV}) + 90"
    # model: vLLM alerts say model_name, GPU owner alerts say model; one column
    model = 'label_replace({}, "model_name", "$1", "model", "(.+)")'
    alerts = table("Firing alerts", [
        t(model.format(order), ref="A", instant=True, fmt="table"),
        # Prometheus B has no layer:rank:info: its alerts (missing finalized hour, heartbeat) sort last
        t(model.format(f"({ALERT_SEV}) + 90"), ref="B", ds=AGG, instant=True, fmt="table")],
        {"layer": "Layer", "alertname": "Alert", "severity": "Severity", "node": "Node", "UUID": "GPU",
         "namespace": "Namespace", "pod": "Pod", "client": "Client", "model_name": "Model"},
        ds=MIXED, noValue="No alert firing", cell_noValue="",
        overrides=[{"matcher": {"id": "byName", "options": "Severity"}, "properties": [
            {"id": "mappings", "value": [{"type": "value", "options": {
                "critical": {"color": "red"}, "warning": {"color": "orange"}, "info": {"color": "blue"}}}]},
            {"id": "custom.cellOptions", "value": {"type": "color-text"}}]}],
        widths={"UUID": 330, "alertname": 220})
    # order = 10 x layer rank + severity, whatever the value columns are called (Value, Value #A, Value #B)
    after_merge = [x["id"] for x in alerts["transformations"]].index("merge") + 1
    alerts["transformations"][after_merge:after_merge] = [
        {"id": "calculateField", "options": {"mode": "reduceRow", "reduce": {"reducer": "max"}, "alias": "Order"}},
        {"id": "sortBy", "options": {"sort": [{"field": "Order", "desc": False}]}}]
    L.id += 1
    alerts.update(id=L.id, gridPos={"h": tile_h * len(START_LAYERS), "w": 16, "x": 8, "y": 0})
    L.panels.append(alerts)
    L.y = tile_h * len(START_LAYERS)  # placed by hand (tiles left, table right): no open line for full() to check
    return dashboard("start-here", "Start here",
                     "One tile per layer and every firing alert; click a tile to drill in.", L, [], time_from="now-6h")


BUILDERS = {"start-here": start_here, "gpu-fleet": fleet, "gpu-clients": clients, "serving-platform": serving_platform}

if __name__ == "__main__":
    out = sys.argv[1]
    names = sys.argv[2:] or list(BUILDERS)
    built = {name: BUILDERS[name]() for name in names}  # build all first: a failure writes nothing
    if names == list(BUILDERS):
        unused = set(PANEL_HELP) - _HELP_USED
        assert not unused, f"PANEL_HELP entries for no panel: {sorted(unused)}"
    for name, dash in built.items():
        with open(os.path.join(out, name + ".json"), "w") as fh:
            json.dump(dash, fh, indent=2)
            fh.write("\n")
