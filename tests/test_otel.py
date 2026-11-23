import http.server
import os
import tempfile
import threading
import unittest
from unittest import mock

from conductor_orca import otel


def _fields(message):
    """Tiny protobuf reader for field-number regression assertions."""
    index = 0
    result = []
    while index < len(message):
        tag = 0
        shift = 0
        while True:
            byte = message[index]
            index += 1
            tag |= (byte & 0x7f) << shift
            if byte < 0x80:
                break
            shift += 7
        field, wire = tag >> 3, tag & 7
        if wire == 0:
            value = 0
            shift = 0
            while True:
                byte = message[index]
                index += 1
                value |= (byte & 0x7f) << shift
                if byte < 0x80:
                    break
                shift += 7
        elif wire == 1:
            value = message[index:index + 8]
            index += 8
        elif wire == 2:
            length = 0
            shift = 0
            while True:
                byte = message[index]
                index += 1
                length |= (byte & 0x7f) << shift
                if byte < 0x80:
                    break
                shift += 7
            value = message[index:index + length]
            index += length
        else:
            raise AssertionError("unexpected protobuf wire type %d" % wire)
        result.append((field, wire, value))
    return result


class _Handler(http.server.BaseHTTPRequestHandler):
    requests = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.requests.append((self.path, self.headers, body))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


class OTelEmitterTest(unittest.TestCase):
    def setUp(self):
        _Handler.requests = []
        self.server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def test_sends_otlp_protobuf_to_trace_endpoint(self):
        endpoint = "http://127.0.0.1:%d/custom" % self.server.server_port
        self.assertTrue(otel.emit_span("conductor.test", {"answer": "yes", "tokens": 7},
                                       profile="personal", endpoint=endpoint))
        (path, headers, body), = _Handler.requests
        self.assertEqual(path, "/custom")
        self.assertEqual(headers["Content-Type"], "application/x-protobuf")
        self.assertIn(b"conductor.test", body)
        self.assertIn(b"conductor.profile", body)
        self.assertIn(b"personal", body)
        self.assertIn(b"answer", body)
        resource_spans = _fields(body)[0][2]
        scope_spans = next(value for field, _, value in _fields(resource_spans) if field == 2)
        span = next(value for field, _, value in _fields(scope_spans) if field == 2)
        span_fields = _fields(span)
        self.assertEqual(len(next(value for field, _, value in span_fields if field == 1)), 16)
        self.assertEqual(len(next(value for field, _, value in span_fields if field == 2)), 8)
        self.assertTrue(any(field == 9 for field, _, _ in span_fields))
        status = next(value for field, _, value in span_fields if field == 15)
        self.assertIn((3, 0, 1), _fields(status))

    def test_general_endpoint_gets_standard_trace_path(self):
        with mock.patch.dict(os.environ, {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:%d/base" % self.server.server_port}, clear=False):
            self.assertTrue(otel.emit_span("path.test"))
        self.assertEqual(_Handler.requests[0][0], "/base/v1/traces")

    def test_collector_failure_is_swallowed_and_logged_once(self):
        directory = tempfile.mkdtemp()
        log = os.path.join(directory, "otel.log")
        with mock.patch.dict(os.environ, {"CONDUCTOR_OTEL_LOG": log}):
            with mock.patch.object(otel, "_failure_logged", False):
                self.assertFalse(otel.emit_span("down", endpoint="http://127.0.0.1:1/v1/traces", timeout=0.05))
                self.assertFalse(otel.emit_span("down-again", endpoint="http://127.0.0.1:1/v1/traces", timeout=0.05))
        with open(log) as handle:
            self.assertEqual(len(handle.readlines()), 1)

    def test_content_defaults_to_personal_only_and_can_be_overridden(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(otel.content_capture_enabled("personal"))
            self.assertFalse(otel.content_capture_enabled("client-a"))
        with mock.patch.dict(os.environ, {"CONDUCTOR_CAPTURE_CONTENT": "true"}, clear=True):
            self.assertTrue(otel.content_capture_enabled("client-a"))


if __name__ == "__main__":
    unittest.main()
