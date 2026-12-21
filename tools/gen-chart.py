#!/usr/bin/env python3
"""Writes the Helm chart's generated files from the kustomize renders, so kustomize stays the source of truth:
  charts/ai-infra-dashboard/{values.yaml, images.txt, templates/manifests.yaml, templates/_data.tpl}
  examples/airgap/imageset-config.yaml
Renders the openshift and kubernetes overlays, each with and without the agg-backup overlay, wraps every object in
the condition under which it appears, and replaces the install parameters (images, sizes, Loki, ...) with values.
Hand-written chart files: Chart.yaml, templates/_helpers.tpl, templates/secrets.yaml, templates/NOTES.txt,
templates/namespace.yaml, templates/scc.yaml,
templates/openshift-alertmanager.yaml.
tests/check-chart.sh checks that `helm template` with the default values equals the kustomize render.
Usage: gen-chart.py                      write the files above
       gen-chart.py --render P [backup]  print the kustomize render the chart is compared with (P: openshift|kubernetes)
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHART = os.path.join(ROOT, "charts", "ai-infra-dashboard")
NS = "ai-infra-monitoring"
PLATFORMS = ("openshift", "kubernetes")
COMBOS = [(p, b) for p in PLATFORMS for b in (False, True)]
# Same patch as install.sh: the ose-cli image runs as root, and no SCC picks a UID on Kubernetes.
K8S_BACKUP_PATCH = """patches:
  - target: {kind: CronJob, name: prometheus-agg-backup}
    patch: '[{"op": "add", "path": "/spec/jobTemplate/spec/template/spec/securityContext", "value": {"runAsUser": 65534, "runAsGroup": 65534}}]'
