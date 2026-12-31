"""The Bambu client's MQTT link over a real socket, against a printer that never acknowledges a QoS 1 publish."""
import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest

from app.plugins.bambu import client as bambu
from app.plugins.bambu.client import BambuMQTTClient
from app.services import printer_setup
from tests.virtual_printers.fake_bambu_mqtt import VirtualBambuBroker, install
from tests.waiting import wait_until

CFG = {"ip_address": "127.0.0.1", "serial_number": "01P00A000000000", "access_code": "12345678"}
STOP = {"print": {"command": "stop", "sequence_id": "0"}}


async def _within(seconds, fn):
    """Run a blocking call on a daemon thread, so that a hang fails the test instead of freezing the suite."""
    done = threading.Event()
    threading.Thread(target=lambda: (fn(), done.set()), daemon=True).start()
    await wait_until(done.is_set, timeout=seconds, what="the call to return")


@pytest.fixture
def broker(monkeypatch):
    b = VirtualBambuBroker()
    install(monkeypatch, b)
    yield b
    b.close()


@pytest.fixture
async def client(broker):
    c = BambuMQTTClient(**CFG)
    c.connect()
    await wait_until(lambda: c.connected, what="MQTT login")
    yield c
    await _within(5, c.disconnect)


async def test_disconnect_returns_and_says_goodbye_when_the_printer_never_acknowledged(broker, client):
    await wait_until(lambda: broker.sessions[0], what="the status request")
    thread = client._client._thread
    await _within(5, client.disconnect)
    assert not client.connected
    await wait_until(lambda: broker.goodbyes == 1, what="DISCONNECT")
    await wait_until(lambda: not thread.is_alive(), what="the MQTT thread to end")


async def test_disconnect_is_bounded_when_the_mqtt_thread_cannot_stop(monkeypatch, client):
    monkeypatch.setattr(bambu, "_JOIN_TIMEOUT", 0.1)
    release = threading.Event()
    monkeypatch.setattr(client._client, "loop_stop", lambda: release.wait(30))    # e.g. stuck in a TLS handshake
    started = time.monotonic()
    client.disconnect()
    assert time.monotonic() - started < 5
    release.set()


async def test_a_late_message_or_login_does_not_revive_a_closed_client(client):
    paho = client._client
    client.disconnect()
    before = client.state
    report = SimpleNamespace(payload=json.dumps({"print": {"gcode_state": "RUNNING"}}).encode(), topic="")
    # What paho's thread does with a callback when a frame arrives after disconnect() gave up waiting for it.
    if paho.on_connect:
        paho.on_connect(paho, None, {}, 0)
    if paho.on_message:
        paho.on_message(paho, None, report)
    assert client.connected is False
    assert client.state is before and client.state.state != "RUNNING"


async def test_disconnect_ends_a_login_the_printer_never_answers(broker):
    broker.silent = True
    c = BambuMQTTClient(**CFG)
    c.connect()
    await wait_until(lambda: broker._conns, what="the TCP connection")
    thread = c._client._thread
    await _within(5, c.disconnect)
    await wait_until(lambda: not thread.is_alive(), what="the MQTT thread to end")


async def test_connection_test_of_a_reachable_printer_finishes(broker):
    done = threading.Event()
    out: list = []

    def run() -> None:
        out.append(asyncio.run(printer_setup.test_unsaved("bambu", CFG)))
        done.set()

    threading.Thread(target=run, daemon=True).start()
    await wait_until(done.is_set, timeout=15, what="the connection test")
    assert out[0].ok is True


async def test_a_reconnect_does_not_repeat_an_old_stop(broker, client):
    assert client.stop_print() is True
    await wait_until(lambda: STOP in broker.sessions[0], what="the stop")
    broker.drop()
    await wait_until(lambda: len(broker.sessions) == 2 and broker.sessions[1], timeout=15, what="the reconnect")
    client.pause_print()                                 # anything paho replays goes out before this
    await wait_until(lambda: any(p.get("print", {}).get("command") == "pause" for p in broker.sessions[1]), what="the pause")
    assert STOP not in broker.sessions[1]


async def test_commands_keep_flowing_past_the_in_flight_limit(broker, client):
    for _ in range(30):                                  # paho holds back everything after 20 unacknowledged messages
        client.pause_print()
    assert client.stop_print() is True
    await wait_until(lambda: STOP in broker.sessions[0], what="the stop")


async def test_a_command_while_the_link_is_down_is_refused_not_queued(broker, client):
    broker.close()
    await wait_until(lambda: client._client._sock is None, what="the drop")
    assert client.stop_print() is False
    assert client.set_chamber_light(True) is False
    assert not client._client._out_messages


async def test_an_acknowledging_printer_works_the_same(broker, client):
    broker.acks = True
    for _ in range(30):
        client.pause_print()
    assert client.stop_print() is True
    await wait_until(lambda: STOP in broker.sessions[0], what="the stop")
    await wait_until(lambda: client._client._inflight_messages == 0, what="the outbox to settle")
