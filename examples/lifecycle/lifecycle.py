#!/usr/bin/env python3
"""Sandbox lifecycle simulator: team work comes and goes in team-nlp and team-search.

Every minute, per person: maybe submit a Kueue batch Job (CPU; rarely 1 GPU; sometimes one that fails), and turn
their notebook Deployment on or off after random busy/idle stretches. Finished Jobs clean themselves up
(ttlSecondsAfterFinished). Talks to the Kubernetes API with its own service account token, stdlib only.
Self-test, no network: python3 lifecycle.py --self-test
"""
import json
import os
import random
import ssl
import sys
import time
import urllib.error
import urllib.request

PEOPLE = {"alice": "team-nlp", "carol": "team-nlp", "bob": "team-search", "dave": "team-search"}
IMAGE = os.environ.get("IMAGE", "registry.access.redhat.com/ubi9/python-312:latest")
SA = "/var/run/secrets/kubernetes.io/serviceaccount"
API = "https://kubernetes.default.svc"
# Per person, chance per minute: CPU job, GPU job; job length range in seconds.
PROFILE = {
    "alice": dict(cpu=0.15, gpu=0.01, secs=(120, 600)),
    "carol": dict(cpu=0.30, gpu=0.0, secs=(60, 300)),
    "bob": dict(cpu=0.10, gpu=0.01, secs=(300, 900)),
    "dave": dict(cpu=0.25, gpu=0.0, secs=(30, 180)),
}
FAIL_CHANCE = 0.1
SECURITY = {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}, "runAsNonRoot": True,
            "seccompProfile": {"type": "RuntimeDefault"}}


def plan_minute(person, notebook, rng, now):
    """One minute of one person -> (actions, new notebook state). Pure: no network.

    notebook = {"on": bool, "until": epoch seconds}. Actions: ("job", spec dict) or ("notebook", replicas).
    """
    p, actions = PROFILE[person], []
    if rng.random() < p["cpu"]:
        actions.append(("job", {"gpu": 0, "secs": rng.randint(*p["secs"]), "fail": rng.random() < FAIL_CHANCE,
                                "cpu": rng.choice(["250m", "500m", "1"])}))
    if rng.random() < p["gpu"]:
        actions.append(("job", {"gpu": 1, "secs": rng.randint(300, 900), "fail": False, "cpu": "500m"}))
    if now >= notebook["until"]:
        on = not notebook["on"]
        # Busy 20-90 min, then idle 10-60 min.
        notebook = {"on": on, "until": now + 60 * (rng.randint(20, 90) if on else rng.randint(10, 60))}
        actions.append(("notebook", 1 if on else 0))
    return actions, notebook


def job_manifest(person, ns, spec, rng):
    script = f"import time,sys; t=time.time()\nwhile time.time()-t<{spec['secs']}: sum(range(10000))\n" \
             f"sys.exit({1 if spec['fail'] else 0})"
    res = {"cpu": spec["cpu"], "memory": "256Mi"}
    limits = {"memory": "256Mi"}
    if spec["gpu"]:
        res["nvidia.com/gpu"] = limits["nvidia.com/gpu"] = str(spec["gpu"])
    kind = "gpu-train" if spec["gpu"] else rng.choice(["etl", "eval", "embed", "batch-infer"])
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"generateName": f"{person}-{kind}-", "namespace": ns,
                     "labels": {"kueue.x-k8s.io/queue-name": "default", "app.kubernetes.io/part-of": "lifecycle-sim",
                                "owner": person}},
        "spec": {"backoffLimit": 0, "ttlSecondsAfterFinished": 600, "activeDeadlineSeconds": spec["secs"] + 900,
                 "template": {"metadata": {"labels": {"owner": person, "app.kubernetes.io/part-of": "lifecycle-sim"}},
                              "spec": {"restartPolicy": "Never", "serviceAccountName": person,
                                       "containers": [{"name": "work", "image": IMAGE,
                                                       "command": ["python3", "-c", script],
                                                       "resources": {"requests": res, "limits": limits},
                                                       "securityContext": SECURITY}]}}},
    }


