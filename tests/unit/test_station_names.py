"""mn-wifi names a radio `<station>-wlan0`; Linux allows 15 characters.

A longer name makes the rename fail silently and the station never associates, so all
three places which name a station go through station_runtime_name.
"""

import asyncio
import hashlib
import time
from types import SimpleNamespace

import pytest

from conftest import AGENT_DIR, SERVICES

LONG = ["station-10", "station-100", "my-very-long-station-name", "İstasyon 12345"]
SHORT = ["sta1", "station-1", "Station 9", "9sta"]


def fits(name):
    return 0 < len(name) and len(f"{name}-wlan0") <= 15


@pytest.fixture
def grpc_client(orchestrator):
    import orchestrator_app.grpc_client as module

    return module


def start_name(module, display_name, kind="station", node_id="n1", **properties):
    client = module.gRPCClient()
    sent = {}

    class Stub:
        def StartEmulation(self, request, timeout=None):
            sent["request"] = request
            return SimpleNamespace(success=True, message="", emulation_id="e")

    client.stub = Stub()
    client.start_emulation(
        "t",
        {
            "nodes": [
                {
                    "id": node_id,
                    "name": display_name,
                    "device_type": kind,
                    "properties": properties,
                },
                {"id": "ap", "name": "ap1", "device_type": "ap"},
            ],
            "links": [{"source_node_id": node_id, "target_node_id": "ap"}],
        },
    )
    topology = sent["request"].topology
    name = topology.devices[0].name
    assert client.node_id_to_runtime[node_id] == name
    assert client.node_id_to_runtime[display_name] == name
    assert topology.links[0].node1 == name, "the link must follow the new name"
    return name


@pytest.mark.parametrize("name", LONG)
def test_start_path(grpc_client, name):
    assert fits(start_name(grpc_client, name))


@pytest.mark.parametrize("kind", ["sta", "Station"])
def test_start_path_type_spelling(grpc_client, kind):
    assert fits(start_name(grpc_client, "station-10", kind=kind))


def test_start_path_node_without_id_or_name(grpc_client):
    assert fits(grpc_client.runtime_device_name("0c4e", None, "station"))
    assert fits(grpc_client.runtime_device_name(None, None, "station"))


@pytest.mark.parametrize("kind", ["host", "ap", "switch"])
def test_other_devices_keep_their_ten_character_names(grpc_client, kind):
    assert start_name(grpc_client, "abcdefgh-1", kind=kind) == "abcdefgh-1"


@pytest.mark.parametrize(
    "name, runtime",
    [
        ("sta1", "sta1"),
        ("station-1", "station-1"),
        ("Station 9", "station-9"),
        ("9sta", "n9sta"),
    ],
)
def test_names_which_fit_do_not_change(grpc_client, name, runtime):
    assert start_name(grpc_client, name) == runtime


@pytest.mark.parametrize("flag", [True, "true", "1", "yes"])
def test_dockerized_station_keeps_its_name_at_start(grpc_client, flag):
    # The agent gives these their own short name, derived from this one.
    assert start_name(grpc_client, "station-10", dockerized=flag) == "station-10"


def test_many_long_names_stay_distinct(grpc_client):
    names = {
        start_name(grpc_client, f"station-{i}", node_id=f"n{i}")
        for i in range(10, 2010)
    }
    assert len(names) == 2000


def live_add(app, name, known=(), node_id="n1"):
    requests = []

    class Stub:
        def AddStation(self, request, timeout=None):
            requests.append(request)
            return SimpleNamespace(success=True, message="")

    client = SimpleNamespace(stub=Stub(), node_id_to_runtime=dict(known))
    device = {"id": node_id, "name": name, "type": "station", "properties": {}}
    got = asyncio.run(app.add_device_to_emulation("t", device, client=client))
    assert got == requests[0].name
    return got


@pytest.mark.parametrize("name", LONG + SHORT)
def test_live_path_agrees_with_the_start_path(orchestrator, grpc_client, name):
    got = live_add(orchestrator, name)
    assert fits(got)
    assert got == start_name(grpc_client, name)


def test_live_path_long_name_is_the_same_as_before(orchestrator):
    assert (
        live_add(orchestrator, "station-10")
        == "w" + hashlib.sha1(b"n1").hexdigest()[:8]
    )


