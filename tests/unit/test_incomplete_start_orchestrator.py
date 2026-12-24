"""The orchestrator passes the agent's setup report to the record and the answer."""

import asyncio
import json
from types import SimpleNamespace

import pytest

TOPOLOGY = {
    "name": "t",
    "nodes": [{"id": "n1", "name": "h1", "device_type": "host"}],
    "links": [],
}


def metadata(status="complete", warnings=(), **lists):
    keys = (
        "missing_devices",
        "missing_links",
        "unassociated_stations",
        "unverified_stations",
        "docker_fallback_devices",
    )
    return {
        "setup_status": status,
        "setup_warnings": json.dumps(list(warnings)),
        "wireless_channel": "ideal",
        "wireless_channel_requested": "ideal",
        **{k: json.dumps(list(lists.get(k, ()))) for k in keys},
    }


INCOMPLETE = metadata(
    "incomplete", ["devices not created: h1"], missing_devices=["h1"]
)


class Client:
    stub = object()

    def __init__(self, meta, running=False):
        self.meta = meta
        self.running = running
        self.node_id_to_runtime = {}
        self.starts = 0

    def start_emulation(self, topology_id, topology):
        self.starts += 1
        self.running = True
        return {
            "success": True,
            "message": "Emulation started successfully",
            "emulation_id": "emu-1",
        }

    def stop_emulation(self, emulation_id, cleanup=True):
        return {"success": True}

    def get_status(self, emulation_id):
        if isinstance(self.meta, Exception) and self.starts:
            raise self.meta
        return {
            "status": "running" if self.running else "stopped",
            "uptime_seconds": 1,
            "device_count": 1,
            "link_count": 0,
            "metadata": {} if isinstance(self.meta, Exception) else self.meta,
        }


@pytest.fixture
def app(orchestrator, monkeypatch):
    async def fetch(topology_id):
        return dict(TOPOLOGY)

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setenv("OSM_AUTO_BOOTSTRAP_SHARED", "false")
    monkeypatch.setattr(orchestrator, "fetch_topology_definition", fetch)
    for name in ("ensure_topology_observability", "_schedule_isolated_osm_reconcile"):
        monkeypatch.setattr(orchestrator, name, nothing)
    for name in (
        "ensure_topology_controllers",
        "ensure_infrastructure_running",
        "sync_topology_infrastructure_to_consul",
        "ensure_topology_isolated_infra",
    ):
        monkeypatch.setattr(orchestrator, name, lambda *a, **k: {})
    return orchestrator


def start(app, client, status="stopped"):
    app.grpc_client_manager.clients["t1"] = client
    app.active_emulations.set("t1", {"emulation_id": "emu-1", "status": status})
    answer = asyncio.run(
        app.start_emulation_endpoint(app.EmulationStartRequest(topology_id="t1"))
    )
    assert answer.success is True, "the start must stay tolerant"
    return answer, app.active_emulations.get("t1")


def test_complete_start(app):
    answer, record = start(app, Client(metadata()))
    assert answer.message == "Emulation started successfully"
    assert answer.warnings == []
    assert record["setup"]["status"] == "complete"
    assert (record["setup"]["device_count"], record["setup"]["link_count"]) == (1, 0)


def test_incomplete_start(app):
    answer, record = start(app, Client(INCOMPLETE))
    assert "successfully" not in answer.message
    assert "devices not created: h1" in answer.message
    assert answer.warnings == ["devices not created: h1"]
    assert record["setup"]["status"] == "incomplete"
    assert record["setup"]["missing_devices"] == ["h1"]


@pytest.mark.parametrize(
    "meta",
    [
        {"wifi_enabled": "False"},  # agent image from before the report
        RuntimeError("agent is gone"),
        {**metadata(), "missing_devices": "[broken"},
    ],
)
def test_unreadable_report_is_not_a_success(app, meta):
    answer, record = start(app, Client(meta))
    assert record["setup"]["status"] == "unknown"
    assert answer.warnings and "successfully" not in answer.message


def test_already_running_keeps_the_warning(app):
    client = Client(INCOMPLETE, running=True)
    app.docker_client = None
    answer, record = start(app, client, status="running")
    assert client.starts == 0
    assert answer.message.startswith("Emulation already running")
    assert answer.warnings == ["devices not created: h1"]
    assert record["setup"]["status"] == "incomplete"


def test_status_poll_refreshes_the_record(app):
    _, record = start(app, Client(metadata()))
    app.grpc_client_manager.clients["t1"].meta = INCOMPLETE
    asyncio.run(app.get_emulation_status("emu-1"))
    assert app.active_emulations.get("t1")["setup"]["status"] == "incomplete"


