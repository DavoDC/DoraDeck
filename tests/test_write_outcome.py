"""Write outcome wording: an HTTP error reply means not applied; a timeout or connection loss means the result is unknown. The post is always faked."""
import http.client
import io
import socket
import urllib.error

import pytest

import dreame_write as dw

CFG = {"url": "http://ha.invalid", "token": "t", "entity": "vacuum.dora_l40"}
UNKNOWN_WORDS = "result is unknown"


def _http_error(path, body=b"boom", code=500):
    return urllib.error.HTTPError(path, code, "HTTP error", {}, io.BytesIO(body))


def test_order_http_error_says_nothing_was_changed(tmp_path):
    def fake_post(path, body):
        raise _http_error(path)

    with pytest.raises(dw.WriteRefused) as info:
        dw.set_cleaning_sequence(CFG, [3, 1], {}, snapshot_dir=tmp_path, post=fake_post)
    msg = str(info.value)
    assert "Nothing was changed" in msg, msg
    assert "HTTPError" in info.value.detail


@pytest.mark.parametrize("exc", [
    TimeoutError("timed out"),
    socket.timeout("timed out"),
    urllib.error.URLError("connection refused"),
    urllib.error.URLError(socket.timeout("timed out")),
])
def test_order_timeout_or_connection_loss_says_result_unknown(tmp_path, exc):
    def fake_post(path, body):
        raise exc

    with pytest.raises(dw.WriteRefused) as info:
        dw.set_cleaning_sequence(CFG, [3, 1], {}, snapshot_dir=tmp_path, post=fake_post)
    msg = str(info.value)
    assert "Nothing was changed" not in msg, msg
    assert UNKNOWN_WORDS in msg, msg
    assert "check the robot" in msg.lower() and "reload" in msg.lower(), msg
    assert type(exc).__name__ in info.value.detail


@pytest.mark.parametrize("exc", [
    ConnectionResetError("connection reset by peer"),
    http.client.RemoteDisconnected("Remote end closed connection without response"),
    _http_error("/api", code=502),
    _http_error("/api", code=503),
    _http_error("/api", code=504),
])
def test_order_dropped_or_proxy_gateway_error_says_result_unknown(tmp_path, exc):
    """A read-time drop, or a 502/503/504 from a proxy, may still have been applied by Home Assistant."""
    def fake_post(path, body):
        raise exc

    with pytest.raises(dw.WriteRefused) as info:
        dw.set_cleaning_sequence(CFG, [3, 1], {}, snapshot_dir=tmp_path, post=fake_post)
    msg = str(info.value)
    assert "Nothing was changed" not in msg, msg
    assert UNKNOWN_WORDS in msg, msg
    assert type(exc).__name__ in info.value.detail


@pytest.mark.parametrize("code", [400, 401, 500])
def test_order_plain_http_refusal_says_nothing_was_changed(tmp_path, code):
    def fake_post(path, body):
        raise _http_error("/api", code=code)

    with pytest.raises(dw.WriteRefused) as info:
        dw.set_cleaning_sequence(CFG, [3, 1], {}, snapshot_dir=tmp_path, post=fake_post)
    msg = str(info.value)
    assert "Nothing was changed" in msg and UNKNOWN_WORDS not in msg, msg


def test_order_unknown_outcome_is_refused_not_silently_passed(tmp_path):
    def fake_post(path, body):
        raise TimeoutError("timed out")

    with pytest.raises(dw.WriteRefused):
        dw.set_cleaning_sequence(CFG, [3, 1], {}, snapshot_dir=tmp_path, post=fake_post)
    assert len(list(tmp_path.glob("order-*.json"))) == 1  # the undo record is still saved first


def test_clear_order_timeout_says_result_unknown(tmp_path):
    def fake_post(path, body):
        raise TimeoutError("timed out")

    with pytest.raises(dw.WriteRefused) as info:
        dw.clear_cleaning_order(CFG, {"2": 1}, snapshot_dir=tmp_path, post=fake_post)
    msg = str(info.value)
    assert "Nothing was changed" not in msg and UNKNOWN_WORDS in msg, msg
