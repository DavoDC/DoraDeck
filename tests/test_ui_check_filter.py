"""The offline page check drops only the expected 503 from /api/live, never a 503 from another URL."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
import ui_check as u  # noqa: E402

LOAD_503 = "Failed to load resource: the server responded with a status of 503 (Service Unavailable)"


def test_503_on_api_live_is_expected_noise():
    assert u.is_expected_console_noise(LOAD_503, "http://localhost:4321/api/live") is True


def test_503_on_api_live_with_query_is_expected_noise():
    assert u.is_expected_console_noise(LOAD_503, "http://localhost:4321/api/live?t=1") is True


def test_503_on_api_state_is_a_problem():
    assert u.is_expected_console_noise(LOAD_503, "http://localhost:4321/api/state") is False


def test_503_with_no_url_is_a_problem():
    assert u.is_expected_console_noise(LOAD_503, "") is False


def test_other_error_on_api_live_is_a_problem():
    assert u.is_expected_console_noise("Uncaught TypeError: x is undefined", "http://localhost:4321/api/live") is False
