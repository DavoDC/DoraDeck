"""keyed_cached: one slow key must not hold up another key, and one key still fetches once."""
import threading
import time

import doradeck_edit as ed


def test_slow_fetch_for_one_key_does_not_block_another_key():
    gate = threading.Event()
    entered = threading.Event()

    def source(key):
        if key == "a":
            entered.set()
            gate.wait(5)
        return "val-" + key

    get = ed.keyed_cached(source, ttl=60)
    a = threading.Thread(target=get, args=("a",), daemon=True)
    out = {}
    try:
        a.start()
        assert entered.wait(2), "the slow fetch for 'a' never started"
        b = threading.Thread(target=lambda: out.update(b=get("b")), daemon=True)
        b.start()
        b.join(2)
        assert not b.is_alive(), "get('b') waited behind the slow fetch for 'a'"
        assert out["b"] == "val-b"
    finally:
        gate.set()
        a.join(5)


def test_concurrent_calls_for_the_same_key_fetch_once():
    gate = threading.Event()
    entered = threading.Event()
    calls = []

    def source(key):
        calls.append(key)
        entered.set()
        gate.wait(5)
        return "val-" + key

    get = ed.keyed_cached(source, ttl=60)
    first = threading.Thread(target=get, args=("a",), daemon=True)
    second = threading.Thread(target=get, args=("a",), daemon=True)
    try:
        first.start()
        assert entered.wait(2), "the fetch for 'a' never started"
        second.start()
        time.sleep(0.2)  # give the second caller time to queue behind the first
        gate.set()
        first.join(5)
        second.join(5)
    finally:
        gate.set()
    assert calls == ["a"]