"""
# Last path element of an image repository -> key under .Values.images.
IMAGE_KEYS = {"grafana": "grafana", "prometheus": "prometheus", "kube-state-metrics": "kubeStateMetrics",
              "ose-oauth-proxy-rhel9": "oauthProxy", "ose-cli-rhel9": "cli"}
HASHED = re.compile(r"^(.+)-([a-z0-9]{10})$")  # kustomize configMapGenerator name suffix


def kustomize(path):
    return subprocess.run(["kubectl", "kustomize", "--load-restrictor=LoadRestrictionsNone", path],
                          check=True, capture_output=True, text=True).stdout


def render(platform, backup):
    if not backup:
        return kustomize(os.path.join(ROOT, "manifests", "overlays", platform))
    with tempfile.TemporaryDirectory() as tmp:  # kustomize refuses absolute resource paths
        rel = lambda o: os.path.relpath(os.path.join(ROOT, "manifests", "overlays", o), os.path.realpath(tmp))
        with open(os.path.join(tmp, "kustomization.yaml"), "w") as f:
            f.write(f"resources: [{rel(platform)}, {rel('agg-backup')}]\n")
            if platform == "kubernetes":
                f.write(K8S_BACKUP_PATCH)
        return kustomize(os.path.realpath(tmp))


def docs(text):
    """(kind, name, text) of each document; ConfigMap names without the hash suffix."""
    out = []
    for d in text.split("\n---\n"):
        d = d.strip("\n") + "\n"
        kind = re.search(r"^kind: (\S+)$", d, re.M).group(1)
        name = re.search(r"^metadata:\n(?:  .*\n)*?  name: (\S+)$", d, re.M).group(1)
        if kind == "ConfigMap" and HASHED.match(name):
            name = HASHED.match(name).group(1)
        out.append((kind, name, d))
    return out


def condition(combos):
    if set(combos) == set(COMBOS):
        return None
    plats = {p for p, _ in combos}
    backs = {b for _, b in combos}
    full = {(p, b) for p in plats for b in backs} == set(combos)
    if not full:
        raise SystemExit(f"gen-chart: unsupported object presence {sorted(combos)}")
    parts = []
    if len(plats) == 1:
        parts.append(f'(eq (include "aid.platform" $) "{plats.pop()}")')
    if len(backs) == 1:
        parts.append("$.Values.backup.enabled" if backs.pop() else "(not $.Values.backup.enabled)")
    return parts[0] if len(parts) == 1 else "and " + " ".join(parts)


def sub(text, old, new, count=1, regex=False):
    """Replace exactly `count` matches, else fail: a changed manifest must not silently lose a value."""
    out, n = (re.subn(old, new, text, flags=re.M) if regex else (text.replace(old, new), text.count(old)))
    if n != count:
        raise SystemExit(f"gen-chart: expected {count} match(es) of {old!r}, found {n}")
    return out


def image_ref(ref):
    m = re.fullmatch(r"(?P<repo>[^@]+?)(?::(?P<tag>[^:/@]+))?@(?P<digest>sha256:[0-9a-f]{64})", ref)
    if not m:
        raise SystemExit(f"gen-chart: image {ref} is not pinned by digest")
    key = IMAGE_KEYS.get(m["repo"].rsplit("/", 1)[-1])
    if not key:
        raise SystemExit(f"gen-chart: no values key for image {ref}; add it to IMAGE_KEYS and values.yaml")
    return key, m["repo"], m["tag"] or "", m["digest"]


def kueue_block(text):
    """Wrap the kueue scrape job (comment above it to the end of prometheus.yml) in kueue.enabled.
    Inline actions, no whitespace trimming: the blank line above the job is part of the block scalar."""
    lines = text.split("\n")
    start = next(i for i, l in enumerate(lines) if l.strip() == "- job_name: kueue")
    while lines[start - 1].strip().startswith("#"):
        start -= 1
    end = next(i for i in range(start, len(lines)) if lines[i] and not lines[i].startswith("    "))
    while not lines[end - 1].strip():
        end -= 1
    lines[start] = "{{ if $.Values.kueue.enabled }}" + lines[start]
    lines[end - 1] += "{{ end }}"
    return "\n".join(lines)


def template(kind, name, d, images):
    """Kustomize output -> (template text, the same text without the values substitutions)."""
    d = d.replace("{{", '{{ "{{" }}')  # rule annotations and dashboard legends are literal text
    plain = d
    d = d.replace(NS, "{{ $.Release.Namespace }}")
    for ref in sorted(set(re.findall(r"^\s*(?:- )?image: (\S+)$", d, re.M))):
        key, repo, tag, digest = image_ref(ref)
        images[key] = (repo, tag, digest)
        ist = {"oauthProxy": ' "oauth-proxy:v4.4"', "cli": ' "cli:latest"'}.get(key, "")  # openshift/ image stream tag
        d = d.replace(f"image: {ref}", f'image: {{{{ include "aid.image" (list $ $.Values.images.{key}{ist}) }}}}')
    d = re.sub(r"^( +)serviceAccountName: \S+\n", lambda m: m.group(0) + (
        "{{- with $.Values.imagePullSecrets }}\n"
        f"{m.group(1)}imagePullSecrets:\n"
        f"{{{{- toYaml . | nindent {len(m.group(1)) + 2} }}}}\n"
        "{{- end }}\n"), d, flags=re.M)
    v = "$.Values."
    if kind == "ConfigMap" and name == "params":
        for key, val in [("RETENTION_RAW", "prometheusRaw.retention"), ("RETENTION_AGG", "prometheusAgg.retention"),
                         ("STORAGE_RAW", "prometheusRaw.size"), ("STORAGE_AGG", "prometheusAgg.size"),
                         ("LOKI_URL", "loki.url"), ("LOKI_TENANT", "loki.tenant"),
                         ("LOKI_APP_URL", "loki.appUrl"), ("LOKI_APP_TENANT", "loki.appTenant")]:
            d = sub(d, rf"^  {key}: .*$", f"  {key}: {{{{ {v}{val} }}}}", regex=True)
        d = sub(d, r"^  STORAGE_CLASS: .*$", '  STORAGE_CLASS: {{ $.Values.storageClass | default "\\"\\"" }}', regex=True)
    if kind == "StatefulSet":
        size = {"prometheus-raw": "prometheusRaw.size", "prometheus-agg": "prometheusAgg.size"}[name]
        d = sub(d, r"^          storage: \S+$", f"          storage: {{{{ {v}{size} }}}}", regex=True)
        d = sub(d, r"^      storageClassName: \S+\n",
                "{{- with $.Values.storageClass }}\n      storageClassName: {{ . }}\n{{- end }}\n", regex=True)
    if kind == "ConfigMap" and name in ("prometheus-raw-config", "prometheus-agg-config"):
        # alertmanager: HOST:PORT entries go to the static target list, "openshift" adds the built-in Alertmanager
        # entry (the snippet install.sh inserts too).
        with open(os.path.join(ROOT, "manifests", "overlays", "openshift-alertmanager", "alerting.yml")) as f:
            ocp = "".join("    " + l for l in f)
        tls = ("        # https Alertmanagers (--alertmanager https://...), verified with the system CAs.\n"
               "        - scheme: https\n          static_configs:\n            - targets: [{{ . }}]\n")
        d = sub(d, "- targets: []\n", '- targets: [{{ include "aid.amTargets" $ }}]\n'
                f'{{{{- with include "aid.amTlsTargets" $ }}}}\n{tls}{{{{- end }}}}\n'
                f'{{{{- if include "aid.amOpenShift" $ }}}}\n{ocp}{{{{- end }}}}\n')
        # remoteWrite.raw adds to A's list (after the write to B); remoteWrite.agg is B's own list.
        block = ("{{- with $.Values.remoteWrite.raw }}{{ toYaml . | nindent 6 }}{{- end }}" if name == "prometheus-raw-config"
                 else "{{- with $.Values.remoteWrite.agg }}\n\n    remote_write:{{ toYaml . | nindent 6 }}{{- end }}")
        d = sub(d, "\n\n    scrape_configs:", f"\n{block}\n\n    scrape_configs:")
    if kind == "StatefulSet":  # Secrets for remoteWrite credentials, in both Prometheus servers
        d = sub(d, "        - mountPath: /etc/prometheus/rules\n          name: rules\n",
                "        - mountPath: /etc/prometheus/rules\n          name: rules\n"
                "{{- range $.Values.remoteWrite.secrets }}\n        - mountPath: /etc/prometheus/remote-write/{{ . }}\n"
                "          name: rw-{{ . }}\n          readOnly: true\n{{- end }}\n")
        d = sub(d, "      volumes:\n", "      volumes:\n{{- range $.Values.remoteWrite.secrets }}\n"
                "      - name: rw-{{ . }}\n        secret:\n          secretName: {{ . }}\n{{- end }}\n")
        # alertmanager: openshift, as manifests/overlays/openshift-alertmanager/statefulset-patch.yaml
        d = sub(d, "        - mountPath: /etc/prometheus/rules\n          name: rules\n",
                "        - mountPath: /etc/prometheus/rules\n          name: rules\n"
                '{{- if include "aid.amOpenShift" $ }}\n        - mountPath: /var/run/secrets/openshift-alertmanager\n'
                "          name: openshift-alertmanager\n          readOnly: true\n{{- end }}\n")
        d = sub(d, "      volumes:\n", '      volumes:\n{{- if include "aid.amOpenShift" $ }}\n'
                "      - name: openshift-alertmanager\n        projected:\n          sources:\n"
                "          - serviceAccountToken: {path: token, expirationSeconds: 3600}\n"
                "          - configMap: {name: openshift-service-ca.crt, items: [{key: service-ca.crt, path: service-ca.crt}]}\n"
                "{{- end }}\n")
    if kind == "ConfigMap" and name == "grafana-provisioning":  # data source for the first HOST:PORT of alertmanager
        uid = "alertmanager-external" if "uid: openshift-monitoring" in d else "alertmanager"
        d = sub(d, "      # PARAM external Alertmanager: install.sh --alertmanager HOST:PORT (Helm: alertmanager) adds it here.\n",
                "      # PARAM external Alertmanager: install.sh --alertmanager HOST:PORT (Helm: alertmanager) adds it here.\n"
                '{{- with include "aid.amDsUrl" $ }}\n'
                f"      - name: {uid}\n        uid: {uid}\n        type: alertmanager\n        access: proxy\n"
                "        url: {{ . }}\n        editable: false\n        jsonData:\n"
                "          implementation: prometheus\n          handleGrafanaManagedAlerts: false\n{{- end }}\n")
    if kind == "ConfigMap" and name == "prometheus-raw-config":
        d = sub(d, "names: [nvidia-gpu-operator]", "names: [{{ $.Values.gpuOperatorNamespace }}]")
        d = sub(d, "names: [openshift-kueue-operator]", "names: [{{ $.Values.kueue.namespace }}]")
        d = sub(d, "names: [litellm]", "names: [{{ $.Values.litellm.namespace }}]")
        d = sub(d, "names: [openshift-ingress]", 'names: [{{ include "aid.maasGateway" $ | splitList "/" | first }}]')
        d = sub(d, "gateway-name=maas-default-gateway", 'gateway-name={{ include "aid.maasGateway" $ | splitList "/" | last }}')
        d = kueue_block(d)
    if kind == "ConfigMap" and name == "ksm-crs":
        d = sub(d, r"(group: kueue\.x-k8s\.io, version: )v1beta\d", r"\1{{ $.Values.kueue.apiVersion }}", regex=True)
    if kind == "ConfigMap" and name == "agg-backup-params":
        d = sub(d, r"^  SNAPSHOT_CLASS: .*$", '  SNAPSHOT_CLASS: {{ required "backup.snapshotClass is required with '
                'backup.enabled (kubectl get volumesnapshotclass)" $.Values.backup.snapshotClass }}', regex=True)
    if "name: grafana-admin\n" in d:
        d = sub(d, "name: grafana-admin\n", 'name: {{ $.Values.grafana.adminSecret | default "grafana-admin" }}\n')
    return d, plain


def configmap_data(d):
    """Split a ConfigMap document into (before, data block, after)."""
    m = re.search(r"^data:\n((?:.*\n)*?)(?=^kind: ConfigMap$)", d, re.M)  # kustomize sorts: data, kind
    return d[:m.start(1)], m.group(1), d[m.end(1):]


def ingress():
    """overlays/kubernetes/ingress.yaml with the host from values (install.sh --ingress-host does the same)."""
    with open(os.path.join(ROOT, "manifests", "overlays", "kubernetes", "ingress.yaml")) as f:
        body = "".join(l for l in f if not l.startswith("#"))
    body = sub(body, "grafana.example.com", "{{ $.Values.ingress.host }}", count=2)
    return sub(body, NS, "{{ $.Release.Namespace }}")


def generate():
    renders = {c: docs(render(*c)) for c in COMBOS}
    objects = {}  # (kind, name) -> {text: [combos]}
    for c, ds in renders.items():
        for kind, name, d in ds:
            if kind == "Namespace":
                continue  # Helm: the release namespace (helm install --create-namespace)
            objects.setdefault((kind, name), {}).setdefault(d, []).append(c)

    images, chunks, defines, renames = {}, [], [], {}
    for (kind, name), variants in sorted(objects.items()):
        for d, combos in variants.items():
            text, plain = template(kind, name, d, images)
            full = re.search(r"^  name: (\S+)$", d, re.M).group(1) if kind == "ConfigMap" else ""
            if full and full != name and configmap_data(text)[1] != configmap_data(plain)[1]:
                # The name suffix is the hash of the rendered data, as with kustomize: a changed value renames the
                # ConfigMap and rolls the pods that use it.
                if full in renames:
                    raise SystemExit(f"gen-chart: ConfigMap {full} has two templated variants")
                before, data, after = configmap_data(text)
                ident = f"aid.data.{name}"  # per platform variant when both are templated (grafana-provisioning)
                ident += "".join(f"-{p}" for p in sorted({c[0] for c in combos})) if len(variants) > 1 else ""
                defines.append(f'{{{{- define "{ident}" }}}}\n{data.rstrip(chr(10))}\n{{{{- end }}}}\n')
                renames[full] = f'{name}-{{{{ include "{ident}" $ | sha256sum | trunc 10 }}}}'
                text = f'{before.rstrip(chr(10))}{{{{ include "{ident}" $ }}}}\n{after}'
            if full and full != name:
                # Helm deletes a ConfigMap the new revision no longer has, but a pod of the old ReplicaSet or
                # StatefulSet revision that restarts mid-rollout (or helm rollback) still mounts it: keep the old ones.
                text = sub(text, "metadata:\n", "metadata:\n  annotations:\n    helm.sh/resource-policy: keep\n")
            chunks.append((condition(combos), kind, name, text))

    out = ["# Generated by tools/gen-chart.py from the kustomize manifests; do not edit (make chart).\n"]
    for cond, kind, name, text in chunks:
        for full, expr in renames.items():
            text = re.sub(rf"\b{re.escape(full)}\b", expr, text)
        out.append(f"---\n{text}" if cond is None else f"{{{{- if {cond} }}}}\n---\n{text}{{{{- end }}}}\n")
    out.append('{{- if and (eq (include "aid.platform" $) "kubernetes") $.Values.ingress.host }}\n---\n'
               + ingress() + "{{- end }}\n")

    os.makedirs(os.path.join(CHART, "templates"), exist_ok=True)
    write(os.path.join(CHART, "templates", "manifests.yaml"), "".join(out))
    write(os.path.join(CHART, "templates", "_data.tpl"),
          "{{/* Generated by tools/gen-chart.py: ConfigMap data that depends on values (name suffix = hash). */}}\n"
          + "".join(defines))
    if set(images) != set(IMAGE_KEYS.values()):
        raise SystemExit(f"gen-chart: images found {sorted(images)}, expected {sorted(IMAGE_KEYS.values())}")
    refs = sorted(f"{r}:{t}@{dg}" if t else f"{r}@{dg}" for r, t, dg in images.values())
    write(os.path.join(CHART, "images.txt"), "\n".join(refs) + "\n")
    write(os.path.join(ROOT, "examples", "airgap", "imageset-config.yaml"), IMAGESET.format(
        images="".join(f"    - name: {r}@{dg}\n" for r, _, dg in sorted(images.values()))))
    write(os.path.join(CHART, "values.yaml"), values(renders, images))


def values(renders, images):
    params = next(d for k, n, d in renders[("openshift", False)] if k == "ConfigMap" and n == "params")
    p = dict(re.findall(r"^  (\w+): (.*)$", params, re.M))
    img = "".join(f'  {k}: {{repository: {r}, tag: "{t}", digest: "{dg}"}}\n'
                  for k, (r, t, dg) in sorted(images.items()))
    return VALUES.format(images=img, **p)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


IMAGESET = """# Generated by tools/gen-chart.py (make chart): every image of the chart and of install.sh, pinned by digest.
# oc-mirror v2, connected side:  oc-mirror -c imageset-config.yaml file://./mirror-out --v2
# closed side:                   oc-mirror -c imageset-config.yaml --from file://./mirror-out docker://REGISTRY --v2
# registry.redhat.io needs your Red Hat pull secret on the connected side. See docs/install.md, "Air-gapped".
kind: ImageSetConfiguration
apiVersion: mirror.openshift.io/v2alpha1
mirror:
  additionalImages:
{images}"""

VALUES = """# Generated by tools/gen-chart.py (make chart) from manifests/: change defaults there, not here.