@pytest.mark.parametrize("name", ["sta1", "sta12345", "station-10"])
def test_live_path_name_clash(orchestrator, name):
    first = live_add(orchestrator, name, node_id="")
    second = live_add(orchestrator, name, known={"other": first}, node_id="")
    assert fits(second) and second != first


@pytest.mark.parametrize("name", LONG + SHORT)
def test_docker_station_in_the_agent(agent, name):
    manager = agent.EmulationManager()
    manager.topology_id = "topo"
    got = manager._allocate_docker_runtime_name(name, kind="w")
    assert fits(got)
    old = "w" + hashlib.sha1(f"topo:{name}:w".encode()).hexdigest()[:8]
    assert got == old, "containers of running experiments keep their name"


def test_name_is_found_again_after_an_orchestrator_restart(grpc_client):
    """A caller which knows only the display name, with an empty name map."""

    class Client:
        node_id_to_runtime: dict = {}
        asked = 0
        names_read_at = float("-inf")

        def list_devices(self):
            self.asked += 1
            self.names_read_at = time.monotonic()
            self.node_id_to_runtime = {"station-10": "w12345678"}

    client = Client()
    assert grpc_client.resolve_runtime_name(None, "station-10", client) == "w12345678"
    assert grpc_client.resolve_runtime_name(None, "unknown-one", client)
    assert client.asked == 1

    client = Client()
    assert grpc_client.resolve_runtime_name(None, "sta1", client) == "sta1"
    assert client.asked == 0, "short names need no question"


def test_both_images_carry_the_same_function():
    copies = [
        SERVICES / "orchestrator" / "orchestrator_app" / "station_names.py",
        AGENT_DIR / "station_names.py",
    ]
    assert copies[0].read_bytes() == copies[1].read_bytes()


@pytest.mark.parametrize(
    "asked, known", [("Station-10", "station-10"), ("station 10", "Station-10")]
)
def test_name_is_found_however_it_is_written(grpc_client, asked, known):
    client = SimpleNamespace(
        node_id_to_runtime={known: "w12345678", "id-1": "w12345678"},
        names_read_at=time.monotonic(),
    )
    assert grpc_client.resolve_runtime_name(None, asked, client) == "w12345678"


def test_two_devices_written_alike_are_not_mixed_up(grpc_client):
    client = SimpleNamespace(
        node_id_to_runtime={"Station-10": "w1", "station 10": "w2"},
        names_read_at=time.monotonic(),
    )
    got = grpc_client.resolve_runtime_name(None, "station-10", client)
    assert got not in ("w1", "w2")
    assert grpc_client.resolve_runtime_name(None, "Station-10", client) == "w1"


@pytest.mark.parametrize("empty", [None, ""])
def test_empty_id_or_name_finds_no_device(grpc_client, empty):
    client = SimpleNamespace(
        node_id_to_runtime={"": "other", None: "other", "h1": "h1"},
        names_read_at=time.monotonic(),
    )
    assert grpc_client.resolve_runtime_name(empty, "h1", client) == "h1"
    assert grpc_client.resolve_runtime_name("id-9", empty, client) != "other"


def test_a_similar_name_is_used_only_after_the_agent_was_asked(grpc_client):
    client = SimpleNamespace(
        node_id_to_runtime={"Station-10": "d-aaaa"}, names_read_at=float("-inf")
    )

    def list_devices():
        client.node_id_to_runtime = {"Station-10": "d-aaaa", "B": "w99999999"}

    client.list_devices = list_devices
    assert grpc_client.resolve_runtime_name("B", "station-10", client) == "w99999999"


@pytest.mark.parametrize("asked", ["core-1", "station-10"])
def test_a_similar_name_is_not_used_when_the_agent_did_not_answer(grpc_client, asked):
    client = SimpleNamespace(
        node_id_to_runtime={"Core 1": "core-1-ab12", "Station-10": "d-aaaa"},
        names_read_at=float("-inf"),
        list_devices=lambda: None,
    )
    assert grpc_client.resolve_runtime_name("B", asked, client) not in ("core-1-ab12", "d-aaaa")


def test_an_id_is_not_taken_for_a_name(grpc_client):
    client = SimpleNamespace(
        node_id_to_runtime={"1": "h1"}, names_read_at=time.monotonic()
    )
    assert grpc_client.resolve_runtime_name(None, "n1", client) == "n1"
