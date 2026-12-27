#!/usr/bin/env python3
"""Fireworks chat completion via Muse Secure Vault surrogate.

Usage: chat.py <model> <prompt> [max_tokens] [reasoning_effort]
  model            pinned, e.g. accounts/fireworks/models/deepseek-v4p1-flash-1214
  reasoning_effort none|low|medium|high (default none; DV probe
                   2026-12-27: "none" accepted on the pinned model,
                   reasoning_tokens=0, synthetic nightly packet 3.5s
                   valid JSON vs 31s truncated with reasoning on)
Prints JSON: served_model, model, content, usage (incl. cost).
Temperature 0: every LifeLog cheap lane wants deterministic JSON.
The raw key never enters this process; the surrogate is swapped in
only on the approved request to api.fireworks.ai.
"""
import json
import sys
import urllib.request

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import (
    add_surrogate_to_request,
    read_json_response,
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")

def main():
    model = sys.argv[1]
    prompt = sys.argv[2]
    max_tokens = int(sys.argv[3]) if len(sys.argv) > 3 else 2000
    effort = sys.argv[4] if len(sys.argv) > 4 else "none"
    if effort not in {"none", "low", "medium", "high"}:
        raise SystemExit(f"bad reasoning_effort: {effort!r}")
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0,
        "reasoning_effort": effort,
    }).encode()
    req = urllib.request.Request(
        "https://api.fireworks.ai/inference/v1/chat/completions",
        data=body, headers={"Content-Type": "application/json"})
    add_surrogate_to_request(req, "custom.fireworks", allowed_hosts=["api.fireworks.ai"])
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=120) as resp:
        served = resp.headers.get("x-firerouter-served-model")
        data = read_json_response(resp)
    msg = data["choices"][0]["message"]
    print(json.dumps({
        "served_model": served,
        "model": data.get("model"),
        "content": msg.get("content"),
        "usage": data.get("usage"),
    }))

if __name__ == "__main__":
    main()
