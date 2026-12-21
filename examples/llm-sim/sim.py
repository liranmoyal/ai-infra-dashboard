#!/usr/bin/env python3
"""Sandbox noise: LiteLLM personas with their own traffic patterns, some direct vLLM calls, optional Mattermost chat.

Keys come from /etc/sim/keys/keys.json ({"sim-alice-chat": "sk-..."}); Mattermost logins, if mounted, from
/etc/sim/mm/users.json. Logs one line of counts per minute and never logs a key or password.
  python3 sim.py --self-test   offline check of the schedules
"""
import json, math, os, random, sys, threading, time, urllib.error, urllib.request

LITELLM = os.environ.get("LITELLM_URL", "http://litellm.litellm.svc:4000") + "/v1/chat/completions"
VLLM = os.environ.get("VLLM_URL", "http://qwen25-05b-instruct-predictor.aid-demo.svc.cluster.local:8080/v1/chat/completions")
MATTERMOST = os.environ.get("MATTERMOST_URL", "http://mattermost.mattermost.svc:8065")
MODEL = os.environ.get("MODEL", "qwen25-05b-instruct")  # direct vLLM calls and the default through LiteLLM
# Through LiteLLM each request picks one of these; comma-separated, a model repeated twice is picked twice as often.
MODELS = os.environ.get("MODELS", MODEL).split(",")
KEYS_FILE, MM_FILE = "/etc/sim/keys/keys.json", "/etc/sim/mm/users.json"

# (who, key alias or None for direct vLLM, pattern)
PERSONAS = [("alice", "sim-alice-chat", "steady"), ("carol", "sim-carol-notebook", "bursty"),
            ("carol", "sim-carol-agent", "agent"), ("bob", "sim-bob-search", "steady-fast"),
            ("dave", "sim-dave-spammer", "spammer"), ("svc-batch", "sim-batch-nightly", "batch"),
            ("direct", None, "steady")]
PROMPTS = ["Summarize the benefits of unit tests in two sentences.", "Translate 'good morning' to French and Spanish.",
           "Write a haiku about GPUs.", "What is the capital of Australia?", "Give me three names for a coffee shop.",
           "Explain Kubernetes pods to a ten year old.", "List five search keywords for 'cheap flights to Rome'.",
           "Rewrite this politely: send me the report now.", "What does HTTP 429 mean?", "Suggest a SQL index for a users table."]
