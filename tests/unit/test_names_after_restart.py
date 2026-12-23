"""An orchestrator which restarted finds the devices of a running emulation again.

Its name map is empty at first and then fills in parts, so a missing name means nothing
until the agent was asked, and asking must not stop the event loop.
"""

import asyncio
import threading
from types import SimpleNamespace

import pytest

RUNTIME = "w12345678"
OTHER = {"id": "id-h", "name": "h1", "device_type": "host", "properties": {}}
STATION = {"id": "id-s", "name": "station-10", "device_type": "station", "properties": {}}
LINK = {"source_node_id": "id-h", "target_node_id": "id-s"}


class AgentStub:
    """The gRPC side of an emulation with one host and one station with a long name."""

    def __init__(self, pb):
        self.pb = pb
        self.devices = {
            "h1": ("host", {"node_id": "id-h", "display_name": "h1"}),
            RUNTIME: ("station", {"node_id": "id-s", "display_name": "station-10"}),
        }
        self.list_threads = []
        self.list_fails = False

    def _answer(self, *names):
        missing = [n for n in names if n not in self.devices]
        return SimpleNamespace(
            success=not missing, message=f"not found: {missing}", stdout="1", stderr="", exit_code=0
        )

    def ListDevices(self, request, timeout=None):
        import grpc

        self.list_threads.append(threading.get_ident())
        if self.list_fails:
            raise grpc.RpcError("agent is busy")
        return self.pb.ListDevicesResponse(
            devices=[
                self.pb.Device(name=name, type=kind, properties=properties)
                for name, (kind, properties) in self.devices.items()
                if request.device_type in ("", kind)
            ]
        )

    def UpdateDevice(self, request, timeout=None):
        for name, (_, properties) in self.devices.items():
            if properties["node_id"] == request.name:
                return self.pb.DeviceResponse(success=True, device=self.pb.Device(name=name))
        return self.pb.DeviceResponse(success=False)

    def AddHost(self, request, timeout=None):
        self.devices[request.name] = ("host", dict(request.params))
        return self._answer()

    def ExecuteCommand(self, request, timeout=None):
        return self._answer(request.device)

    def RemoveDevice(self, request, timeout=None):
        return self._answer(request.name)

    def AddLink(self, request, timeout=None):
        return self._answer(request.node1, request.node2)

    UpdateLink = RemoveLink = AddLink


@pytest.fixture
def world(orchestrator, protobufs, monkeypatch, tmp_path):
    import orchestrator_app.grpc_client as grpc_client

    app = orchestrator
    client = grpc_client.gRPCClient()
    client.stub = AgentStub(protobufs)
    app.grpc_client_manager.clients["t1"] = client
    names = {d["id"]: d["name"] for d in (OTHER, STATION)}

    async def name_of(topology_id, node_id):
        return names[node_id]

    monkeypatch.setattr(app, "get_node_name_from_id", name_of)
    monkeypatch.setattr(app._pcap_service, "storage_root", str(tmp_path))
    return SimpleNamespace(app=app, client=client, agent=client.stub)


async def execute(app):
    request = app.CommandExecuteRequest(topology_id="t1", device="station-10", command="true")
    return (await app.execute_command(request)).success


async def remove(app):
    return (await app.remove_runtime_device("station-10", "t1"))["success"]


async def runtime_link(app):
    body = app.EmulationRuntimeAddLinkRequest(topology_id="t1", node1="h1", node2="station-10")
    return (await app.add_runtime_link(body))["success"]


async def network_config(app):
    config = {"devices": [{"name": "station-10"}]}
    body = app.NetworkConfigApplyRequestBody(topology_id="t1", config=config)
    return (await app.apply_network_config(body)).success


async def capture(app):
    from orchestrator_core.schemas import PcapStartRequest

    start = next(
        r.endpoint for r in app._pcap_service.router().routes if r.path == "/api/pcap/start"
    )
    return (await start(PcapStartRequest(topology_id="t1", device="station-10")))["ok"]


