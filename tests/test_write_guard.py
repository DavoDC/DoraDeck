"""Room cleaning write: plain-language refusal when Home Assistant answers HTTP 500. The post is always faked."""
import io
import urllib.error

import pytest

import dreame_write as dw

CFG = {"entity": "vacuum.dora_l40", "url": "http://ha.invalid", "token": "t"}


def test_http_500_says_dora_has_no_stored_settings_for_the_room():
    def fake_post(path, body):
        raise urllib.error.HTTPError(path, 500, "Internal Server Error", {}, io.BytesIO(b"KeyError: 7"))

    with pytest.raises(dw.WriteRefused) as info:
        dw.set_room_cleaning(CFG, 7, suction=1, cycles=1, post=fake_post)
    msg = str(info.value)
    assert "no stored settings" in msg, msg
    assert msg.startswith("Saved in DoraDeck, but Dora has no stored settings for this room yet.")
    assert "Open the room once in the Dreame app, then try again." in msg
    assert "KeyError: 7" in info.value.detail and "http: 500" in info.value.detail
    assert "sent:" in info.value.detail and "'segment_id': [7]" in info.value.detail
