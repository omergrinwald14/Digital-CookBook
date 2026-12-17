"""The rules behind "what can I cook with what I have".

No real model is involved: every test hands in an answer a model could return
and checks what the code makes of it, including when the model is wrong.
"""
import pytest

from app import parser
from app.gemini import NoAnswerError
from app.recommender import MAX_RESULTS, MODELS, rank_recipes, recommend


def _recipe(recipe_id, *names):
    return {"id": recipe_id, "title": f"recipe {recipe_id}",
            "ingredients": [{"name": n} for n in names]}


def _judged(recipe_id, *verdicts, fit=2):
    """A model answer: one verdict per ingredient, in the recipe's order."""
    return {"id": recipe_id, "fit": fit,
            "items": {str(n): v for n, v in enumerate(verdicts)}}


def _ids(results):
    return [r["recipe"]["id"] for r in results]


def test_missing_chicken_is_further_than_missing_both_carrot_and_tomato():
    """The rule this feature was asked for: weigh what is missing, not count it."""
    out = rank_recipes(
        [_recipe(1, "אורז", "עוף"), _recipe(2, "אורז", "גזר", "עגבניה")],
        [_judged(1, "אורז", "BIG"), _judged(2, "אורז", "small", "small")],
        have="אורז",
    )
    assert _ids(out) == [2, 1]
    assert out[0]["missing_extras"] == ["גזר", "עגבניה"]
    assert out[1]["missing_main"] == ["עוף"]


def test_a_claim_that_quotes_nothing_from_the_kitchen_is_not_believed():
    """The model says "you have salmon"; the user never typed it."""
    [result] = rank_recipes([_recipe(1, "salmon fillet", "rice")],
                            [_judged(1, "סלמון", "אורז")], have="אורז, ביצים")
    assert result["missing_main"] == ["salmon fillet"]
    assert result["uses"] == ["אורז"]


def test_an_ingredient_the_model_skipped_counts_as_a_big_gap():
    judgement = {"id": 1, "fit": 2, "items": {"0": "אורז"}}      # nothing about "1"
    [result] = rank_recipes([_recipe(1, "אורז", "דג")], [judgement], have="אורז")
    assert result["missing_main"] == ["דג"]


@pytest.mark.parametrize("quote", ["salt", "מלח", "salt, black pepper", "Salt and pepper"])
def test_pantry_items_are_neither_missing_nor_reported_as_used(quote):
    [result] = rank_recipes([_recipe(1, "אורז", "מלח ופלפל")],
                            [_judged(1, "אורז", quote)], have="אורז")
    assert result["distance"] == 0
    assert result["uses"] == ["אורז"]
    assert result["missing_main"] == result["missing_extras"] == []


def test_honey_is_not_sugar():
    """Seen in real answers: the shopping list left out honey and סילאן."""
    [result] = rank_recipes([_recipe(1, "אורז", "סילאן", "סוכר חום")],
                            [_judged(1, "אורז", "סוכר", "sugar")], have="אורז")
    assert result["missing_extras"] == ["סילאן"]


@pytest.mark.parametrize("typed", ["אורז, בצל", "בצל ואורז", "יש לי בצל\nוקצת אורז לבן"])
def test_the_user_may_type_freely(typed):
    [result] = rank_recipes([_recipe(1, "basmati rice")], [_judged(1, "אורז")], have=typed)
    assert result["uses"] == ["אורז"]


def test_a_dish_that_does_not_suit_the_wish_is_not_recommended():
    out = rank_recipes([_recipe(1, "אורז"), _recipe(2, "אורז"), _recipe(3, "אורז")],
                       [_judged(1, "אורז", fit=0), _judged(2, "אורז", fit=1),
                        _judged(3, "אורז", fit=2)], have="אורז")
    assert _ids(out) == [3, 2]      # clearly suits, then partly; never "no"


def test_a_recipe_that_needs_two_big_things_is_too_far():
    assert rank_recipes([_recipe(1, "אורז", "בשר", "פסטה")],
                        [_judged(1, "אורז", "BIG", "BIG")], have="אורז") == []


@pytest.mark.parametrize("harsher", [
    _judged(1, "סלמון", "small", "small", "small", "small", fit=1),
    _judged(1, "סלמון", "BIG", "small", "small", "small"),
])
def test_one_harsher_verdict_does_not_hide_the_best_match(harsher):
    """Seen live: the same search lost its best recipe once in a while."""
    recipe = _recipe(1, "סלמון", "ביצים", "שום", "בצל", "רוטב צדפות")
    assert _ids(rank_recipes([recipe], [harsher], have="סלמון")) == [1]


def test_a_recipe_that_uses_nothing_i_typed_is_not_an_answer():
    """Short shopping list or not, it ignores what the user wants to use up."""
    assert rank_recipes([_recipe(1, "תרד", "מלח")],
                        [_judged(1, "small", "salt")], have="סלמון") == []


def test_on_a_tie_the_recipe_using_more_of_my_ingredients_wins():
    out = rank_recipes([_recipe(1, "אורז", "x"), _recipe(2, "אורז", "בצל", "x")],
                       [_judged(1, "אורז", "small"), _judged(2, "אורז", "בצל", "small")],
                       have="אורז, בצל")
    assert _ids(out) == [2, 1]


def test_an_ingredient_listed_twice_is_bought_once():
    [result] = rank_recipes([_recipe(1, "אורז", "חמאה", "חמאה")],
                            [_judged(1, "אורז", "small", "small")], have="אורז")
    assert result["missing_extras"] == ["חמאה"]
    assert result["distance"] == 1


