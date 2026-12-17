"""Shared by every test file.

Makes `import app.*` work when pytest is run from the backend/ directory, and
provides the one fake Gemini, so no test ever spends real AI quota.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from google.genai import errors  # noqa: E402

from app import gemini  # noqa: E402


class FakeTime:
    """A clock that moves only when someone waits, so the tests never really do."""

    def __init__(self):
        self.now = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeGemini:
    """Stands in for the network: gives a canned answer, or fails per model.

    A failure repeats for ever. In a list, each one happens once, and after the
    last of them the model answers.
    """

    def __init__(self, text, failures, clock):
        self.text, self.failures, self.clock = text, failures, clock
        self.busy_takes = 0         # seconds an overloaded model needs to say so
        self.calls, self.limits, self.prompt = [], [], None
        self.models = self          # the SDK spells it client.models.generate_content

    def generate_content(self, *, model, contents, config):
        limit = config.http_options.timeout / 1000
        self.calls.append(model)
        self.limits.append(limit)
        self.prompt = contents
        failure = self.failures.get(model)
        if isinstance(failure, list):
            failure = failure.pop(0) if failure else None
        if isinstance(failure, Exception):
            self.clock.now += limit             # silence lasts as long as we listen
            raise failure
        if failure:                 # an HTTP status: the SDK has one class per family
            self.clock.now += min(self.busy_takes, limit)
            kind = errors.ServerError if failure >= 500 else errors.ClientError
            raise kind(failure, {"error": {"message": "x"}})
        return type("Response", (), {"text": self.text})()


@pytest.fixture
def gemini_says(monkeypatch):
    """gemini_says(answer, {model: what goes wrong}) -> the fake, to inspect later."""
    def _set(answer, failures=None):
        text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        fake = FakeGemini(text, failures or {}, FakeTime())
        monkeypatch.setattr(gemini, "_client", lambda: fake)
        monkeypatch.setattr(gemini, "time", fake.clock)
        monkeypatch.setattr(gemini, "GEMINI_API_KEY", "test-key")
        return fake
    return _set