def test_restart_during_sync_records_the_report(app):
    start(app, Client(metadata()))
    client = Client(INCOMPLETE)
    asyncio.run(app.restart_emulation_with_topology("t1", TOPOLOGY, client=client))
    assert app.active_emulations.get("t1")["setup"]["missing_devices"] == ["h1"]


def test_sync_which_restarted_does_not_hide_the_report(app, monkeypatch):
    client = Client(INCOMPLETE)
    start(app, client)

    async def failed_sync(*args, **kwargs):
        return False

    monkeypatch.setattr(app, "sync_device_to_emulation", failed_sync)
    answer = asyncio.run(app.sync_emulation("t1"))
    assert "successfully" not in answer["message"]
    assert answer["warnings"] == ["devices not created: h1"]


class Stub:
    """Agent whose Docker containers fail to start."""

    def __init__(self, docker_works):
        self.docker_works = docker_works
        self.hosts = []

    def AddDockerContainer(self, request, timeout=None):
        if not self.docker_works:
            raise RuntimeError("image not found")
        return SimpleNamespace(success=True, message="")

    def AddHost(self, request, timeout=None):
        self.hosts.append(request)
        return SimpleNamespace(success=True, message="")


@pytest.mark.parametrize("docker_works", [True, False])
def test_docker_fallback_is_in_the_answer_and_the_record(app, docker_works):
    client = Client(metadata())
    start(app, client)
    client.stub = Stub(docker_works)
    if not docker_works:
        client.meta = metadata("incomplete", ["w"], docker_fallback_devices=["d1"])
    body = app.EmulationRuntimeAddDeviceRequest(
        topology_id="t1", name="d1", device_type="docker"
    )
    answer = asyncio.run(app.add_runtime_device(body))
    assert answer["success"] is True
    assert answer["docker_fallback"] is (not docker_works)
    assert answer["warnings"] == (
        [] if docker_works else ["d1 runs as a plain host instead of a Docker container"]
    )
    setup = app.active_emulations.get("t1")["setup"]
    assert setup["docker_fallback_devices"] == ([] if docker_works else ["d1"])


class LiveStub:
    """Agent which builds whatever it is asked for and keeps the requests."""

    def __init__(self):
        self.requests = []

    def _add(self, request, timeout=None):
        self.requests.append(request)
        return SimpleNamespace(success=True, message="")

    AddHost = AddSwitch = AddRouter = AddAccessPoint = AddStation = _add
    AddDockerContainer = _add


def live_add(app, kind, **properties):
    client = Client(metadata())
    start(app, client)
    client.stub = LiveStub()
    body = app.EmulationRuntimeAddDeviceRequest(
        topology_id="t1", name="d1", device_type=kind, properties=properties
    )
    answer = asyncio.run(app.add_runtime_device(body))
    assert answer["success"] is True, "the live add must stay tolerant"
    return answer, client.stub.requests[0]


@pytest.mark.parametrize("flag", [True, "true", "1", " Yes "])
@pytest.mark.parametrize("kind", ["host", "switch", "router", "accesspoint"])
def test_live_device_asked_for_as_container_is_not_one(app, kind, flag):
    answer, request = live_add(app, kind, dockerized=flag)
    assert answer["docker_fallback"] is True
    assert answer["warnings"] == [f"d1 runs as a plain {kind} instead of a Docker container"]
    assert request.params["docker_fallback"] == "true", "the agent reports it as well"


@pytest.mark.parametrize("kind", ["ap", "p4switch", "sta", "controller"])
def test_live_type_which_becomes_a_plain_host(app, kind):
    answer, request = live_add(app, kind)
    assert answer["warnings"] == [
        f"d1 runs as a plain host, a running emulation cannot add a device of type {kind}"
    ]
    assert answer["docker_fallback"] is False
    assert "docker_fallback" not in request.params


def test_live_container_of_an_unsupported_type_gives_both_warnings(app):
    answer, _ = live_add(app, "ap", dockerized=True)
    assert len(answer["warnings"]) == 2
    assert answer["warnings"][1] == "d1 runs as a plain host instead of a Docker container"
    assert answer["docker_fallback"] is True


@pytest.mark.parametrize(
    "kind, properties",
    [
        ("host", {}),
        ("host", {"dockerized": False}),
        ("station", {"dockerized": "false"}),
        # The agent builds every live station as a container (DockerSta).
        ("station", {"dockerized": True}),
        ("docker", {"dockerized": True}),
        ("container", {}),
        # Left over from an earlier emulation: it says nothing about this device.
        ("host", {"docker_fallback": "true"}),
        ("docker", {"docker_fallback": "true"}),
    ],
)
def test_live_device_as_requested_has_no_warning(app, kind, properties):
    answer, request = live_add(app, kind, **properties)
    assert (answer["warnings"], answer["docker_fallback"]) == ([], False)
    assert "docker_fallback" not in request.params
