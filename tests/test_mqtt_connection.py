"""The script has to start and regulate while the MQTT broker is not reachable (issue #287)."""
import logging
import socket
import threading
import time

import pytest

from config_provider import MqttHandler
from harness import load_script


def _wait_for(condition, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def closed_port():
    """A port that is reserved but refuses connections, because nothing listens on it."""
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        yield sock


def _create(kind, port):
    """Returns the object under test and its paho client."""
    if kind == 'handler':
        handler = MqttHandler('127.0.0.1', port, 'test', None, None, 'zeropower', None)
        return handler, handler.mqtt_client
    powermeter = load_script().MqttPowermeter('127.0.0.1', port, 'power/in')
    return powermeter, powermeter.client


def _accept_one_client(sock):
    """Just enough of a broker: accept the connection and answer CONNECT with CONNACK."""
    sock.listen()

    def serve():
        connection, _ = sock.accept()
        with connection:
            connection.recv(1024)
            connection.sendall(b'\x20\x02\x00\x00')
            while connection.recv(1024):
                pass

    threading.Thread(target=serve, daemon=True).start()


def _unreachable_warnings(caplog):
    return [r for r in caplog.records if r.levelno == logging.WARNING and 'is not reachable' in r.getMessage()]


@pytest.mark.parametrize('kind', ['handler', 'powermeter'])
def test_starts_without_broker_and_connects_later(kind, closed_port, caplog):
    _, client = _create(kind, closed_port.getsockname()[1])
    try:
        # a second failed attempt must not be logged again
        assert _wait_for(lambda: _unreachable_warnings(caplog))
        time.sleep(1.5)
        assert len(_unreachable_warnings(caplog)) == 1
        assert not client.is_connected()

        _accept_one_client(closed_port)
        assert _wait_for(client.is_connected)
    finally:
        client.disconnect()
        client.loop_stop()


@pytest.mark.parametrize('broker, port', [(None, 1883), ('', 1883), ('127.0.0.1', 0)])
def test_invalid_broker_settings_still_stop_the_start(broker, port):
    with pytest.raises(ValueError):
        MqttHandler(broker, port, 'test', None, None, 'zeropower', None)
