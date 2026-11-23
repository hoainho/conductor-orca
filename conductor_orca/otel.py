"""Small, dependency-free OTLP/HTTP trace emitter for conductor tools.

The module deliberately implements only the protobuf fields needed by this
repository.  Emission is best effort: callers never receive exporter errors.
"""
import json
import os
import struct
import sys
import time
import urllib.request


DEFAULT_ENDPOINT = "http://127.0.0.1:4318/v1/traces"
DEFAULT_LOG = os.path.expanduser("~/.conductor/otel.log")
_failure_logged = False


def _varint(value):
    value = int(value)
    if value < 0:
        value += 1 << 64
    out = bytearray()
    while value > 0x7f:
        out.append((value & 0x7f) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _key(field, wire):
    return _varint((field << 3) | wire)


def _bytes(field, value):
    return _key(field, 2) + _varint(len(value)) + value


def _string(field, value):
    return _bytes(field, str(value).encode("utf-8"))


def _fixed64(field, value):
    return _key(field, 1) + struct.pack("<Q", int(value))


def _any_value(value):
    if isinstance(value, bool):
        return _key(2, 0) + _varint(value)
    if isinstance(value, int):
        return _key(3, 0) + _varint(value)
    if isinstance(value, float):
        return _key(4, 1) + struct.pack("<d", value)
    if value is None:
        value = ""
    if isinstance(value, (dict, list, tuple)):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return _string(1, value)


def _attributes(values, field=1):
    encoded = []
    for name, value in values.items():
        if value is None:
            continue
        key_value = _string(1, str(name)) + _bytes(2, _any_value(value))
        encoded.append(_bytes(field, key_value))
    return b"".join(encoded)


def _endpoint(explicit=None):
    if explicit:
        return explicit
    trace_endpoint = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    if trace_endpoint:
        return trace_endpoint
    base = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if not base:
        return DEFAULT_ENDPOINT
    return base.rstrip("/") + "/v1/traces"


def _capture_content(profile):
    configured = os.environ.get("CONDUCTOR_CAPTURE_CONTENT")
    if configured is None:
        return profile == "personal"
    return configured.strip().lower() in ("1", "true", "yes", "on")


def content_capture_enabled(profile=None):
    """Return the privacy policy decision for the given profile."""
    return _capture_content(profile or os.environ.get("CONDUCTOR_PROFILE") or "personal")


def _payload(name, attributes, profile, start_ns, end_ns, status, trace_id, span_id):
    resource = _attributes({
        "service.name": "conductor-orca",
        "conductor.profile": profile,
        "conductor.capture_content": "true" if _capture_content(profile) else "false",
    })
    scope = _string(1, "conductor-orca.stdlib-otlp") + _string(2, "1")
    span = b"".join((
        _bytes(1, trace_id),
        _bytes(2, span_id),
        _string(5, name),
        _key(6, 0) + _varint(3),  # SpanKind.CLIENT
        _fixed64(7, start_ns),
        _fixed64(8, end_ns),
        _attributes(attributes, field=9),
        _bytes(15, _key(3, 0) + _varint(2 if status == "error" else 1)),
    ))
    scope_spans = _bytes(1, scope) + _bytes(2, span)
    resource_spans = _bytes(1, resource) + _bytes(2, scope_spans)
    return _bytes(1, resource_spans)


def _log_failure(error):
    global _failure_logged
    if _failure_logged:
        return
    _failure_logged = True
    path = os.environ.get("CONDUCTOR_OTEL_LOG") or DEFAULT_LOG
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("%s OTLP span dropped: %s\n" %
                         (time.strftime("%Y-%m-%dT%H:%M:%S%z"), str(error).replace("\n", " ")[:240]))
    except OSError:
        pass


def emit_span(name, attributes=None, profile=None, start_ns=None, end_ns=None,
              status="ok", endpoint=None, timeout=0.75, trace_id=None, span_id=None):
    """Send one OTLP/HTTP protobuf span and return success without ever raising."""
    try:
        profile = profile or os.environ.get("CONDUCTOR_PROFILE") or "personal"
        end_ns = int(end_ns or time.time_ns())
        start_ns = int(start_ns or end_ns)
        trace_id = trace_id or os.urandom(16)
        span_id = span_id or os.urandom(8)
        body = _payload(name, attributes or {}, profile, start_ns, end_ns, status, trace_id, span_id)
        request = urllib.request.Request(
            _endpoint(endpoint), data=body, method="POST",
            headers={"Content-Type": "application/x-protobuf", "User-Agent": "conductor-orca/otel"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status < 200 or response.status >= 300:
                raise OSError("collector returned HTTP %s" % response.status)
        return True
    except Exception as error:  # telemetry must never fail the wrapped tool
        _log_failure(error)
        return False
