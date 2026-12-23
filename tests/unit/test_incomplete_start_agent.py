"""An emulation which is not the requested one must not be reported as a clean start."""

import json

import pytest


def device(pb, name, kind, **properties):
    return pb.Device(
        name=name, type=kind, properties={k: str(v) for k, v in properties.items()}
    )


def wifi_topology(pb):
    return pb.TopologyDefinition(
        devices=[
            device(pb, "h1", "host", display_name="Host 1"),
            device(pb, "s1", "switch"),
            device(pb, "ap1", "ap", ssid="net"),
            device(pb, "sta1", "station", ssid="net", display_name="Station 1"),
        ],
        links=[pb.Link(node1="h1", node2="s1"), pb.Link(node1="s1", node2="ap1")],
    )


def start(agent, topology):
    manager = agent.EmulationManager()
    result = manager.start_emulation("topo", topology, {})
    assert result["success"] is True, "the start must stay tolerant"
    return result, manager.get_status(result["emulation_id"])["metadata"], manager


def test_complete_start_is_plain_success(agent, protobufs):
    result, meta, _ = start(agent, wifi_topology(protobufs))
    assert result["message"] == "Emulation started successfully"
    assert meta["setup_status"] == "complete"
    assert json.loads(meta["setup_warnings"]) == []
    assert meta["wireless_channel"] == "ideal"
    assert all(isinstance(v, str) for v in meta.values()), "map<string, string>"


def test_wired_topology_has_no_wireless_channel(agent, protobufs):
    pb = protobufs
    topo = pb.TopologyDefinition(devices=[device(pb, "h1", "host")])
    _, meta, _ = start(agent, topo)
    assert (meta["wireless_channel"], meta["setup_status"]) == ("none", "complete")


def test_missing_device_and_its_link(agent, protobufs):
    agent.FakeNet.fail_nodes = {"h1"}
    result, meta, _ = start(agent, wifi_topology(protobufs))
    assert json.loads(meta["missing_devices"]) == ["Host 1"]
    assert json.loads(meta["missing_links"]) == ["Host 1 <-> s1"]
    assert meta["setup_status"] == "incomplete"
    assert "successfully" not in result["message"]
    assert "Host 1" in result["message"]


def test_link_exception_is_a_missing_link(agent, protobufs):
    agent.FakeNet.fail_links = {frozenset(("s1", "ap1"))}
    result, meta, _ = start(agent, wifi_topology(protobufs))
    assert json.loads(meta["missing_links"]) == ["s1 <-> ap1"]
    assert "successfully" not in result["message"]


def test_two_devices_with_one_name_are_not_two_devices(agent, protobufs):
    pb = protobufs
    topo = pb.TopologyDefinition(
        devices=[device(pb, "h1", "host"), device(pb, "h1", "host")]
    )
    _, meta, _ = start(agent, topo)
    assert json.loads(meta["missing_devices"]) == ["h1"]


@pytest.mark.parametrize("failing, missing", [({1}, ["h1"]), ({2}, ["h1"]), ({1, 2}, ["h1", "h1"])])
def test_two_devices_with_one_name_and_a_failure(
    agent, protobufs, monkeypatch, failing, missing
):
    pb = protobufs
    build = agent.FakeNet.addHost
    calls = []

    def flaky(self, name, **params):
        calls.append(name)
        if len(calls) in failing:
            raise RuntimeError("cannot create it")
        return build(self, name, **params)

    monkeypatch.setattr(agent.FakeNet, "addHost", flaky)
    topo = pb.TopologyDefinition(
        devices=[device(pb, "h1", "host"), device(pb, "h1", "host")]
    )
    _, meta, _ = start(agent, topo)
    assert json.loads(meta["missing_devices"]) == missing


@pytest.mark.parametrize("dockerized", [True, False])
def test_old_fallback_mark_in_the_topology_is_not_a_fallback(agent, protobufs, dockerized):
    pb = protobufs
    host = device(pb, "d1", "host", dockerized=dockerized, docker_fallback="true")
    _, meta, _ = start(agent, pb.TopologyDefinition(devices=[host]))
    assert json.loads(meta["docker_fallback_devices"]) == []
    assert meta["setup_status"] == "complete"


@pytest.mark.parametrize("reply", ["Not connected.", "command failed: No such device (-19)"])
@pytest.mark.parametrize("realistic", [False, True])
def test_unassociated_station(
    agent, protobufs, wmediumd_module, monkeypatch, reply, realistic
):
    if realistic:
        monkeypatch.setenv("CADUCEUS_WMEDIUMD", "1")
    agent.FakeNode.iw_replies = {"sta1": reply}
    result, meta, _ = start(agent, wifi_topology(protobufs))
    assert json.loads(meta["unassociated_stations"]) == ["Station 1"]
    assert meta["setup_status"] == "incomplete"
    assert "Station 1" in result["message"]


