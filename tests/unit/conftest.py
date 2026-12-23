"""Shared fixtures for the unit tests.

Nothing here talks to Docker, Mininet, Redis or Kafka: those modules are replaced
by small fakes and the gRPC stubs are generated into a temporary directory.
"""

import importlib
import importlib.util
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
AGENT_DIR = REPO / "emulation-container" / "grpc_agent"
BACKEND = REPO / "backend"
SERVICES = BACKEND / "services"

sys.dont_write_bytecode = True


def _module(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


@pytest.fixture(scope="session")
def protobufs(tmp_path_factory):
    pytest.importorskip("google.protobuf")
    out = tmp_path_factory.mktemp("proto")
    src = BACKEND / "proto"
    # In a child process: the protoc extension and protobuf's own do not mix.
    subprocess.run(
        [
            sys.executable,
            "-m",
            "grpc_tools.protoc",
            f"-I{src}",
            f"--python_out={out}",
            f"--grpc_python_out={out}",
            str(src / "emulation.proto"),
        ],
        check=True,
    )
    sys.path.insert(0, str(out))
    return importlib.import_module("emulation_pb2")


class FakeIntf:
    def __init__(self, name):
        self.name = name

    def MAC(self):
        return ""

    IP = MAC

    def isUp(self):
        return True


class FakeNode:
    # `iw dev <if> link` answer per node name; the default is a healthy station.
    iw_replies: dict = {}

    def __init__(self, name, **params):
        self.name = name
        self.params = params
        self.wintfs = {0: FakeIntf(f"{name}-wlan0")}
        self.commands = []

    def cmd(self, command, *args, **kwargs):
        self.commands.append(command)
        if command.startswith("iw dev"):
            reply = self.iw_replies.get(self.name, "Connected to 02:00:00:00:00:00")
            if isinstance(reply, list):
                reply = reply.pop(0) if len(reply) > 1 else reply[0]
            return reply
        return ""

    def IP(self):
        return "10.0.0.1"

    def intfList(self):
        return []

    def start(self, controllers):
        pass

    def setPosition(self, position):
        pass


class FakeNet:
    """The part of the Containernet API which the emulation manager calls."""

    fail_nodes: set = set()
    fail_links: set = set()
    fail_wifi_config = False
    rejects_wmediumd = False

    def __init__(self, **kwargs):
        if self.rejects_wmediumd and "wmediumd_mode" in kwargs:
            raise TypeError("unexpected keyword argument 'wmediumd_mode'")
        self.nameToNode = {}
        self.stations = []
        self.aps = []

    def _add(self, name, **params):
        if name in self.fail_nodes:
            raise RuntimeError(f"cannot create {name}")
        params.pop("cls", None)
        node = self.nameToNode[name] = FakeNode(name, **params)
        return node

    addHost = addSwitch = addDocker = _add

    def addStation(self, name, **params):
        node = self._add(name, **params)
        self.stations.append(node)
        return node

    def addAccessPoint(self, name, **params):
        node = self._add(name, **params)
        self.aps.append(node)
        return node

    def addController(self, **params):
        pass

    def addLink(self, node1, node2, **params):
        if frozenset((node1.name, node2.name)) in self.fail_links:
            raise RuntimeError("link failed")

    def get(self, name):
        return self.nameToNode[name]

    def configureWifiNodes(self):
        if self.fail_wifi_config:
            raise RuntimeError("hostapd failed")

    def setPropagationModel(self, **params):
        pass

    def build(self):
        pass

    start = stop = build


@pytest.fixture(scope="session")
def _agent_module(protobufs):
    class Node:
        def cmd(self, *args, **kwargs):
            return ""

    names = {
        n: type(n, (Node,), {})
        for n in (
            "Controller",
            "RemoteController",
            "OVSKernelSwitch",
            "Docker",
            "DockerSta",
            "DockerP4AP",
            "Host",
        )
    }
    _module("mininet")
    _module("mininet.node", Node=Node, **names)
    _module("mininet.cli", CLI=object)
    _module("mininet.log", setLogLevel=lambda level: None, info=print)
    _module("mininet.clean", cleanup=lambda: None)
    _module("mininet.net", Containernet=FakeNet)
    _module("mininet.link", Link=object, TCLink=object)
    _module("mn_wifi")
    _module("mn_wifi.link", WirelessLink=object)
    sys.path.insert(0, str(AGENT_DIR))
    return importlib.import_module("emulation_manager")


@pytest.fixture
def agent(_agent_module, monkeypatch, tmp_path):
    """The emulation_manager module on top of FakeNet; every knob is reset per test."""
    # The start path shells out to `docker rm` and `rfkill`: never on the test host.
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(_agent_module.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(_agent_module, "SNAPSHOT_AVAILABLE", False)
    monkeypatch.setattr(_agent_module, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(_agent_module, "STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(FakeNet, "fail_nodes", set())
    monkeypatch.setattr(FakeNet, "fail_links", set())
    monkeypatch.setattr(FakeNet, "fail_wifi_config", False)
    monkeypatch.setattr(FakeNet, "rejects_wmediumd", False)
    monkeypatch.setattr(FakeNode, "iw_replies", {})
    monkeypatch.delenv("CADUCEUS_WMEDIUMD", raising=False)
    monkeypatch.setenv("CADUCEUS_WIFI_ASSOC_TIMEOUT", "0.01")
    monkeypatch.setenv("CADUCEUS_MININET_CMD_LOCK_FILE", str(tmp_path / "lock"))
    _agent_module.FakeNet = FakeNet
    _agent_module.FakeNode = FakeNode
    return _agent_module


@pytest.fixture
def wmediumd_module(monkeypatch):
    """Make `mn_wifi` offer the realistic channel."""
    monkeypatch.setattr(
        sys.modules["mn_wifi.link"], "wmediumd", object, raising=False
    )
    monkeypatch.setitem(
        sys.modules,
        "mn_wifi.wmediumdConnector",
        types.SimpleNamespace(interference=object()),
    )


class FakeRedis(dict):
    def hget(self, key, field):
        return self.get(field)

    def hset(self, key, field, value):
        self[field] = value

    def hdel(self, key, field):
        self.pop(field, None)

    def hgetall(self, key):
        return dict(self)

    def hexists(self, key, field):
        return field in self


class _Sink:
    def __init__(self, *args, **kwargs):
        self.sent = []

    def publish(self, *args, **kwargs):
        self.sent.append(args)

    def send_message(self, *args, **kwargs):
        self.sent.append(args)
        return True

    def disconnect(self):
        pass


@pytest.fixture(scope="session")
def _orchestrator_module(protobufs):
    import docker

    def no_docker(*args, **kwargs):
        raise RuntimeError("no Docker in unit tests")

    original = docker.from_env
    docker.from_env = no_docker
    sys.path[:0] = [str(BACKEND), str(SERVICES / "orchestrator")]
    _module("shared.messaging.rabbitmq", RabbitMQPublisher=_Sink, RabbitMQConsumer=_Sink)
    _module("shared.utils.consul_client", ConsulClient=_Sink)
    try:
        return importlib.import_module("orchestrator_app.app")
    finally:
        docker.from_env = original


@pytest.fixture
def orchestrator(_orchestrator_module, monkeypatch):
    """orchestrator_app.app with an in-memory Redis and no Docker client."""
    app = _orchestrator_module
    monkeypatch.setattr(app.active_emulations, "client", FakeRedis())
    monkeypatch.setattr(app.grpc_client_manager, "clients", {})
    monkeypatch.setattr(app, "docker_client", None)
    return app


def load_service_module(name, path):
    """Import one service file under a private name."""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod
