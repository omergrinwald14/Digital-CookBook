"""The arithmetic behind a nutrition estimate, and what makes an answer unusable.

No real model is involved: every test hands in an answer a model could return.
"""
import pytest

from app import storage
from app.gemini import NoAnswerError
from app.nutrition import estimate_nutrition


def _food(grams, protein=0, carbs=0, fat=0):
    """A table entry as the model sends it: a weight, and values per 100 g."""
    return {"grams": grams, "protein": protein, "carbs": carbs, "fat": fat}


def _answer(*foods, servings=4):
    return {"servings": servings, "items": {str(n): f for n, f in enumerate(foods)}}


def _recipe(*names, steps=None):
    return {"id": 1, "title": "dinner", "ingredients": [{"name": n} for n in names], "steps": steps}


def test_the_dish_is_the_sum_of_its_ingredients(gemini_says):
    gemini_says(_answer(_food(300, protein=7, carbs=80, fat=1), _food(50, fat=100), servings=3))
    assert estimate_nutrition(_recipe("300 גרם אורז", "50 גרם שמן")) == {
        "servings": 3,
        "protein": 21,          # 300 g x 7 / 100
        "carbs": 240,
        "fat": 53,              # 3 from the rice, 50 from the oil
        "calories": 4 * 21 + 4 * 240 + 9 * 53,
        "no_amount": [],
    }


def test_the_model_sees_amounts_and_steps(gemini_says):
    """The steps tell what the list leaves out: "fry in 2 tablespoons of oil"."""
    fake = gemini_says(_answer(_food(40, carbs=70), _food(10)))
    estimate_nutrition({"title": "Cake", "steps": ["Bake it."], "ingredients": [
        {"quantity": 2, "unit": "כפות", "name": "סילאן"}, {"quantity": None, "unit": None, "name": "מלח"}]})
    for part in ("RECIPE: Cake", "[0] 2 כפות סילאן", "[1] מלח", "- Bake it.", "(2 entries)"):
        assert part in fake.prompt


# ---- which amounts were assumed --------------------------------------------

@pytest.mark.parametrize("ingredient, assumed", [
    ({"name": "נתחי פרגית"}, True),                     # the biggest guess there is
    ({"name": "שמנת 38%"}, True),                       # a number, but not an amount
    ({"name": "כבד עוף", "unit": "גרם"}, True),         # grams, but how many?
    ({"name": "פרגית", "quantity": 0.5, "unit": "קילו"}, False),
    ({"name": "2 כוסות עדשים שחורות"}, False),          # an edited recipe looks like this
    ({"name": "חצי מיכל שמנת"}, False),
    ({"name": "½ cup cream"}, False),
    ({"name": "rice", "unit": "Cup"}, False),
])
def test_an_amount_the_recipe_never_gives_is_reported(gemini_says, ingredient, assumed):
    gemini_says(_answer(_food(500, protein=20)))
    out = estimate_nutrition({**_recipe(), "ingredients": [ingredient]})
    assert out["no_amount"] == ([ingredient["name"]] if assumed else [])


def test_a_guess_that_hardly_matters_is_not_reported(gemini_says):
    gemini_says(_answer(_food(10), _food(5, carbs=50), _food(300, protein=20), _food(300, protein=20)))
    out = estimate_nutrition(_recipe("מלח", "פפריקה", "עוף", "עוף"))
    assert out["no_amount"] == ["עוף"]                  # listed twice, told once


# ---- answers that must not turn into numbers on the screen -----------------

def test_a_skipped_ingredient_spoils_the_estimate(gemini_says):
    """Without it the total is too low, and nothing on the screen would tell."""
    gemini_says(_answer(_food(300, carbs=80)))
    with pytest.raises(NoAnswerError):
        estimate_nutrition(_recipe("אורז", "שמן"))


@pytest.mark.parametrize("food", [
    _food(100, protein=50, carbs=50, fat=50),           # 150 g in 100 g
    _food(-5, fat=100), _food(100, fat=-1), _food(1_000_000, fat=1),
    _food("200", fat=1), _food(None, fat=1), _food(True, fat=1), _food(float("nan"), fat=1),
    {"grams": 100, "protein": 1, "carbs": 1}, "200 g", None,
])
def test_an_impossible_food_spoils_the_estimate(gemini_says, food):
    gemini_says(_answer(food))
    with pytest.raises(NoAnswerError):
        estimate_nutrition(_recipe("100 גרם אורז"))


@pytest.mark.parametrize("servings", [0, -1, None, "4-6", 5000])
def test_without_a_sensible_number_of_servings_there_is_no_estimate(gemini_says, servings):
    gemini_says(_answer(_food(100, carbs=80), servings=servings))
    with pytest.raises(NoAnswerError):
        estimate_nutrition(_recipe("100 גרם אורז"))


@pytest.mark.parametrize("garbage", ["", "not json", "[1, 2]", "null", "{}", '{"items": []}'])
def test_an_unreadable_answer_is_an_error(gemini_says, garbage):
    gemini_says(garbage)
    with pytest.raises(NoAnswerError):
        estimate_nutrition(_recipe("100 גרם אורז"))


# ---- storage: an estimate does not outlive the text it was made from -------

class _Table:
    """A pretend table with one row. Remembers what was written to it."""

    def __init__(self, written):
        self.written = written

    def update(self, values):
        self.written.append(values)
        return self

    def __getattr__(self, _filter):             # select, eq, limit: all pass through
        return lambda *args, **kwargs: self

    def execute(self):
        return type("Result", (), {"data": [{"id": 1}]})()


@pytest.mark.parametrize("edit, dropped", [
    ({"ingredients": [{"name": "אורז"}]}, True),
    ({"steps": ["מטגנים בשמן עמוק"]}, True),
    ({"title": "שם חדש"}, False),
    ({"is_favorite": True}, False),
])
def test_only_editing_what_it_was_made_from_drops_the_estimate(monkeypatch, edit, dropped):
    written = []
    fake = type("Client", (), {"table": lambda self, name: _Table(written)})()
    monkeypatch.setattr(storage, "_client", lambda: fake)
    storage.update_recipe(1, owner="dana@example.com", **edit)
    assert [("nutrition" in w and w["nutrition"] is None) for w in written] == [dropped]
