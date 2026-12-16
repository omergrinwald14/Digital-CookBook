"""What POST /recommend and POST /import tell the caller.

The requests go through FastAPI itself, so routing, validation and status codes
are real. Only the database, the video service and Gemini are faked.
"""
import pytest
from fastapi.testclient import TestClient

from app import main, parser, recommender

client = TestClient(main.app)

RICE = {"id": 1, "title": "אורז לבן", "ingredients": [{"name": "אורז"}]}
RICE_FITS = {"recipes": [{"id": 1, "fit": 2, "items": {"0": "אורז"}}], "ideas": []}


@pytest.fixture
def opened(monkeypatch):
    """Everyone owns one rice recipe; the list collects whose cookbook was opened."""
    owners = []
    monkeypatch.setattr(main, "list_recipes", lambda *, owner: owners.append(owner) or [RICE])
    return owners


def test_recommending_searches_the_callers_own_cookbook(opened, gemini_says):
    fake = gemini_says(RICE_FITS)
    reply = client.post("/recommend", headers={"X-User": "Dana@Example.com"},
                        json={"have": "אורז", "wish": "משהו חם"})
    assert reply.status_code == 200
    assert [r["recipe"]["title"] for r in reply.json()["recipes"]] == ["אורז לבן"]
    assert opened == ["dana@example.com"]
    assert "HAVE: אורז" in fake.prompt and "making): משהו חם" in fake.prompt


@pytest.mark.parametrize("body", [{"have": "אורז"}, {"wish": "משהו חם"}, {"have": "", "wish": "מרק"}])
def test_one_of_the_two_fields_is_enough(opened, gemini_says, body):
    gemini_says(RICE_FITS)
    reply = client.post("/recommend", json=body)
    assert reply.status_code == 200
    assert [r["recipe"]["title"] for r in reply.json()["recipes"]] == ["אורז לבן"]


@pytest.mark.parametrize("have, status", [("", 400), (" \n", 400), ("א" * 1001, 422)])
def test_an_empty_form_or_a_wall_of_text_never_reaches_the_ai(opened, gemini_says, have, status):
    fake = gemini_says(RICE_FITS)
    assert client.post("/recommend", json={"have": have, "wish": " "}).status_code == status
    assert fake.calls == []


def test_recommending_while_the_ai_is_busy_says_try_again(opened, gemini_says):
    gemini_says(RICE_FITS, dict.fromkeys(recommender.MODELS, 503))
    reply = client.post("/recommend", json={"have": "אורז"})
    assert (reply.status_code, reply.json()["detail"]) == (502, main.AI_NO_ANSWER)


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
