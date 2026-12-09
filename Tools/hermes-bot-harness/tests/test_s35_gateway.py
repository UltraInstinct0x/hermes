import importlib
import json
import os
import subprocess
import urllib.request
from pathlib import Path

import pytest

HARNESS = Path(__file__).resolve().parents[1]


def chat(url, text, *, tool_result=False, stream=False):
    messages = [{"role": "user", "content": text}]
    if tool_result:
        messages += [{"role": "assistant", "content": None, "tool_calls": [{"id": "c", "type": "function",
                      "function": {"name": "clarify", "arguments": "{}"}}]},
                     {"role": "tool", "tool_call_id": "c", "content": "{}"}]
    request = urllib.request.Request(url + "/chat/completions", method="POST",
                                     data=json.dumps({"messages": messages, "stream": stream}).encode())
    with urllib.request.urlopen(request, timeout=5) as response:
        body = response.read().decode()
    if stream:
        frames = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: {")]
        return frames[0]["choices"][0]["delta"]
    return json.loads(body)["choices"][0]["message"]


def test_scripted_model_follows_the_newest_user_message(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(HARNESS))
    fixture = importlib.import_module("probe_s35_gateway").Fixture(tmp_path, tmp_path / "root")
    try:
        call = chat(fixture.base_url, "S35:clarify:timeout")["tool_calls"][0]["function"]
        assert call["name"] == "clarify" and json.loads(call["arguments"])["questions"][0]["choices"]
        gated = chat(fixture.base_url, "S35:gated:rule-a", stream=True)["tool_calls"][0]["function"]
        assert gated["name"] == "s35_gated" and json.loads(gated["arguments"]) == {"rule": "rule-a"}
        assert chat(fixture.base_url, "S35:clarify:timeout", tool_result=True)["content"] == "S35_DONE"
        assert chat(fixture.base_url, "hello")["content"] == "S35_ACK"
        assert len(fixture.model_requests()) == 4
    finally:
        fixture.close()


def test_gateway_probes(tmp_path):
    """Boots six disposable gateways (minutes on a busy Mac); opt in with HERMES_S35_GATEWAY=1."""
    source, python = os.environ.get("HERMES_SOURCE"), os.environ.get("HERMES_TEST_PYTHON")
    if not source or not python or os.environ.get("HERMES_S35_GATEWAY") != "1":
        pytest.skip("set HERMES_SOURCE, HERMES_TEST_PYTHON and HERMES_S35_GATEWAY=1 to boot gateways")
    result = subprocess.run([python, "-B", str(HARNESS / "probe_s35_gateway.py"), "--agent", source, "--json"],
                            capture_output=True, text=True, timeout=600)
    assert result.stdout.strip(), result.stderr[-4000:]
    report = json.loads(result.stdout)
    for name in ("clarify_timeout_prose_stop", "approval_always_rule_key", "restart_open_prompt"):
        assert report[name]["status"] == "passed", report[name]
    receipts = report["fixture"]["harness_receipts"]
    assert receipts.get("tool-before") and receipts.get("tool-after"), receipts
