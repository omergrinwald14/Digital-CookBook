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


class FakeGemini:
    """Stands in for the network: gives a canned answer, or fails per model."""

    def __init__(self, text, failures):
        self.text, self.failures = text, failures
        self.calls, self.prompt = [], None
        self.models = self          # the SDK spells it client.models.generate_content

    def generate_content(self, *, model, contents, config):
        self.calls.append(model)
        self.prompt = contents
        failure = self.failures.get(model)
        if isinstance(failure, Exception):
            raise failure
        if failure:                 # an HTTP status: the SDK has one class per family
            kind = errors.ServerError if failure >= 500 else errors.ClientError
            raise kind(failure, {"error": {"message": "x"}})
        return type("Response", (), {"text": self.text})()


@pytest.fixture
def gemini_says(monkeypatch):
    """gemini_says(answer, {model: what goes wrong}) -> the fake, to inspect later."""
    def _set(answer, failures=None):
        text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        fake = FakeGemini(text, failures or {})
        monkeypatch.setattr(gemini, "_client", lambda: fake)
        monkeypatch.setattr(gemini, "GEMINI_API_KEY", "test-key")
        return fake
    return _set