async def add_link(app):
    return await app.add_link_to_emulation("t1", LINK)


async def remove_link(app):
    return await app.remove_link_from_emulation("t1", LINK)


async def sync_link(app):
    return await app.sync_link_to_emulation("t1", LINK)


ACTIONS = [
    execute,
    remove,
    runtime_link,
    network_config,
    capture,
    add_link,
    remove_link,
    sync_link,
]


def swapped(action):
    """The same action with the station as the first end of the link."""

    async def run(app):
        LINK.update(source_node_id="id-s", target_node_id="id-h")
        try:
            return await action(app)
        finally:
            LINK.update(source_node_id="id-h", target_node_id="id-s")

    return run


async def runtime_link_from_station(app):
    body = app.EmulationRuntimeAddLinkRequest(topology_id="t1", node1="station-10", node2="h1")
    return (await app.add_runtime_link(body))["success"]


async def add_without_type(app):
    device = {"id": "id-n", "name": "no-type-10", "type": "", "properties": {}}
    return bool(await app.add_device_to_emulation("t1", device))


async def filtered_list(app):
    await app.list_emulation_devices(device_type="host", topology_id="t1")


async def live_add(app):
    body = app.EmulationRuntimeAddDeviceRequest(topology_id="t1", name="h9", device_type="host")
    await app.add_runtime_device(body)


async def device_sync(app):
    assert await app.sync_device_to_emulation("t1", OTHER)


@pytest.mark.parametrize("before", [filtered_list, live_add, device_sync])
@pytest.mark.parametrize("action", ACTIONS)
def test_partly_filled_map(world, before, action):
    async def run():
        await before(world.app)
        assert world.client.node_id_to_runtime, "the map must be partly filled"
        return await action(world.app)

    assert asyncio.run(run()) is True


@pytest.mark.parametrize(
    "action",
    ACTIONS
    + [runtime_link_from_station, add_without_type]
    + [swapped(a) for a in (add_link, remove_link, sync_link)],
)
def test_the_question_does_not_run_on_the_event_loop(world, action):
    async def run():
        assert await action(world.app) is True
        return threading.get_ident()

    loop_thread = asyncio.run(run())
    assert world.agent.list_threads and loop_thread not in world.agent.list_threads


def test_sync_learns_the_name_from_the_agent(world):
    world.agent.list_fails = True  # nothing but the answer to the update is there
    assert asyncio.run(world.app.sync_device_to_emulation("t1", STATION)) is True
    assert world.client.node_id_to_runtime["station-10"] == RUNTIME
    assert world.client.node_id_to_runtime["id-s"] == RUNTIME


@pytest.mark.parametrize("action", [execute, sync_link])
def test_a_failed_question_is_asked_again(world, action):
    world.agent.list_fails = True
    assert asyncio.run(action(world.app)) is False
    world.agent.list_fails = False
    assert asyncio.run(action(world.app)) is True


def test_an_unknown_name_is_not_asked_for_every_command(world):
    world.agent.devices.clear()
    for _ in range(3):
        assert asyncio.run(execute(world.app)) is False
    assert len(world.agent.list_threads) == 1
    # The list may have been read while the agent was still building the network.
    world.agent.devices[RUNTIME] = ("station", {"node_id": "id-s", "display_name": "station-10"})
    world.client.names_read_at -= 60
    assert asyncio.run(execute(world.app)) is True


def test_a_filtered_list_is_not_the_whole_answer(world):
    asyncio.run(filtered_list(world.app))
    asyncio.run(execute(world.app))
    assert len(world.agent.list_threads) == 2


def test_no_question_after_the_own_start(world, protobufs):
    def start(request, timeout=None):
        return SimpleNamespace(success=True, message="", emulation_id="e")

    world.agent.StartEmulation = start
    world.client.start_emulation("t1", {"nodes": [OTHER], "links": []})
    assert asyncio.run(execute(world.app)) is False
    assert world.agent.list_threads == []