def test_slow_association_is_not_a_false_alarm(agent, protobufs):
    agent.FakeNode.iw_replies = {"sta1": ["Not connected.", "Connected to 02:00"]}
    _, meta, _ = start(agent, wifi_topology(protobufs))
    assert meta["setup_status"] == "complete"


def test_association_which_cannot_be_read_is_unknown(agent, protobufs):
    agent.FakeNode.iw_replies = {"sta1": "bash: iw: command not found"}
    result, meta, _ = start(agent, wifi_topology(protobufs))
    assert json.loads(meta["unassociated_stations"]) == []
    assert json.loads(meta["unverified_stations"]) == ["Station 1"]
    assert meta["setup_status"] == "unknown"
    assert "successfully" not in result["message"]


def test_station_without_any_access_point_built(agent, protobufs):
    agent.FakeNet.fail_nodes = {"ap1"}
    agent.FakeNode.iw_replies = {"sta1": "Not connected."}
    _, meta, _ = start(agent, wifi_topology(protobufs))
    assert json.loads(meta["missing_devices"]) == ["ap1"]
    assert json.loads(meta["unassociated_stations"]) == ["Station 1"]


def test_adhoc_stations_have_nothing_to_associate_to(agent, protobufs):
    pb = protobufs
    agent.FakeNode.iw_replies = {"sta1": "Not connected."}
    topo = pb.TopologyDefinition(devices=[device(pb, "sta1", "station")])
    _, meta, _ = start(agent, topo)
    assert meta["setup_status"] == "complete"


@pytest.mark.parametrize("why", ["module missing", "build rejects it"])
def test_fallback_to_the_ideal_channel(
    agent, protobufs, monkeypatch, request, why
):
    monkeypatch.setenv("CADUCEUS_WMEDIUMD", "1")
    if why == "build rejects it":
        request.getfixturevalue("wmediumd_module")
        agent.FakeNet.rejects_wmediumd = True
    result, meta, _ = start(agent, wifi_topology(protobufs))
    assert meta["wireless_channel_requested"] == "wmediumd"
    assert meta["wireless_channel"] == "ideal"
    assert meta["setup_status"] == "incomplete"
    assert "ideal" in result["message"]


def test_realistic_channel_as_requested(agent, protobufs, monkeypatch, wmediumd_module):
    monkeypatch.setenv("CADUCEUS_WMEDIUMD", "1")
    _, meta, _ = start(agent, wifi_topology(protobufs))
    assert (meta["wireless_channel"], meta["setup_status"]) == ("wmediumd", "complete")


def test_build_without_wifi_support(agent, protobufs, monkeypatch):
    monkeypatch.delattr(agent.FakeNet, "configureWifiNodes")
    result, meta, _ = start(agent, wifi_topology(protobufs))
    assert meta["wireless_channel"] == "wired"
    assert meta["setup_status"] == "incomplete"


def test_failed_wifi_configuration_leaves_the_channel_unknown(agent, protobufs):
    agent.FakeNet.fail_wifi_config = True
    _, meta, _ = start(agent, wifi_topology(protobufs))
    assert meta["wireless_channel"] == "unknown"
    assert meta["setup_status"] == "incomplete"


def test_report_belongs_to_one_start(agent, protobufs):
    agent.FakeNet.fail_nodes = {"h1"}
    _, _, manager = start(agent, wifi_topology(protobufs))
    manager.stop_emulation(manager.emulation_id)
    agent.FakeNet.fail_nodes = set()
    result = manager.start_emulation("topo", wifi_topology(protobufs), {})
    meta = manager.get_status(result["emulation_id"])["metadata"]
    assert meta["setup_status"] == "complete"


@pytest.mark.parametrize("live", [True, False])
def test_docker_device_running_as_plain_host(agent, protobufs, live):
    pb = protobufs
    topo = wifi_topology(pb)
    if not live:
        # `_add_device` has no branch for this type and builds a plain host.
        topo.devices.append(device(pb, "d1", "docker", display_name="Worker"))
    _, _, manager = start(agent, topo)
    if live:
        manager.devices["d1"] = {
            "type": "host",
            "node": None,
            "properties": {"docker_fallback": "true", "display_name": "Worker"},
        }
    meta = manager.get_status(manager.emulation_id)["metadata"]
    assert json.loads(meta["docker_fallback_devices"]) == ["Worker"]
    assert meta["setup_status"] == "incomplete"
    del manager.devices["d1"]
    meta = manager.get_status(manager.emulation_id)["metadata"]
    assert json.loads(meta["docker_fallback_devices"]) == []
