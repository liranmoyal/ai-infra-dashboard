#!/usr/bin/env python3
"""Mattermost slash command /llm: the caller's LiteLLM tokens, spend and budget left.

The Mattermost username is the LiteLLM user_id. LITELLM_KEY is a read-only proxy_admin_viewer key.
A question in free text is answered by a model served on OpenShift AI, through LiteLLM with the
bot's own key, from the caller's data only.
Env: LITELLM_URL, LITELLM_KEY, MM_SLASH_TOKEN (the slash command's token, comma-separated for several),
     CHAT_MODEL and CHAT_KEY (LiteLLM model name and key for questions; unset = table only), PORT.
  /llm          last 30 days
  /llm 7        last 7 days
  /llm how much budget do I have left?
  /llm help
Self-test, no network: python3 llm-budget-bot.py --self-test
"""
import datetime
import hmac
import io
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LITELLM = os.environ.get("LITELLM_URL", "http://litellm.litellm.svc:4000").rstrip("/")
HELP = ("`/llm` shows your LiteLLM tokens, spend and budget left for the last 30 days. "
        "`/llm 7` for 7 days. `/llm <question>` asks the model about your usage. "
        "Your Mattermost username must be your LiteLLM user ID.")
SYSTEM = ("You answer one user's questions about their own LLM usage on the company AI platform. "
          "Use only the data below; if it does not say, answer that you do not know. Money is in US dollars. "
          "Answer briefly, in the language of the question.\n\nData:\n")


def litellm_get(path, **query):
    url = f"{LITELLM}{path}?{urllib.parse.urlencode(query)}"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + os.environ["LITELLM_KEY"]})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def chat(question, data):
    body = {"model": os.environ["CHAT_MODEL"], "temperature": 0.2, "max_tokens": 300,
            "messages": [{"role": "system", "content": SYSTEM + data}, {"role": "user", "content": question}]}
    req = urllib.request.Request(f"{LITELLM}/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + os.environ["CHAT_KEY"],
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        text = json.load(r)["choices"][0]["message"]["content"].strip()
    # Small models drift into Chinese on Hebrew questions; such an answer is worse than none.
    if any("\u3040" <= c <= "\u9fff" for c in text):
        raise ValueError("answer drifted into another script")
    return text


def money(x):
    return f"${x:,.4f}"


def left(budget, spend):
    return "no limit" if budget is None else money(max(budget - (spend or 0), 0))


def report(user, days, get=litellm_get, today=None):
    info = get("/user/info", user_id=user)
    keys = info.get("keys") or []
    if not keys:
        return f"No LiteLLM keys for user `{user}`. Ask the platform team for a key with user ID `{user}`."
    today = today or datetime.date.today()
    start = today - datetime.timedelta(days=days - 1)
    act = get("/user/daily/activity", user_id=user, start_date=start, end_date=today).get("metadata") or {}
    u = info.get("user_info") or {}
    lines = [
        f"#### LiteLLM for {user}, last {days} days",
        f"**{act.get('total_tokens', 0):,} tokens** ({act.get('total_prompt_tokens', 0):,} in, "
        f"{act.get('total_completion_tokens', 0):,} out) in {act.get('total_api_requests', 0):,} requests, "
        f"{act.get('total_failed_requests', 0):,} failed. Spent {money(act.get('total_spend') or 0)}.",
    ]
    if u.get("max_budget") is not None:
        lines.append(f"Your budget: {money(u['max_budget'])}, left **{left(u['max_budget'], u.get('spend'))}**.")
    lines += ["", "| Key | Team | Spent (all time) | Budget | Left |", "|---|---|---|---|---|"]
    teams, notes = {}, []
    for k in sorted(keys, key=lambda k: -(k.get("spend") or 0)):
        budget = k.get("max_budget")
        state = " (blocked)" if k.get("blocked") else ""
        lines.append(f"| {k.get('key_alias') or k.get('key_name')}{state} | {k.get('team_alias') or '-'} | "
                     f"{money(k.get('spend') or 0)} | {'-' if budget is None else money(budget)} | "
                     f"{left(budget, k.get('spend'))} |")
        if k.get("team_id"):
            teams[k["team_id"]] = k.get("team_alias")
        if budget is not None and (k.get("spend") or 0) >= budget:
            reset = f" until the budget resets at {k['budget_reset_at']}" if k.get("budget_reset_at") else ""
            notes.append(f"Key {k.get('key_alias')} has used its whole budget: LiteLLM refuses its requests "
                         f"(HTTP 422, budget exceeded){reset}.")
    for team_id, alias in teams.items():
        t = get("/team/info", team_id=team_id).get("team_info") or {}
        lines.append(f"\nTeam **{alias or team_id}**: spent {money(t.get('spend') or 0)} of "
                     f"{'no limit' if t.get('max_budget') is None else money(t['max_budget'])}, "
                     f"left **{left(t.get('max_budget'), t.get('spend'))}**.")
        if t.get("max_budget") is not None and (t.get("spend") or 0) >= t["max_budget"]:
            notes.append(f"Team {alias} has used its whole budget: all its keys are refused (HTTP 422).")
    if notes:
        lines += [""] + [f"**{n}**" for n in notes]
    return "\n".join(lines)


def answer(form, get=litellm_get, ask=chat):
    """form: parsed slash command fields -> (http status, reply text)."""
    tokens = [t for t in os.environ.get("MM_SLASH_TOKEN", "").split(",") if t]
    if not tokens or not any(hmac.compare_digest(form.get("token", ""), t) for t in tokens):
        return 401, "unauthorized"
    arg = form.get("text", "").strip()
    if arg in ("help", "?"):
        return 200, HELP
    question = arg and not arg.isdigit() and os.environ.get("CHAT_MODEL") and os.environ.get("CHAT_KEY")
    days = int(arg) if arg.isdigit() and 1 <= int(arg) <= 365 else 30
    try:
        table = report(form.get("user_name", ""), days, get)
    except (urllib.error.URLError, OSError, ValueError) as e:
        return 200, f"LiteLLM did not answer ({type(e).__name__}). Try again in a minute."
    if not question or table.startswith("No LiteLLM keys"):
        return 200, table
    try:
        return 200, f"{ask(arg, table)}\n\n_{os.environ['CHAT_MODEL']} on OpenShift AI, from the data below_\n\n{table}"
    except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError) as e:
        return 200, f"The model did not answer ({type(e).__name__}); here is your data.\n\n{table}"


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 65536)).decode()
        form = {k: v[0] for k, v in urllib.parse.parse_qs(body).items()}
        status, text = answer(form)
        out = json.dumps({"response_type": "ephemeral", "text": text}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):  # readiness probe
        self.send_response(200)
        self.end_headers()

    def log_message(self, fmt, *args):  # one line per request, no form data (it holds the token)
        sys.stderr.write(f"{self.address_string()} {args[0].split(' ')[0] if args else ''} {args[1] if len(args) > 1 else ''}\n")


