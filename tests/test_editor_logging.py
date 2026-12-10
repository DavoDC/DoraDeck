"""Editor log hygiene: successful polled GETs stay out of editor.log, errors and non-GET requests still land in it."""
import doradeck_edit as ed
from test_doradeck_edit import CAMERA, call, csrf_of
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


def test_an_oversized_log_rotates_to_dot_one_and_the_original_name_is_gone(tmp_path):
    log = tmp_path / "editor.log"
    log.write_bytes(b"x" * (ed.LOG_MAX_BYTES + 1))
    assert ed.rotate_log(log) is True
    assert not log.exists()
    assert (tmp_path / "editor.log.1").stat().st_size == ed.LOG_MAX_BYTES + 1


def test_rotation_replaces_an_older_dot_one(tmp_path):
    log = tmp_path / "editor.log"
    log.write_bytes(b"x" * (ed.LOG_MAX_BYTES + 1))
    (tmp_path / "editor.log.1").write_text("older run", encoding="utf-8")
    assert ed.rotate_log(log) is True
    assert (tmp_path / "editor.log.1").stat().st_size == ed.LOG_MAX_BYTES + 1


def test_a_small_log_is_untouched(tmp_path):
    log = tmp_path / "editor.log"
    log.write_text("small\n", encoding="utf-8")
    assert ed.rotate_log(log) is False
    assert log.read_text(encoding="utf-8") == "small\n"
    assert not (tmp_path / "editor.log.1").exists()


def test_an_oserror_on_replace_does_not_raise(tmp_path, monkeypatch):
    log = tmp_path / "editor.log"
    log.write_bytes(b"x" * (ed.LOG_MAX_BYTES + 1))

    def locked(src, dst):
        raise PermissionError("file in use")

    monkeypatch.setattr(ed.os, "replace", locked)
    assert ed.rotate_log(log) is False  # a locked log stays where it is and startup goes on
    assert log.exists()


def test_a_browser_log_on_a_disk_error_still_answers_204(tmp_path):
    (tmp_path / "ui-errors.log").mkdir()  # the log cannot be written: its path is a directory
    s = start_custom(tmp_path, CAMERA)
    try:
        tok = csrf_of(s)
        status, _, out = call(s, "POST", "/__log", {"msg": "page broke"}, {"X-CSRF": tok})
        assert status == 204, out  # a disk error must not turn a browser error report into a 500
    finally:
        s.shutdown()
        s.server_close()
