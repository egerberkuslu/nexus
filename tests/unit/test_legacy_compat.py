"""The :5000 shim must not confirm a write which nobody carried out."""

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from conftest import SERVICES, load_service_module


@pytest.fixture
def compat(monkeypatch):
    mod = load_service_module(
        "legacy_compat_under_test", SERVICES / "legacy_compat" / "compat.py"
    )
    upstream = {"calls": [], "answers": {}}

    def fake(method, url, body=None, timeout=15):
        path = "/" + url.split("://", 1)[1].split("/", 1)[1]
        upstream["calls"].append((method, path))
        return upstream["answers"].get((method, path), (404, None))

    monkeypatch.setattr(mod, "_req", fake)
    server = ThreadingHTTPServer(("127.0.0.1", 0), mod.H)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(method, path):
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}{path}",
            method=method,
            data=b"{}" if method != "GET" else None,
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read())

    call.upstream = upstream
    yield call
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(
    "method, path",
    [
        ("POST", "/api/network/stop"),
        ("POST", "/api/network/restart"),
        ("POST", "/api/storage/configurations"),
        ("DELETE", "/api/storage/configurations/1"),
        ("PUT", "/api/anything"),
        ("POST", "/api/controller/start"),
        ("DELETE", "/api/snapshots/s1"),
        ("POST", "/api/network/status"),
        ("POST", "/api/topology/full"),
    ],
)
def test_write_without_backend_is_a_failure(compat, method, path):
    code, body = compat(method, path)
    assert code == 501
    assert body["success"] is False
    assert body["error"]


@pytest.mark.parametrize("upstream, code", [(0, 502), (422, 422), (500, 500)])
def test_backend_error_is_passed_on(compat, upstream, code):
    compat.upstream["answers"][("POST", "/api/projects")] = (upstream, None)
    got, body = compat("POST", "/api/projects")
    assert (got, body["success"]) == (code, False)


def test_restore_does_not_create_a_new_snapshot(compat):
    compat.upstream["answers"][("POST", "/api/snapshots")] = (201, {"id": "new"})
    code, body = compat("POST", "/api/snapshots/s1/restore")
    assert ("POST", "/api/snapshots") not in compat.upstream["calls"]
    assert (code, body["success"]) == (501, False)


@pytest.mark.parametrize("path", ["/api/snapshots", "/api/snapshots/create"])
def test_snapshot_creation_still_works(compat, path):
    compat.upstream["answers"][("POST", "/api/snapshots")] = (201, {"id": "new"})
    assert compat("POST", path) == (200, {"success": True, "snapshot": {"id": "new"}})


def test_write_which_the_backend_took_is_a_success(compat):
    compat.upstream["answers"][("POST", "/api/projects")] = (201, None)
    assert compat("POST", "/api/projects") == (201, {"success": True})


@pytest.mark.parametrize(
    "path",
    [
        "/api/unknown",
        "/api/controller/list",
        "/api/network/status",
        "/api/topology/full",
        "/api/storage/configurations",
        "/api/snapshots",
    ],
)
def test_reads_keep_the_safe_empty_shape(compat, path):
    code, body = compat("GET", path)
    assert (code, body["success"]) == (200, True)
