"""When a model can't answer: who is asked next, and what counts as a real error.

Everything that asks Gemini goes through generate_json, so the rule is tested
here once for all of it.
"""
import shutil
import socket

import certifi
import pytest
from google.genai import errors

from app import gemini, parser

MODELS = ("first", "second")
SILENT = gemini.httpx.ReadTimeout("no reply in time")
CUT_OFF = gemini.httpx.RemoteProtocolError("connection closed")


@pytest.mark.parametrize("failure", [429, 500, 503, 504, SILENT, CUT_OFF])
def test_when_a_model_cannot_answer_the_next_one_does(gemini_says, failure):
    fake = gemini_says({"ok": True}, {"first": failure})
    assert gemini.generate_json("prompt", MODELS) == {"ok": True}
    assert fake.calls == ["first", "second"]


@pytest.mark.parametrize("code", [400, 403, 404])
def test_a_request_gemini_rejects_is_a_real_error(gemini_says, code):
    """A bad key or prompt is our bug. Asking around would only hide it."""
    fake = gemini_says({"ok": True}, {"first": code})
    with pytest.raises(errors.APIError):
        gemini.generate_json("prompt", MODELS)
    assert fake.calls == ["first"]


def test_when_nobody_answers_the_caller_is_told(gemini_says):
    fake = gemini_says({"ok": True}, {"first": 503, "second": SILENT})
    with pytest.raises(gemini.NoAnswerError):
        gemini.generate_json("prompt", MODELS)
    assert fake.calls == ["first", "second"]


def test_the_real_sdk_gives_up_on_a_server_that_never_replies(monkeypatch, tmp_path):
    """The only test that runs the real SDK, against a local server that stays silent.

    Version 3 of the SDK moved to another HTTP library, and so to another timeout
    error. A fake raises whatever we tell it to, so it would never notice that.
    """
    # From a Google Drive folder the SDK needs a minute to read its certificates.
    monkeypatch.setenv("SSL_CERT_FILE", shutil.copy(certifi.where(), tmp_path))
    monkeypatch.setattr(gemini, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(gemini, "_client_instance", None)
    monkeypatch.setattr(gemini, "_TIMEOUT_MS", 200)
    with socket.create_server(("127.0.0.1", 0)) as silent:
        port = silent.getsockname()[1]
        monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", f"http://127.0.0.1:{port}")
        with pytest.raises(gemini.NoAnswerError):
            gemini.generate_json("prompt", MODELS)


def test_nothing_else_spends_the_importers_quota():
    assert not set(gemini.SPARE_MODELS) & {parser.MODEL, parser.FALLBACK_MODEL}


@pytest.mark.parametrize("models", [(parser.MODEL, parser.FALLBACK_MODEL), gemini.SPARE_MODELS])
def test_waiting_for_every_model_still_beats_renders_cutoff(models):
    """Render drops a request at ~100s. A third model would need a shorter wait."""
    assert len(models) * gemini._TIMEOUT_MS < 100_000
