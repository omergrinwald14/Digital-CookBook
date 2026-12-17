"""When a model can't answer: who is asked next, for how long, and what is a real error.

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


@pytest.mark.parametrize("failure", [503, SILENT])
def test_when_nobody_answers_everyone_gets_a_second_chance(gemini_says, failure):
    """An overload often passes in seconds: trying again by hand used to work."""
    fake = gemini_says({"ok": True}, {"first": [503], "second": [failure]})
    assert gemini.generate_json("prompt", MODELS) == {"ok": True}
    assert fake.calls == ["first", "second", "first"]
    assert fake.clock.now >= gemini._PAUSE_S


def test_when_the_second_round_fails_too_the_caller_is_told(gemini_says):
    fake = gemini_says({"ok": True}, dict.fromkeys(MODELS, 503))
    with pytest.raises(gemini.NoAnswerError):
        gemini.generate_json("prompt", MODELS)
    assert fake.calls == ["first", "second", "first", "second"]


def test_a_model_without_quota_is_not_asked_again(gemini_says):
    fake = gemini_says({"ok": True}, {"first": 429, "second": [503]})
    assert gemini.generate_json("prompt", MODELS) == {"ok": True}
    assert fake.calls == ["first", "second", "second"]


def test_nobody_waits_for_a_quota_that_is_used_up(gemini_says):
    fake = gemini_says({"ok": True}, dict.fromkeys(MODELS, 429))
    with pytest.raises(gemini.NoAnswerError):
        gemini.generate_json("prompt", MODELS)
    assert (fake.calls, fake.clock.now) == (["first", "second"], 0)


@pytest.mark.parametrize("failure, busy_takes, gives_up_after", [
    (503, 1, 9),            # 1 + 1, the pause of 5, 1 + 1
    (503, 20, 60),          # 20 + 20, the pause, and the 15 that are left
    (503, 24, 48),          # 24 + 24, and no pause that would lead nowhere
    (SILENT, None, 60),     # 40, and the 20 that are left
])
def test_giving_up_always_beats_renders_cutoff(gemini_says, failure, busy_takes, gives_up_after):
    """Render drops a request at ~100s, and fetching a video can take 30 of them."""
    fake = gemini_says({}, dict.fromkeys(MODELS, failure))
    fake.busy_takes = busy_takes
    with pytest.raises(gemini.NoAnswerError):
        gemini.generate_json("prompt", MODELS)
    assert fake.clock.now == gives_up_after <= 100 - 30
    assert min(fake.limits) >= 10       # Google rejects a shorter one with a 400


def test_the_real_sdk_gives_up_on_a_server_that_never_replies(monkeypatch, tmp_path):
    """The only test that runs the real SDK, against a local server that stays silent.

    Version 3 of the SDK moved to another HTTP library, and so to another timeout
    error. A fake raises whatever we tell it to, so it would never notice that.
    Nor would it notice an SDK that repeats calls by itself, on our quota.
    """
    # From a Google Drive folder the SDK needs a minute to read its certificates.
    monkeypatch.setenv("SSL_CERT_FILE", shutil.copy(certifi.where(), tmp_path))
    monkeypatch.setattr(gemini, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(gemini, "_client_instance", None)
    monkeypatch.setattr(gemini, "_LONGEST_WAIT_S", 0.2)
    monkeypatch.setattr(gemini, "_SHORTEST_WAIT_S", 0.1)
    monkeypatch.setattr(gemini, "_PAUSE_S", 0)
    with socket.create_server(("127.0.0.1", 0)) as silent:
        port = silent.getsockname()[1]
        monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", f"http://127.0.0.1:{port}")
        with pytest.raises(gemini.NoAnswerError):
            gemini.generate_json("prompt", MODELS)
        silent.setblocking(False)
        for _ in range(2 * len(MODELS)):        # two rounds
            silent.accept()[0].close()
        with pytest.raises(BlockingIOError):    # and nobody called after that
            silent.accept()


def test_nothing_else_spends_the_importers_quota():
    assert not set(gemini.SPARE_MODELS) & {parser.MODEL, parser.FALLBACK_MODEL}
