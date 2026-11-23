#!/usr/bin/env python3
"""Hermetic Collector policy probe: synthetic spans in, Collector file-exporter output checked.

Runs the *shipped* Collector image as a disposable container on 127.0.0.1:14318 with the repo
config plus an overlay that swaps the Phoenix exporter for a file exporter. It never touches the
real stack, shared containers, global config, or any database. Every "secret" is a synthetic
SYNTHPAYLOAD marker.

  python3 ops/observability/collector_probe.py [--config PATH] [--image IMAGE] [--known 'personal|client-a']

Exit 0 only if every policy assertion holds.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGE = "otel/opentelemetry-collector-contrib:0.120.0"
PORT = 14318
MARK = "SYNTHPAYLOAD"

OVERLAY = """exporters:
  file/probe:
    path: /out/spans.jsonl
service:
  pipelines:
    traces:
      exporters: [file/probe]
"""


def _val(v):
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, int):
        return {"intValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    return {"stringValue": v}


def _attrs(d):
    return [{"key": k, "value": _val(v)} for k, v in d.items()]


def payload_span(n, name, attrs=None, links=False):
    ident = "%032x" % (0xA0000 + n)
    return {
        "traceId": ident, "spanId": "%016x" % (0xB0000 + n), "name": name, "kind": 1,
        "startTimeUnixNano": "1700000000000000000", "endTimeUnixNano": "1700000001500000000",
        "traceState": "k=%s-state" % MARK,
        "attributes": _attrs(dict({
            # metadata that must survive
            "gen_ai.request.model": "synthetic-model-1", "gen_ai.provider.name": "synthetic-provider",
            "gen_ai.usage.input_tokens": 11, "gen_ai.usage.output_tokens": 3,
            "http.response.status_code": 200, "duration_ms": 1500,
            # payload and identity that must not
            "gen_ai.input.messages": MARK + "-in", "gen_ai.output.messages": MARK + "-out",
            "input.value": MARK + "-input", "output.value": MARK + "-output",
            "llm.input_messages.0.message.content": MARK, "llm.output_messages.0.message.content": MARK,
            "tool.parameters": MARK, "tool.output": MARK, "gen_ai.tool.call.arguments": MARK,
            "conductor.answers": MARK, "user_prompt": MARK, "prompt": MARK, "error.message": MARK,
            "user.email": MARK + "@example.test", "user.id": MARK + "-uid", "user.account_uuid": MARK + "-acct",
            "organization.id": MARK + "-org", "session.id": MARK + "-sess", "conversation.id": MARK + "-conv",
            "gen_ai.conversation.id": MARK + "-conv2", "request_id": MARK + "-req", "gen_ai.response.id": MARK + "-rid",
        }, **(attrs or {}))),
        "events": [{"timeUnixNano": "1700000000500000000", "name": "event " + MARK,
                    "attributes": _attrs({"gen_ai.input.messages": MARK, "email": MARK + "@example.test"})}],
        "links": ([{"traceId": "%032x" % 0xC0000, "spanId": "%016x" % 0xC0001,
                    "attributes": _attrs({"link.type": "parent_of"})}] if links == "benign" else
                   [{"traceId": "%032x" % 0xC0000, "spanId": "%016x" % 0xC0001, "traceState": MARK,
                     "attributes": _attrs({"payload": MARK})}]) if links else [],
        "status": {"code": 2, "message": "failed with " + MARK},
    }


def request(resource, spans, scope_attrs=True, scope_name=None):
    scope = {"name": scope_name or "scope-" + MARK, "version": "v-" + MARK}
    if scope_attrs:
        scope["attributes"] = _attrs({"payload": MARK})
    return {"resourceSpans": [{"resource": {"attributes": _attrs(resource)},
                               "scopeSpans": [{"scope": scope, "spans": spans}]}]}


def post(body):
    req = urllib.request.Request("http://127.0.0.1:%d/v1/traces" % PORT, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status


def _flat(attrs):
    out = {}
    for a in attrs or []:
        v = a["value"]
        out[a["key"]] = next(iter(v.values())) if v else None
    return out


def read_output(path):
    spans = []
    if not os.path.exists(path):
        return spans
    for line in open(path):
        line = line.strip()
        if not line:
            continue
        for rs in json.loads(line).get("resourceSpans", []):
            res = _flat(rs["resource"].get("attributes"))
            for ss in rs["scopeSpans"]:
                for sp in ss["spans"]:
                    spans.append({"resource": res, "scope": ss.get("scope", {}), "span": sp, "raw": json.dumps(sp) + json.dumps(rs["resource"]) + json.dumps(ss.get("scope", {}))})
    return spans


def run(config, image, known, keep=False):
    out = tempfile.mkdtemp(prefix="o1probe-")
    os.chmod(out, 0o777)
    overlay = os.path.join(out, "overlay.yaml")
    open(overlay, "w").write(OVERLAY)
    name = "o1-probe-%d" % os.getpid()
    cmd = ["docker", "run", "-d", "--rm", "--name", name, "-p", "127.0.0.1:%d:4318" % PORT,
           "-e", "CONDUCTOR_KNOWN_PROFILES=" + known, "-e", "OTLP_GRPC_ENDPOINT=0.0.0.0:4317",
           "-e", "OTLP_HTTP_ENDPOINT=0.0.0.0:4318", "-e", "PHOENIX_ENDPOINT=http://127.0.0.1:1",
           "-e", "CONDUCTOR_PROFILE=personal",  # consumed only by the legacy config under test
           "-v", config + ":/etc/otelcol/config.yaml:ro", "-v", overlay + ":/etc/otelcol/overlay.yaml:ro",
           "-v", out + ":/out", image, "--config=/etc/otelcol/config.yaml", "--config=/etc/otelcol/overlay.yaml"]
    subprocess.run(cmd, check=True, capture_output=True)
    try:
        for _ in range(60):
            try:
                post(request({"service.name": "probe-warmup"}, []))
                break
            except Exception:
                time.sleep(0.5)
        else:
            raise SystemExit("collector did not start: " + subprocess.run(["docker", "logs", name], capture_output=True, text=True).stderr[-600:])
        cases = {
            "known": ({"service.name": "omp", "conductor.profile": "personal", "conductor.capture_content": "true",
                       "openinference.project.name": "conductor-evil", "user.email": MARK + "@example.test",
                       "host.name": MARK + "-host"}, "chat " + MARK),
            "spoof-flag-nonpersonal": ({"service.name": "omp", "conductor.profile": "client-zzz",
                                        "conductor.capture_content": "true",
                                        "openinference.project.name": "conductor-personal"}, "invoke_agent"),
            "missing": ({"service.name": "omp"}, "execute_tool " + MARK),
            "int-profile": ({"service.name": "omp", "conductor.profile": 7}, "chat"),
            "case-profile": ({"service.name": "omp", "conductor.profile": "Personal"}, "chat"),
            "evil-chars": ({"service.name": "omp", "conductor.profile": "personal/../x"}, "weird " + MARK),
            "second-known": ({"service.name": "claude-code", "conductor.profile": "client-a"}, "claude_code.llm_request"),
        }
        for i, (key, (resource, span_name)) in enumerate(cases.items()):
            post(request(resource, [payload_span(i, span_name, {"case": key})]))
        post(request({"service.name": "omp", "conductor.profile": "personal"}, [payload_span(99, "chat", links=True)]))
        post(request({"service.name": "claude-code", "conductor.profile": "personal"},
                     [payload_span(98, "claude_code.llm_request", {"stop_reason": "end_turn"}, links="benign")],
                     scope_name="com.anthropic.claude_code.tracing"))
        post(request({"service.name": "omp", "conductor.profile": "personal"},
                     [payload_span(97, "chat", links="benign")], scope_name="not-claude"))
        want = len(cases) + 1
        path = os.path.join(out, "spans.jsonl")
        for _ in range(40):
            got = [s for s in read_output(path) if s["span"]["name"] != "probe"]
            if len(got) >= want:
                break
            time.sleep(0.5)
        return read_output(path), cases, out
    finally:
        if not keep:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def check(spans, cases, known):
    """Return list of (case, assertion, ok)."""
    known_set = set(known.split("|"))
    results = []

    def add(case, what, ok):
        results.append((case, what, bool(ok)))

    by_case = {}
    for s in spans:
        a = _flat(s["span"].get("attributes"))
        by_case[a.get("case")] = s  # "case" is not allowlisted, so key by trace id instead
    by_trace = {s["span"]["traceId"]: s for s in spans}
    for i, (key, (resource, span_name)) in enumerate(cases.items()):
        s = by_trace.get("%032x" % (0xA0000 + i))
        if s is None:
            add(key, "span arrived", False)
            continue
        res, sp = s["resource"], s["span"]
        attrs = _flat(sp.get("attributes"))
        claimed = resource.get("conductor.profile")
        expect = claimed if isinstance(claimed, str) and claimed in known_set else "quarantine"
        add(key, "profile=%s" % expect, res.get("conductor.profile") == expect)
        add(key, "project=conductor-%s" % expect, res.get("openinference.project.name") == "conductor-" + expect)
        add(key, "capture_content=false (sender flag ignored)", res.get("conductor.capture_content") == "false")
        add(key, "no payload marker anywhere in exported span/resource/scope", MARK not in s["raw"])
        add(key, "model/tokens/status/duration kept",
            attrs.get("gen_ai.request.model") == "synthetic-model-1" and attrs.get("gen_ai.usage.input_tokens") in ("11", 11)
            and attrs.get("http.response.status_code") in ("200", 200) and attrs.get("duration_ms") in ("1500", 1500)
            and attrs.get("gen_ai.provider.name") == "synthetic-provider")
        add(key, "status code kept, status text empty", sp["status"].get("code") in (2, "STATUS_CODE_ERROR") and not sp["status"].get("message"))
        add(key, "name safe", sp["name"] in ("chat", "invoke_agent", "execute_tool", "unclassified", "claude_code.llm_request"))
        add(key, "events carry no attributes, no links",
            all(not e.get("attributes") for e in sp.get("events", [])) and not sp.get("links"))
        add(key, "no identity fields", not any(k in attrs for k in ("user.id", "user.account_uuid", "organization.id", "session.id", "conversation.id", "gen_ai.conversation.id", "request_id", "gen_ai.response.id", "user.email")))
    c = by_trace.get("%032x" % (0xA0000 + 98))
    add("claude-scope-links", "Claude llm_request with its structural link is kept, metadata intact, no payload",
        c is not None and MARK not in c["raw"] and _flat(c["span"].get("attributes")).get("stop_reason") == "end_turn"
        and _flat(c["span"].get("attributes")).get("gen_ai.request.model") == "synthetic-model-1")
    add("other-scope-links", "benign-link span from a non-Claude scope is dropped", "%032x" % (0xA0000 + 97) not in by_trace)
    add("with-links", "span carrying links is dropped whole (link attrs cannot be stripped)", "%032x" % (0xA0000 + 99) not in by_trace)
    return results


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--config", default=os.path.join(HERE, "otel-collector.yaml"))
    p.add_argument("--image", default=IMAGE)
    p.add_argument("--known", default="personal|client-a")
    p.add_argument("--keep-output", action="store_true")
    a = p.parse_args(argv)
    spans, cases, out = run(os.path.abspath(a.config), a.image, a.known)
    results = check(spans, cases, a.known)
    failed = [r for r in results if not r[2]]
    for case, what, ok in results:
        print("%-5s %-24s %s" % ("PASS" if ok else "FAIL", case, what))
    print("spans exported by collector: %d/%d; assertions: %d passed, %d failed" % (len(spans), len(cases), len(results) - len(failed), len(failed)))
    if a.keep_output:
        print("output kept in", out)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