# openshift (oauth-proxy sign-in, Route) or kubernetes (Grafana admin login, optional Ingress). global.platform,
# when set (the ai-platform umbrella chart), wins.
platform: openshift

global:
  # Registry host[/path] that replaces the registry of every image, tags and digests kept (e.g. mirror.local:5000).
  imageRegistry: ""

# Create the release namespace with these labels. false: helm install --create-namespace (do not use both).
namespace: {{create: false, labels: {{}}}}

# The five images, pinned by digest: keep the digest so a mirrored install runs exactly the tested image.
images:
{images}
# openshift: take oauth-proxy and oc from the cluster's release image streams (openshift/oauth-proxy:v4.4, cli:latest),
# so they match the OpenShift version and are already mirrored with the release; false = the pinned images above.
releaseImages: true
# Pull secrets added to every pod, e.g. [{{name: mirror-pull}}].
imagePullSecrets: []

# Storage class of both Prometheus volumes; empty = the cluster default. Volume claims are immutable after install.
storageClass: ""
# Prometheus A (raw data, all rules): retention and volume size.
prometheusRaw: {{retention: {RETENTION_RAW}, size: {STORAGE_RAW}}}
# Prometheus B (finalized hourly GPU-hours per client): retention and volume size.
prometheusAgg: {{retention: {RETENTION_AGG}, size: {STORAGE_AGG}}}

# Namespace of the GPU Operator's dcgm-exporter (OpenShift: nvidia-gpu-operator; upstream: usually gpu-operator).
gpuOperatorNamespace: nvidia-gpu-operator
# Namespace of the LiteLLM gateway to scrape (optional; no pod there = no target). Its API key goes in Secret
# litellm-metrics-token in the release namespace (docs/operations.md, "LiteLLM gateway").
litellm: {{namespace: litellm}}
# MaaS gateway as namespace/name; empty = detect at install (maas-default-gateway, else a Gateway named *maas*).
maas: {{gateway: ""}}
# Alertmanagers of Prometheus A and B, comma-separated. Empty = on OpenShift the built-in alertmanager-main, on
# Kubernetes none; "none" = rules run, alerts go nowhere. Others: openshift, HOST (port 9093), HOST:PORT,
# NAMESPACE/SERVICE[:PORT] or http://HOST[:PORT]. Grafana gets a data source for the first one that is not openshift.
alertmanager: ""

# Read-only Loki data sources (LokiStack gateway URLs and tenants); the token comes from service account loki-reader.
loki:
  url: {LOKI_URL}
  tenant: {LOKI_TENANT}
  appUrl: {LOKI_APP_URL}
  appTenant: {LOKI_APP_TENANT}

