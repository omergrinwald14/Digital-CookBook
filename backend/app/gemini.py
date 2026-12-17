"""The one place that talks to Google Gemini.

Three features need a language model: parser.py reads captions, recommender.py
matches recipes to a kitchen, nutrition.py estimates what is in a dish. All send
a prompt and want JSON back, so the API key, the client and the rule for a model
that can't answer (ask the next one, then everyone once more) live here once
instead of being copied into each of them.
"""

import json
import logging
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types

# When Gemini never replies, the SDK raises the error of the HTTP library it is
# built on: httpx2 in version 3 (what Render installs), httpx before that. Same
# names, unrelated classes, so catching the wrong one would catch nothing.
try:
    import httpx2 as httpx
except ImportError:
    import httpx

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

# For everything except importing. Deliberately not the importer's models: each
# model has its own free-tier quota, so nothing that uses these can eat up what
# importing recipes needs.
SPARE_MODELS = ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite")

# Render cuts a request at ~100s, and an import has used part of that on fetching
# the video before it gets here. So all the asking together must fit in this.
_GIVE_UP_AFTER_S = 60
# The longest wait for one answer, and the shortest limit Google agrees to: it
# rejects anything below 10s as a bad request.
_LONGEST_WAIT_S, _SHORTEST_WAIT_S = 40, 10
# How long to wait before asking everyone a second time. An overload on Google's
# side tends to pass quickly.
_PAUSE_S = 5

_log = logging.getLogger(__name__)

# Module-level singleton, same reasoning as storage.py's Supabase client:
# building a fresh client per call re-pays the TLS handshake and connection
# setup on every request, and throws away the connection afterwards.
_client_instance = None


class NoAnswerError(Exception):
    """Gemini gave no usable answer this time. Not a bug: trying again may work."""


def _client():
    """Return the shared Gemini client, creating it once on first use."""
    global _client_instance
    if _client_instance is None:
        # JSON mode exists only on v1beta; google-genai 3.x defaults to v1,
        # which rejects response_mime_type with a 400.
        # One attempt per call, because generate_json decides who is asked again.
        # Said out loud: Render installs the newest 3.x, and defaults change.
        _client_instance = genai.Client(
            api_key=GEMINI_API_KEY,
            http_options=types.HttpOptions(
                api_version="v1beta", retry_options=types.HttpRetryOptions(attempts=1)),
        )
    return _client_instance


def _ask(model: str, prompt: str, wait: float):
    """One model's answer as parsed JSON, or None if it was not valid JSON.

    WAIT is how many seconds it gets. The SDK's own errors are passed on.
    """
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        http_options=types.HttpOptions(timeout=int(wait * 1000)))
    response = _client().models.generate_content(model=model, contents=prompt, config=config)
    try:
        return json.loads(response.text or "")
    except json.JSONDecodeError:
        return None


def generate_json(prompt: str, models: tuple[str, ...]):
    """Send PROMPT to the first model that can take it; return its parsed JSON.

    If none of them can, they are all asked once more after a short pause. Only
    once, because every model has a small number of requests a day.

    Args:
        prompt: the full instruction (it has to ask for JSON).
        models: the models to try, best first. Each has its OWN free-tier
            quota, so a second one can answer when the first is used up.

    Returns:
        Whatever the JSON holds, or None if the answer was not valid JSON. The
        caller decides what a useless answer means for its own feature.

    Raises:
        NoAnswerError: every model is out of quota, overloaded or silent.
        errors.APIError: Gemini rejected the request itself, e.g. a bad key.
    """
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY is missing. Add it to backend/.env")

    give_up_at = time.monotonic() + _GIVE_UP_AFTER_S
    to_ask = list(models)
    for pause in (0, _PAUSE_S):             # two rounds, the second after a pause
        if not to_ask or give_up_at - time.monotonic() - pause < _SHORTEST_WAIT_S:
            break
        time.sleep(pause)
        for model in tuple(to_ask):
            wait = min(_LONGEST_WAIT_S, give_up_at - time.monotonic())
            if wait < _SHORTEST_WAIT_S:
                break
            try:
                return _ask(model, prompt, wait)
            except errors.APIError as e:
                # 5xx = trouble on Google's side, 429 = this model's quota is
                # used up: another model may still answer. Any other 4xx means
                # OUR request is wrong, and it would be for every model.
                if e.code < 500 and e.code != 429:
                    raise
                if e.code == 429:
                    to_ask.remove(model)    # a pause won't bring its quota back
                _log.warning("%s could not answer: %s", model, e)
            except httpx.TransportError as e:      # no reply, or not in time
                _log.warning("%s did not reply: %r", model, e)
    raise NoAnswerError(f"no answer from any of {models}")
