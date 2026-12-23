"""Decision engine: who is named as the author of a reposition, and an honest /health."""

import asyncio
import queue
import threading
import time
import types
from pathlib import Path

import pytest

from conftest import BACKEND, REPO, SERVICES, _module, _Sink, load_service_module


class Consumer:
    def __init__(self, *args, **kwargs):
        self.running = False
        self.consumer_thread = None

    def register_callback(self, topic, callback):
        pass

    def start_consuming(self, blocking=False):
        self.running = True
        self.stop = threading.Event()
        self.consumer_thread = threading.Thread(target=self.stop.wait, daemon=True)
        self.consumer_thread.start()

    def disconnect(self):
        self.running = False
        self.stop.set()
        self.consumer_thread.join()


@pytest.fixture
def engine_module(monkeypatch):
    monkeypatch.syspath_prepend(str(BACKEND))
    _module("shared.messaging.kafka_consumer", CaduceusKafkaConsumer=Consumer)
    _module("shared.messaging.kafka_producer", CaduceusKafkaProducer=_Sink)
    mod = load_service_module(
        "decision_engine_under_test",
        SERVICES / "decision_engine" / "decision_engine_app" / "app.py",
    )
    monkeypatch.setattr(mod.ModelAssignments, "refresh", lambda self: None)
    yield mod
    mod.engine.stop()


def reposition(mod, monkeypatch, assigned):
    """Run the MANO loop on one weak-link sample and return the emitted action."""
    engine = mod.engine
    engine.assignments._by_task["mano_policy"] = mod.ModelInfo(
        task="mano_policy",
        model_id=assigned,
        name=assigned,
        algorithm="noop",
        framework="builtin",
        meta={},
    )
    sample = {
        "topology_id": "t",
        "device": "d",
        "features": {"rssi_dbm": -90, "anchor_x": 1, "anchor_y": 2, "anchor_z": 3},
    }

    class OneMessage:
        def get(self, timeout):
            if engine._running:
                engine._running = False
                return sample
            raise queue.Empty

    monkeypatch.setitem(engine._queues, "mano_policy", OneMessage())
    engine._running = True
    engine._mano_loop()
    return [args[1] for args in engine.producer.sent]


@pytest.mark.parametrize("assigned", ["ml_builtin_mano_noop", "ml_builtin_mano_proact"])
def test_reposition_is_not_attributed_to_the_assigned_policy(
    engine_module, monkeypatch, assigned
):
    (action,) = reposition(engine_module, monkeypatch, assigned)
    assert action["kind"] == "reposition"
    assert action["model"]["model_id"] == "builtin"
    assert action["model"]["name"] == "rssi_reposition"


def test_reposition_switch(engine_module, monkeypatch):
    monkeypatch.setattr(engine_module, "MANO_REPOSITION_ENABLED", False)
    assert reposition(engine_module, monkeypatch, "ml_builtin_mano_noop") == []


def test_compose_passes_the_switch_with_todays_default():
    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text())
    env = compose["services"]["decision-engine-service"]["environment"]
    assert "MANO_REPOSITION_ENABLED=${MANO_REPOSITION_ENABLED:-1}" in env


def test_noop_text_names_the_reposition():
    source = (SERVICES / "ai_gateway" / "ai_gateway_app" / "app.py").read_text()
    start = source.index('"id": "ml_builtin_mano_noop"')
    entry = source[start : source.index("}", start)]
    assert "Produces no MANO actions" not in entry
    assert "MANO_REPOSITION_ENABLED" in entry


def health(mod):
    response = types.SimpleNamespace(status_code=200)
    body = asyncio.run(mod.health(response))
    return response.status_code, body


def test_health_before_start_and_after_stop(engine_module):
    code, body = health(engine_module)
    assert (code, body["running"], body["status"]) == (503, False, "degraded")
    engine_module.engine.start()
    code, body = health(engine_module)
    assert (code, body["running"], body["status"]) == (200, True, "ok")
    engine_module.engine.stop()
    assert health(engine_module)[1]["running"] is False


def test_health_when_the_consumer_or_a_loop_died(engine_module):
    engine = engine_module.engine
    engine.start()
    engine._consumer.disconnect()
    code, body = health(engine_module)
    assert (code, body["running"]) == (503, False)
    assert body["stopped_threads"] == ["consumer"]

    engine._threads.append(threading.Thread(target=lambda: None, name="mano"))
    assert "mano" in health(engine_module)[1]["stopped_threads"]