def notebook_manifest(person, ns):
    labels = {"app": f"nb-{person}", "owner": person, "app.kubernetes.io/part-of": "lifecycle-sim"}
    return {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": f"nb-{person}", "namespace": ns, "labels": labels},
        "spec": {"replicas": 0, "selector": {"matchLabels": {"app": f"nb-{person}"}},
                 "template": {"metadata": {"labels": labels},
                              "spec": {"serviceAccountName": person,
                                       "containers": [{"name": "notebook", "image": IMAGE, "command": ["sleep", "infinity"],
                                                       "resources": {"requests": {"cpu": "50m", "memory": "64Mi"},
                                                                     "limits": {"memory": "128Mi"}},
                                                       "securityContext": SECURITY}]}}},
    }


class Kube:
    def __init__(self):
        self.token = open(f"{SA}/token").read().strip()
        self.ctx = ssl.create_default_context(cafile=f"{SA}/ca.crt")

    def call(self, method, path, body=None, ctype="application/json"):
        req = urllib.request.Request(API + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type": ctype})
        with urllib.request.urlopen(req, context=self.ctx, timeout=20) as r:
            return json.load(r)


def run():
    kube, rng = Kube(), random.Random()
    for person, ns in PEOPLE.items():  # notebooks exist from the start, scaled to 0
        try:
            kube.call("POST", f"/apis/apps/v1/namespaces/{ns}/deployments", notebook_manifest(person, ns))
        except urllib.error.HTTPError as e:
            if e.code != 409:
                print(f"notebook {person}: HTTP {e.code}", flush=True)
    notebooks = {p: {"on": False, "until": 0} for p in PEOPLE}
    while True:
        started = time.time()
        for person, ns in PEOPLE.items():
            actions, notebooks[person] = plan_minute(person, notebooks[person], rng, started)
            for kind, arg in actions:
                try:
                    if kind == "job":
                        kube.call("POST", f"/apis/batch/v1/namespaces/{ns}/jobs", job_manifest(person, ns, arg, rng))
                        print(f"{person}: job gpu={arg['gpu']} {arg['secs']}s fail={arg['fail']}", flush=True)
                    else:
                        kube.call("PATCH", f"/apis/apps/v1/namespaces/{ns}/deployments/nb-{person}/scale",
                                  {"spec": {"replicas": arg}}, "application/merge-patch+json")
                        print(f"{person}: notebook -> {arg}", flush=True)
                except (urllib.error.URLError, OSError) as e:
                    print(f"{person}: {kind} failed: {getattr(e, 'code', '')} {e}", flush=True)
        time.sleep(max(0, 60 - (time.time() - started)))


def self_test():
    rng = random.Random(7)
    nb, jobs, gpu, fails, flips = {"on": False, "until": 0}, 0, 0, 0, []
    for minute in range(24 * 60):
        actions, nb = plan_minute("alice", nb, rng, minute * 60)
        for kind, arg in actions:
            if kind == "job":
                jobs += 1
                gpu += arg["gpu"]
                fails += arg["fail"]
                lo, hi = PROFILE["alice"]["secs"] if not arg["gpu"] else (300, 900)
                assert lo <= arg["secs"] <= hi, arg
            else:
                flips.append(arg)
    assert 150 < jobs < 300, jobs  # ~0.16 per minute over a day
    assert 1 <= gpu <= 40 and 1 <= fails < jobs // 3, (gpu, fails)
    assert flips[0] == 1 and all(a != b for a, b in zip(flips, flips[1:])), flips  # on, off, on, ...
    assert 10 < len(flips) < 60, len(flips)
    m = job_manifest("bob", "team-search", {"gpu": 1, "secs": 300, "fail": True, "cpu": "1"}, rng)
    c = m["spec"]["template"]["spec"]["containers"][0]
    assert c["resources"]["limits"]["nvidia.com/gpu"] == "1" and "sys.exit(1)" in c["command"][2]
    assert m["metadata"]["labels"]["kueue.x-k8s.io/queue-name"] == "default"
    assert m["spec"]["template"]["spec"]["serviceAccountName"] == "bob"
    print("lifecycle self-test ok")


if __name__ == "__main__":
    self_test() if sys.argv[1:] == ["--self-test"] else run()