# Kueue quota metrics: scrape the Kueue controller in `namespace`; `apiVersion` of kueue.x-k8s.io LocalQueue.
kueue: {{enabled: true, namespace: openshift-kueue-operator, apiVersion: v1beta2}}

# kubernetes only: Grafana Ingress host (TLS secret grafana-ingress-tls); empty = no Ingress, use port-forward.
ingress: {{host: ""}}

grafana:
  # kubernetes only: Secret (key password) holding the Grafana admin password; empty = generate Secret grafana-admin.
  adminSecret: ""

backup:
  # Daily CSI VolumeSnapshot of Prometheus B's volume (keeps 14), the only copy of the GPU-hour history.
  enabled: false
  # VolumeSnapshotClass of Prometheus B's storage (kubectl get volumesnapshotclass); required when enabled.
  snapshotClass: ""

# Extra remote_write targets in Prometheus' own format (url, basic_auth, authorization, tls_config,
# write_relabel_configs, queue_config). agg: Prometheus B, the finalized hourly GPU-hours per client (small, kept long);
# raw: Prometheus A, every series it keeps (large). secrets: Secrets mounted in both at
# /etc/prometheus/remote-write/<name>/, e.g. basic_auth.password_file: /etc/prometheus/remote-write/rw-creds/password.
remoteWrite: {{agg: [], raw: [], secrets: []}}

openshift:
  # A restricted SCC of the chart's own, usable by every service account of the release namespace. Not needed when
  # the cluster's restricted-v2 SCC is available (the default): every pod already runs under it.
  scc: {{create: false}}
"""

if __name__ == "__main__":
    if sys.argv[1:2] == ["--render"]:
        sys.stdout.write(render(sys.argv[2], sys.argv[3:4] == ["backup"]))
    elif len(sys.argv) == 1:
        generate()
    else:
        sys.exit(__doc__)