def test_invented_and_repeated_ids_are_ignored():
    out = rank_recipes([_recipe(1, "אורז")],
                       [_judged(999, "אורז"), _judged(1, "אורז"), _judged(1, "אורז")],
                       have="אורז")
    assert _ids(out) == [1]


def test_the_list_stays_short():
    ids = range(1, MAX_RESULTS + 4)
    out = rank_recipes([_recipe(i, "אורז") for i in ids],
                       [_judged(i, "אורז") for i in ids], have="אורז")
    assert len(out) == MAX_RESULTS


# ---- recommend(): the same rules, fed by a (fake) Gemini answer ------------

def _idea(title, **ingredient_verdicts):
    """An idea as the model sends it: {ingredient: verdict}, in order."""
    return {"title": title, "ingredients": list(ingredient_verdicts),
            "items": {str(n): v for n, v in enumerate(ingredient_verdicts.values())}}


def test_own_recipes_and_new_ideas_come_back_in_one_shape(gemini_says):
    gemini_says({"recipes": [_judged(1, "אורז", "small")],
                 "ideas": [_idea("אורז לבן", אורז="אורז", מים="water")]})
    out = recommend([_recipe(1, "אורז", "גזר")], have="אורז", wish="משהו חם")
    assert _ids(out["recipes"]) == [1]
    assert out["ideas"][0]["recipe"]["title"] == "אורז לבן"
    assert out["recipes"][0].keys() == out["ideas"][0].keys()


def test_the_model_is_asked_about_every_recipe_that_has_ingredients(gemini_says):
    fake = gemini_says({"recipes": [], "ideas": []})
    video_only = {"id": 7, "title": "video only", "ingredients": None}
    recommend([_recipe(1, "אורז", "גזר"), video_only], have="בצל", wish="מרק")
    assert "#1 recipe 1: [0] אורז [1] גזר" in fake.prompt
    assert "HAVE: בצל" in fake.prompt
    assert "making): מרק" in fake.prompt
    assert "video only" not in fake.prompt


def test_an_idea_that_needs_something_big_is_dropped(gemini_says):
    gemini_says({"recipes": [], "ideas": [_idea("עוף ואורז", עוף="BIG", אורז="אורז"),
                                          _idea("אורז וגזר", אורז="אורז", גזר="small")]})
    out = recommend([], have="אורז", wish="")
    assert [i["recipe"]["title"] for i in out["ideas"]] == ["אורז וגזר"]


def test_without_ingredients_the_wish_alone_decides(gemini_says):
    """An unknown kitchen: nothing may be reported as missing."""
    gemini_says({"recipes": [{"id": 1, "fit": 1}, {"id": 2, "fit": 0}, {"id": 3, "fit": 2},
                             {"id": 999, "fit": 2}, {"id": 3, "fit": 2}, "?"],
                 "ideas": ["מרק בצל", None, ""]})
    out = recommend([_recipe(n, "עוף", "תרד") for n in (1, 2, 3)], have=" ", wish="מרק")
    assert _ids(out["recipes"]) == [3, 1]       # clearly suits, then partly; never "no"
    for match in out["recipes"]:
        assert match["uses"] == match["missing_main"] == match["missing_extras"] == []
    assert [i["recipe"]["title"] for i in out["ideas"]] == ["מרק בצל"]


@pytest.mark.parametrize("asks_for, shown", [
    ("soup", [2]),              # meatballs suit a warm soup "partly", but are not one
    (None, [2, 1]),             # "something warm": a mood names no kind, both are welcome
    ("other main course", [2, 1]),      # too vague to rule anything out
    ("casserole", [2, 1]),      # not on our list, so there is nothing to compare with
])
def test_a_wish_for_a_kind_of_dish_brings_only_that_kind(gemini_says, asks_for, shown):
    gemini_says({"asks_for": asks_for, "ideas": [], "recipes": [
        {"id": 1, "kind": "meatballs or patties", "fit": 1}, {"id": 2, "kind": "soup", "fit": 2}]})
    out = recommend([_recipe(1, "בשר"), _recipe(2, "כרישה")], have="", wish="מרק חם")
    assert [m["recipe"]["id"] for m in out["recipes"]] == shown


def test_a_wish_search_asks_about_every_recipe_and_claims_no_kitchen(gemini_says):
    fake = gemini_says({"recipes": [], "ideas": []})
    recommend([_recipe(1, "אורז")], have="", wish="מרק")
    assert "#1 recipe 1: [0] אורז" in fake.prompt and "making): מרק" in fake.prompt
    assert "HAVE" not in fake.prompt


def test_an_unreadable_answer_to_a_wish_is_an_error_too(gemini_says):
    gemini_says("{}")
    with pytest.raises(NoAnswerError):
        recommend([_recipe(1, "אורז")], have="", wish="מרק")


def test_searching_never_spends_the_importers_quota():
    assert not set(MODELS) & {parser.MODEL, parser.FALLBACK_MODEL}


@pytest.mark.parametrize("garbage", ["", "not json", "[1, 2]", "null", "{}"])
def test_an_unreadable_answer_is_an_error_not_an_empty_list(gemini_says, garbage):
    """ "Nothing fits" must never be what a broken answer looks like."""
    gemini_says(garbage)
    with pytest.raises(NoAnswerError):
        recommend([_recipe(1, "אורז")], have="אורז", wish="")


def test_one_garbled_entry_does_not_spoil_the_rest(gemini_says):
    gemini_says({"recipes": ["?", {"id": 2, "fit": 2}, _judged(1, "אורז")],
                 "ideas": [{"title": "no verdicts"}]})
    out = recommend([_recipe(1, "אורז"), _recipe(2, "אורז")], have="אורז", wish="")
    assert _ids(out["recipes"]) == [1]
    assert out["ideas"] == []
