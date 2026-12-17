"""What the endpoints that ask Gemini tell the caller.

The requests go through FastAPI itself, so routing, validation and status codes
are real. Only the database, the video service and Gemini are faked.
"""
import pytest
from fastapi.testclient import TestClient

from app import gemini, main, parser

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
    gemini_says(RICE_FITS, dict.fromkeys(gemini.SPARE_MODELS, 503))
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


# ---- POST /recipes/{id}/nutrition ------------------------------------------

RICE_TABLE = {"servings": 2, "items": {"0": {"grams": 200, "protein": 7, "carbs": 80, "fat": 1}}}


@pytest.fixture
def saved(monkeypatch):
    """One rice recipe of Dana's, in a pretend database that remembers its nutrition."""
    row = {**RICE, "steps": None, "nutrition": None}

    def get_recipe(recipe_id, *, owner):
        if (recipe_id, owner) != (1, "dana@example.com"):
            raise LookupError
        return row

    monkeypatch.setattr(main, "get_recipe", get_recipe)
    monkeypatch.setattr(main, "save_nutrition",
                        lambda recipe_id, nutrition, *, owner: row.update(nutrition=nutrition))
    return row


def _ask_nutrition(recipe_id=1, user="dana@example.com"):
    return client.post(f"/recipes/{recipe_id}/nutrition", headers={"X-User": user})


def test_nutrition_is_estimated_once_and_then_remembered(saved, gemini_says):
    fake = gemini_says(RICE_TABLE)
    first, second = _ask_nutrition(), _ask_nutrition()
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json() == saved["nutrition"]
    assert len(fake.calls) == 1


def test_editing_the_recipe_leads_to_a_new_estimate(saved, gemini_says):
    fake = gemini_says(RICE_TABLE)
    _ask_nutrition()
    saved["nutrition"] = None           # what update_recipe does, see test_nutrition.py
    _ask_nutrition()
    assert len(fake.calls) == 2


@pytest.mark.parametrize("who", [{"user": "someone@else.com"}, {"recipe_id": 2}])
def test_the_nutrition_of_a_recipe_that_is_not_yours_is_not_found(saved, gemini_says, who):
    fake = gemini_says(RICE_TABLE)
    assert _ask_nutrition(**who).status_code == 404
    assert fake.calls == []


@pytest.mark.parametrize("ingredients", [None, []])
def test_without_ingredients_there_is_nothing_to_estimate(saved, gemini_says, ingredients):
    saved["ingredients"] = ingredients
    fake = gemini_says(RICE_TABLE)
    assert _ask_nutrition().status_code == 400
    assert fake.calls == []


def test_a_short_overload_goes_unnoticed(saved, gemini_says):
    gemini_says(RICE_TABLE, {model: [503] for model in gemini.SPARE_MODELS})
    assert _ask_nutrition().status_code == 200
    assert saved["nutrition"]["servings"] == 2


@pytest.mark.parametrize("answer, failures", [
    (RICE_TABLE, dict.fromkeys(gemini.SPARE_MODELS, 503)),      # nobody answers
    ({"servings": 2, "items": {}}, {}),                         # an answer with a hole in it
])
def test_a_failed_estimate_says_try_again_and_is_not_saved(saved, gemini_says, answer, failures):
    gemini_says(answer, failures)
    reply = _ask_nutrition()
    assert (reply.status_code, reply.json()["detail"]) == (502, main.AI_NO_ANSWER)
    assert saved["nutrition"] is None