TOOLS = [{"type": "function", "function": {"name": "get_weather", "description": "Current weather for a city",
          "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]
CHAT = ["Anyone else seeing slow answers from qwen?", "Deploying the search app again", "Is the notebook cluster busy?",
        "Batch finished, thanks!", "How much budget does our team have left?", "Good morning all"]


LOAD = float(os.environ.get("LOAD", "1"))  # multiplies every steady rate
DAY = float(os.environ.get("DAY_SECONDS", "1800"))  # one compressed day: night 0.25x, midday 2x


def load(t):
    """Traffic multiplier at t seconds: a smooth day-night wave between 0.25 and 2, times LOAD."""
    return LOAD * (0.25 + 1.75 * (0.5 - 0.5 * math.cos(2 * math.pi * t / DAY)))


def plan(pattern, t, rng):
    """Seconds to wait before the next request at time t (seconds since start), and how many to send at once."""
    if pattern == "steady":
        return rng.uniform(2, 6), 1
    if pattern == "steady-fast":
        return rng.uniform(1, 3), 1
    if pattern == "agent":
        return rng.uniform(10, 30), 1
    if pattern == "bursty":  # 2 min of notebook work every 10 min, idle in between
        c = t % 600
        return (rng.uniform(0.5, 1.5), 1) if c < 120 else (600 - c, 0)
    if pattern == "spammer":  # 3-5 req/s for 150 s every 20 min, a trickle otherwise
        c = t % 1200
        return (1.0, rng.randint(3, 5)) if c < 150 else (min(rng.uniform(20, 40), 1200 - c), 1)
    if pattern == "batch":  # 10 long answers every ~5 min
        return rng.uniform(240, 360), 10
    raise ValueError(pattern)


counts, lock = {}, threading.Lock()


def count(who, outcome):
    with lock:
        counts[f"{who}:{outcome}"] = counts.get(f"{who}:{outcome}", 0) + 1


def http(url, body, headers, timeout=90):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.headers, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, e.headers, None
    except Exception:  # connection refused, DNS, timeout: count it, keep going
        return 0, {}, None


def chat(who, alias, key, pattern, rng):
    body = {"model": MODEL if key is None else rng.choice(MODELS), "messages": [{"role": "user", "content": rng.choice(PROMPTS)}],
            "max_tokens": 400 if pattern == "batch" else rng.choice([30, 60, 120, 200])}
    if pattern == "agent" or rng.random() < 0.05:
        body["messages"] = [{"role": "user", "content": f"What is the weather in {rng.choice(['Paris', 'Tel Aviv', 'Oslo'])}?"}]
        body.update(tools=TOOLS, tool_choice="auto")
    status, _, _ = http(VLLM if key is None else LITELLM, body, {} if key is None else {"Authorization": "Bearer " + key})
    count(alias or who, "ok" if status == 200 else status or "conn")


def persona(who, alias, pattern, keys, seed):
    rng, start = random.Random(seed), time.monotonic()
    key = keys.get(alias) if alias else None
    if alias and not key:
        print(f"no key {alias} in {KEYS_FILE}, skipping", flush=True)
        return
    while True:
        t = time.monotonic() - start
        wait, n = plan(pattern, t, rng)
        if pattern in ("steady", "steady-fast", "agent"):
            wait /= load(t)
        if pattern == "batch":
            time.sleep(wait)
            for _ in range(n):
                chat(who, alias, key, pattern, rng)
            continue
        for _ in range(n):  # parallel so a burst really reaches n req/s
            threading.Thread(target=chat, args=(who, alias, key, pattern, random.Random(rng.random())), daemon=True).start()
        time.sleep(wait)


def mm_users():
    if not os.path.exists(MM_FILE):
        return {}
    data = json.load(open(MM_FILE))
    if isinstance(data, list):
        return {u["username"]: u["password"] for u in data}
    return {u: (p["password"] if isinstance(p, dict) else p) for u, p in data.items()}


def mm_get(path, token):
    req = urllib.request.Request(MATTERMOST + path, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def mattermost(user, password, seed):
    rng = random.Random(seed)
    time.sleep(rng.uniform(10, 120))
    while True:
        try:
            status, headers, _ = http(MATTERMOST + "/api/v4/users/login", {"login_id": user, "password": password}, {}, 20)
            token = headers.get("Token") if status == 200 else None
            if not token:
                count("mm-" + user, f"login-{status or 'conn'}")
            else:
                team = mm_get("/api/v4/teams/name/ai-platform", token)
                channel = mm_get(f"/api/v4/teams/{team['id']}/channels/name/town-square", token)
                auth = {"Authorization": "Bearer " + token}
                if rng.random() < 0.4:
                    s, _, _ = http(MATTERMOST + "/api/v4/commands/execute", {"channel_id": channel["id"], "command": "/llm"}, auth, 30)
                    count("mm-" + user, "llm" if s == 200 else f"llm-{s or 'conn'}")
                else:
                    s, _, _ = http(MATTERMOST + "/api/v4/posts", {"channel_id": channel["id"], "message": rng.choice(CHAT)}, auth, 20)
                    count("mm-" + user, "post" if s == 201 else f"post-{s or 'conn'}")
        except Exception as e:  # team or channel missing, Mattermost down: try again later
            count("mm-" + user, type(e).__name__)
        time.sleep(rng.uniform(180, 480))


def self_test():
    rng = random.Random(1)
    assert plan("bursty", 30, rng)[1] == 1 and plan("bursty", 300, rng) == (300, 0)
    burst = [plan("spammer", t, rng) for t in range(0, 150, 10)]
    assert all(w == 1.0 and 3 <= n <= 5 for w, n in burst), burst
    w, n = plan("spammer", 1190, rng)
    assert n == 1 and w <= 10, (w, n)  # the trickle never sleeps past the next burst
    assert all(20 <= plan("spammer", 600, rng)[0] <= 40 for _ in range(50))
    w, n = plan("batch", 0, rng)
    assert 240 <= w <= 360 and n == 10
    assert all(plan(p, 0, rng)[0] > 0 for _, _, p in PERSONAS)
    assert abs(load(0) - 0.25 * LOAD) < 1e-9 and abs(load(DAY / 2) - 2 * LOAD) < 1e-9 and load(DAY) < load(DAY / 4)
    print("self-test ok")


def main():
    keys = json.load(open(KEYS_FILE))
    for i, (who, alias, pattern) in enumerate(PERSONAS):
        threading.Thread(target=persona, args=(who, alias, pattern, keys, i), daemon=True).start()
    for i, (user, password) in enumerate(mm_users().items()):
        threading.Thread(target=mattermost, args=(user, password, 100 + i), daemon=True).start()
    print(f"started {len(PERSONAS)} personas, {len(mm_users())} Mattermost users", flush=True)
    while True:
        time.sleep(60)
        with lock:
            line = " ".join(f"{k}={v}" for k, v in sorted(counts.items()))
            counts.clear()
        print(time.strftime("%H:%M ") + (line or "no requests"), flush=True)


if __name__ == "__main__":
    self_test() if sys.argv[1:] == ["--self-test"] else main()
