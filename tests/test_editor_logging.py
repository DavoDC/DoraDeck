"""Editor log hygiene: successful polled GETs stay out of editor.log, errors and non-GET requests still land in it."""
from test_doradeck_edit import CAMERA, call
from test_handler_hardening import start_custom


def test_a_successful_polled_get_is_not_written_to_the_log(tmp_path, capsys):
    s = start_custom(tmp_path, CAMERA)
    try:
        capsys.readouterr()  # drop anything written during setup
        status, _, _ = call(s, "GET", "/api/state")
        assert status == 200
        status, _, _ = call(s, "GET", "/no-such-path")
        assert status == 404
        err = capsys.readouterr().err
        assert "GET /api/state 200" not in err, err  # the polled 200 is noise and must not grow the log
        assert "GET /no-such-path" in err, err  # an error still logs
    finally:
        s.shutdown()
        s.server_close()