class _Reply(io.BytesIO):  # stands in for an HTTP response in the self-test
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def self_test():
    os.environ["MM_SLASH_TOKEN"] = "t1"
    data = {
        "/user/info": {"user_info": {"max_budget": None, "spend": 0.5},
                       "keys": [{"key_alias": "a", "spend": 0.75, "max_budget": 1.0, "team_id": "T", "team_alias": "nlp"},
                                {"key_alias": "b", "spend": 2.0, "max_budget": None, "blocked": True}]},
        "/user/daily/activity": {"metadata": {"total_tokens": 1234, "total_prompt_tokens": 1000,
                                              "total_completion_tokens": 234, "total_api_requests": 9,
                                              "total_failed_requests": 1, "total_spend": 0.01}},
        "/team/info": {"team_info": {"spend": 4.0, "max_budget": 5.0}},
    }
    calls = []
    fake = lambda path, **q: calls.append((path, q)) or data[path]
    assert answer({"token": "bad"}, fake)[0] == 401
    assert answer({"token": "t1", "text": "help"}, fake) == (200, HELP)
    status, text = answer({"token": "t1", "user_name": "alice", "text": "7"}, fake)
    assert status == 200 and "1,234 tokens" in text and "last 7 days" in text, text
    assert "| a | nlp | $0.7500 | $1.0000 | $0.2500 |" in text, text
    assert "| b (blocked) | - | $2.0000 | - | no limit |" in text, text
    assert "left **$1.0000**" in text, text  # team: 5 - 4
    assert calls[1][1]["start_date"] == datetime.date.today() - datetime.timedelta(days=6), calls
    assert "No LiteLLM keys" in report("x", 30, lambda p, **q: {"keys": []})
    data["/user/info"]["keys"][0].update(spend=1.0, budget_reset_at="2026-12-21T10:00:00Z")
    text = report("alice", 30, fake)
    assert "Key a has used its whole budget" in text and "resets at 2026-12-21T10:00:00Z" in text, text
    assert "Key b" not in text.split("####")[1].split("\n\n**")[-1]  # no budget, never "used up"
    def down(path, **q):
        raise urllib.error.URLError("refused")
    assert "did not answer" in answer({"token": "t1", "user_name": "a"}, down)[1]
    os.environ.update(CHAT_MODEL="m", CHAT_KEY="k")
    asked = []
    status, text = answer({"token": "t1", "user_name": "alice", "text": "budget left?"}, fake,
                          lambda q, d: asked.append((q, d)) or "You have $0.25 left.")
    assert text.startswith("You have $0.25 left.") and "| a | nlp |" in text and asked[0][0] == "budget left?", text
    assert "1,234 tokens" in asked[0][1]  # the model gets the caller's data
    def broken(q, d):
        raise urllib.error.URLError("model down")
    assert answer({"token": "t1", "user_name": "alice", "text": "hi"}, fake, broken)[1].startswith("The model did not")
    assert "1,234 tokens" in answer({"token": "t1", "user_name": "alice", "text": "30"}, fake, broken)[1]
    real_urlopen = urllib.request.urlopen
    for reply, usable in (("נשאר לך $1.", True), ("הבקשות שלך נדחות因为LiteLLM", False)):
        body = json.dumps({"choices": [{"message": {"content": reply}}]}).encode()
        urllib.request.urlopen = lambda *a, **k: _Reply(body)
        try:
            chat("q", "d")
            assert usable, reply
        except ValueError:
            assert not usable, reply
    urllib.request.urlopen = real_urlopen
    os.environ["MM_SLASH_TOKEN"] = ""
    assert answer({"token": ""}, fake)[0] == 401  # no token configured: refuse everything
    print("llm-budget-bot self-test ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-test"]:
        self_test()
    else:
        ThreadingHTTPServer(("", int(os.environ.get("PORT", "8080"))), Handler).serve_forever()
