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
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()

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


# Writes which the shim maps itself: (call, backend call, field of a good answer).
MAPPED = [
    (("POST", "/api/storage/topologies"), ("POST", "/api/topologies"), "topology"),
    (("PUT", "/api/storage/topologies/x"), ("PUT", "/api/topologies/x"), "topology"),
    (("DELETE", "/api/storage/topologies/x"), ("DELETE", "/api/topologies/x"), None),
    (("POST", "/api/snapshots"), ("POST", "/api/snapshots"), "snapshot"),
    (("POST", "/api/snapshots/create"), ("POST", "/api/snapshots"), "snapshot"),
]


@pytest.mark.parametrize("call, backend, field", MAPPED)
@pytest.mark.parametrize(
    "status, answer, code",
    [
        (0, None, 502),
        (404, {"detail": "Topology not found"}, 404),
        (404, {"detail": "Not Found"}, 501),  # FastAPI: no such route
        (405, {"detail": "Method Not Allowed"}, 501),
        (422, {"detail": [{"msg": "field required"}]}, 422),
        (500, None, 500),
        (307, None, 502),  # a redirect which was not followed is no success
    ],
)
def test_failed_mapped_write(compat, call, backend, field, status, answer, code):
    compat.upstream["answers"][backend] = (status, answer)
    got, body = compat(*call)
    # The panels read `success` and show `error`.
    assert (got, body["success"]) == (code, False)
    assert isinstance(body["error"], str) and body["error"]
    assert body["detail"] == answer


@pytest.mark.parametrize("call, backend, field", MAPPED)
@pytest.mark.parametrize("status", [200, 201, 204])
def test_mapped_write_which_worked(compat, call, backend, field, status):
    compat.upstream["answers"][backend] = (status, {"id": "x"})
    expected = {"success": True, **({field: {"id": "x"}} if field else {})}
    assert compat(*call) == (200, expected)


def test_missing_object_is_not_a_missing_backend(compat):
    compat.upstream["answers"][("DELETE", "/api/topologies/x")] = (404, {"detail": "Topology not found"})
    code, body = compat("DELETE", "/api/topologies/x")
    assert (code, body["success"]) == (404, False)


@pytest.mark.parametrize("status, code", [(0, 502), (404, 501), (422, 422), (200, 200)])
def test_patch_is_a_write_like_the_others(compat, status, code):
    compat.upstream["answers"][("PATCH", "/api/topologies/x")] = (status, None)
    got, body = compat("PATCH", "/api/topologies/x")
    assert (got, body["success"]) == (code, status == 200)


def test_error_names_the_answer_of_a_backend_which_is_up(compat):
    compat.upstream["answers"][("POST", "/api/projects")] = (307, None)
    code, body = compat("POST", "/api/projects")
    assert code == 502
    assert "307" in body["error"] and "unreachable" not in body["error"]


def test_topology_generation_keeps_the_answer_its_panel_reads(compat):
    # LLMTopologyGenerator shows `error` only when the status is 200.
    code, body = compat("POST", "/api/llm/generate-topology")
    assert (code, body["success"]) == (200, False)
    assert body["error"]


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
