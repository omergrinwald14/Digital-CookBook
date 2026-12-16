"""What POST /import tells the caller.

The requests go through FastAPI itself, so routing, validation and status codes
are real. Only the database, the video service and Gemini are faked.
"""
from fastapi.testclient import TestClient

from app import main, parser

client = TestClient(main.app)


def test_importing_while_the_ai_is_busy_says_try_again_and_saves_nothing(monkeypatch, gemini_says):
    """A 5xx keeps a shared link in the phone's queue, which retries it later."""
    saved = []
    monkeypatch.setattr(main, "_resolve_source", lambda url: (url, lambda _: {"caption": "soup"}))
    monkeypatch.setattr(main, "find_recipe_by_url", lambda url, owner: None)
    monkeypatch.setattr(main, "list_tags", lambda owner: [])
    monkeypatch.setattr(main, "save_recipe", lambda recipe, owner: saved.append(recipe))
    gemini_says({}, {parser.MODEL: 503, parser.FALLBACK_MODEL: 429})
    reply = client.post("/import", json={"url": "https://example.com/reel"})
    assert (reply.status_code, reply.json()["detail"]) == (502, main.AI_NO_ANSWER)
    assert saved == []
