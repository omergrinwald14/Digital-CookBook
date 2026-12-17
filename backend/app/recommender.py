"""Recommend what to cook from what is already in the kitchen.

The work is split in two on purpose:
  - Gemini judges MEANING: does "חזה עוף" cover "פרגית"? Is a missing item a
    big gap or a small one?
  - This module applies the RULES: it checks those claims against what the user
    really typed, adds up how far each recipe is, and ranks.

Rules in plain code are predictable, free to run and testable. When the model
alone decided what was missing, a fish stew came first for a kitchen with no fish.
"""

import re

from app.gemini import NoAnswerError, generate_json

# Deliberately not the importer's models: each model has its own free-tier
# quota, so looking for dinner can never use up what importing recipes needs.
MODELS = ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite")

# Never counted as missing: what practically every home has. In both languages,
# because the model may quote either one back.
PANTRY = (
    "water", "salt", "black pepper", "sugar", "cooking oil", "olive oil", "lemon",
    "flour", "paprika", "cumin", "turmeric", "cinnamon", "chili flakes", "oregano",
    "מים", "מלח", "פלפל שחור", "סוכר", "שמן", "שמן זית", "לימון", "קמח",
    "פפריקה", "כמון", "כורכום", "קינמון", "צ'ילי גרוס", "אורגנו",
)

# Even when told not to, the model calls honey, maple syrup and סילאן "sugar".
# So a claim of sugar counts only for an ingredient that says sugar in its name.
SUGAR = ("sugar", "סוכר")

# Missing things are WEIGHED, not counted: having to buy chicken puts a recipe
# much further away than having to buy both a carrot and a tomato.
BIG_GAP = 5      # meat, chicken, fish, or whatever the dish is built on
SMALL_GAP = 1    # an ordinary addition: a vegetable, a herb, a spice, a cheese

# How well the dish suits the wish (2 = clearly, 1 = partly) -> added distance.
# 0 = "does not fit" is absent on purpose: those are never recommended.
FIT_COST = {2: 0, 1: BIG_GAP}

# Anything short of two big gaps may be recommended. No tighter than that: the
# model changes its mind about an ingredient now and then, and with a limit of 7
# one such change was enough to hide the best match.
MAX_DISTANCE = 2 * BIG_GAP - 1
MAX_RESULTS = 5
MAX_IDEAS = 3

# The kinds of dish a wish can name. A closed list, so that the kind of a wish
# and the kind of a recipe are written the same way and code can compare them.
KINDS = (
    "soup", "stew", "salad", "pasta", "rice", "meatballs or patties",
    "dip or sauce", "pastry or bread", "dessert", "drink",
)
# For recipes that are none of these. Too vague to count as a wish: the model
# once heard "main course" in "something vegan", and that emptied the list.
OTHER_KINDS = ("other main course", "side dish")


def _cookbook(recipes: list[dict]) -> str:
    """The user's recipes as the prompts show them, one numbered line each."""
    return "\n".join(
        f'#{r["id"]} {r.get("title") or "Untitled"}: '
        + " ".join(f'[{n}] {i["name"]}' for n, i in enumerate(r["ingredients"]))
        for r in recipes
    )


def _build_prompt(recipes: list[dict], have: str, wish: str) -> str:
    """The question for Gemini: judge every saved recipe, then add new ideas.

    It demands one verdict per recipe AND per ingredient. Asked the open
    question "which recipes fit?", the model skipped obvious matches silently.
    "kind" is never read by the code: having to name the dish first is there to
    make the model think before it judges "fit".
    """
    return f"""You help a home cook decide what to make from what is already in the kitchen.

HAVE: {have}
PANTRY (always at home): {", ".join(PANTRY)}
WISH (what they feel like making): {wish.strip() or "anything"}

COOKBOOK - each recipe is "#id title: [n] ingredient [n] ingredient ...":
{_cookbook(recipes)}

Return ONLY valid JSON:
{{"recipes": [{{"id": int, "kind": str, "fit": 0|1|2, "items": {{"0": str, "1": str, ...}}}}],
  "ideas": [{{"title": str, "ingredients": [str], "items": {{"0": str, "1": str, ...}}}}]}}

"recipes" holds exactly one entry for EVERY cookbook recipe ({len(recipes)} entries), in order:
- "kind": what the dish is, in 2-4 words (e.g. "fish stew, main course").
- "fit": does that KIND of dish suit the WISH? 2 = clearly, 1 = partly, 0 = no.
  Judge the dish only; ignore what is missing. When "fit" is 0, "items" is {{}}.
- "items": one verdict for EVERY ingredient number of the recipe, skipping none. Each is one of:
  * the HAVE or PANTRY item that IS this ingredient, copied exactly (e.g. "אורז", "salt").
    Same food in any language, amount, cut or variety: basmati = rice, cherry tomatoes =
    tomatoes, פרגית = חזה עוף (both chicken). Never a different food: no eggs for salmon,
    no bread for pasta, no sugar for honey or סילאן.
  * "BIG" - not at home, and a big gap: ANY meat, chicken, fish or seafood, or the thing the
    dish is built on (the pasta in a pasta dish, the lentils in mujaddara).
  * "small" - not at home, but an ordinary addition: a vegetable, herb, spice, sauce, cheese,
    garnish, or a stock/seasoning (chicken stock powder is "small", it is not chicken).

"ideas": {MAX_IDEAS} well-known real dishes that are NOT in the cookbook (nor a variation of one),
clearly fit the WISH, are built on what the cook HAS, and have no "BIG" gap. "items" uses
positions in that idea's own "ingredients" (first = 0). Write them in the language of WISH."""


def _build_wish_prompt(recipes: list[dict], wish: str) -> str:
    """The shorter question, for when nobody said what is at home.

    Same "one verdict per recipe" contract as _build_prompt, for the same reason.
    """
    return f"""You help a home cook decide what to make.

WISH (what they feel like making): {wish.strip()}

COOKBOOK - each recipe is "#id title: [n] ingredient [n] ingredient ...":
{_cookbook(recipes)}

Return ONLY valid JSON:
{{"asks_for": str|null, "recipes": [{{"id": int, "kind": str, "fit": 0|1|2}}], "ideas": [str]}}

KINDS: {", ".join(KINDS + OTHER_KINDS)}

"asks_for": the one of KINDS that the WISH names ("a lentil soup" -> "soup"), or null when it names
none: only a mood ("something warm"), an occasion, or an ingredient ("something with chicken").

"recipes" holds exactly one entry for EVERY cookbook recipe ({len(recipes)} entries), in order:
- "kind": the one of KINDS that describes the dish best, copied exactly.
- "fit": does the dish suit the WISH? 2 = clearly, 1 = partly, 0 = no.

"ideas": the names of {MAX_IDEAS} well-known real dishes that clearly fit the WISH and are NOT in
the cookbook (nor a variation of one). Write them in the language of WISH."""


def _proven(quote, kitchen: str) -> bool:
    """Is everything the model quoted really in KITCHEN (lowercase text)?

    The model must back every "you have this" by quoting the item that covers
    it, which turns an invented claim into something code can catch. One quote
    may name several items ("salt and black pepper"), so each is checked.
    """
    if not isinstance(quote, str):
        return False
    # The last option is the Hebrew "and": a ו glued to the start of a word.
    parts = [p.strip() for p in re.split(r"[,/&]| and | ו", quote.lower())]
    return any(parts) and all(p in kitchen for p in parts)


def _weigh(recipe: dict, judgement: dict, have: str) -> dict:
    """Split one recipe into what it uses and what is missing, and measure it."""
    mine = have.lower()
    kitchen = " | ".join((mine, *PANTRY))
    verdicts = judgement.get("items") or {}
    uses, missing_main, missing_extras = [], [], []
    for n, ingredient in enumerate(recipe["ingredients"]):
        verdict = verdicts.get(str(n))
        if verdict == "small":
            missing_extras.append(ingredient["name"])
        elif verdict == "BIG" or not _proven(verdict, kitchen):
            # An unproven claim or a skipped ingredient lands here too. Assuming
            # the worst means a model mistake sinks a recipe; assuming the best
            # would float exactly those mistakes to the top of the list.
            missing_main.append(ingredient["name"])
        elif _proven(verdict, mine):
            uses.append(verdict)
        elif verdict.lower() in SUGAR and not any(s in ingredient["name"].lower() for s in SUGAR):
            missing_extras.append(ingredient["name"])
        # else: a pantry item, so nothing to buy and nothing to report

    # dict.fromkeys = unique, order kept. A recipe may list the same thing twice
    # (for the dish and again for its sauce), but it is bought once.
    missing_main = list(dict.fromkeys(missing_main))
    missing_extras = list(dict.fromkeys(missing_extras))
    return {
        "recipe": recipe,
        "uses": list(dict.fromkeys(uses)),
        "missing_main": missing_main,
        "missing_extras": missing_extras,
        "distance": (BIG_GAP * len(missing_main)
                     + SMALL_GAP * len(missing_extras)
                     + FIT_COST[judgement["fit"]]),
    }


def _closest(weighed: list[dict], limit: int) -> list[dict]:
    """The nearest few, best first; a tie goes to the one using more of the user's items.

    Something the user typed has to be in there. A recipe that uses none of it
    is a shopping list for a different dinner, however short that list is.
    """
    in_use = [w for w in weighed if w["uses"]]
    return sorted(in_use, key=lambda w: (w["distance"], -len(w["uses"])))[:limit]


def rank_recipes(recipes: list[dict], judgements: list[dict], have: str) -> list[dict]:
    """Return the few recipes worth recommending, closest first.

    Args:
        recipes: the user's recipes, as list_recipes returns them.
        judgements: the model's verdicts, one dict per recipe:
            {"id": 138, "fit": 2, "items": {"0": "חזה עוף", "1": "small", "2": "BIG"}}
            Each item is a quote from the kitchen, "small" or "BIG".
        have: the ingredients exactly as the user typed them.

    Returns:
        Dicts with keys: recipe, uses, missing_main, missing_extras, distance.
    """
    by_id = {r["id"]: r for r in recipes if r.get("ingredients")}
    weighed = []
    for judgement in judgements:
        # pop, not get: an id the model invented or repeated finds nothing.
        recipe = by_id.pop(judgement.get("id"), None)
        if recipe and judgement.get("fit") in FIT_COST:
            weighed.append(_weigh(recipe, judgement, have))
    close = [w for w in weighed if w["distance"] <= MAX_DISTANCE]
    return _closest(close, MAX_RESULTS)


def _rank_ideas(ideas: list[dict], have: str) -> list[dict]:
    """Weigh the model's new ideas by the same rules as the user's own recipes.

    Stricter in one way: an idea that needs something big is dropped. A saved
    recipe may be worth a trip to the shop; an idea is only here because it
    uses what is already at home.
    """
    weighed = []
    for idea in ideas:
        if idea.get("title") and idea.get("ingredients"):
            # Same shape as a saved recipe, so the same code handles both.
            recipe = {"title": idea["title"],
                      "ingredients": [{"name": str(n)} for n in idea["ingredients"]]}
            weighed.append(_weigh(recipe, {"fit": 2, "items": idea["items"]}, have))
    at_home = [w for w in weighed if not w["missing_main"]]
    return _closest(at_home, MAX_IDEAS)


def _well_formed(entries) -> list[dict]:
    """Drop entries that are not shaped as asked.

    A prompt is a request, not a guarantee: one garbled entry should cost us
    that entry, not the whole answer.
    """
    if not isinstance(entries, list):
        return []
    return [e for e in entries
            if isinstance(e, dict) and isinstance(e.get("items"), dict)]


def _ask(prompt: str) -> dict:
    """Gemini's answer, or NoAnswerError when it cannot be read."""
    answer = generate_json(prompt, MODELS)
    if not isinstance(answer, dict) or not isinstance(answer.get("recipes"), list):
        # An empty list would say "nothing fits", which is a wrong answer
        # dressed up as a real one. Failing lets the user simply try again.
        raise NoAnswerError("Gemini returned an unreadable answer")
    return answer


def _recommend_by_wish(recipes: list[dict], wish: str) -> dict:
    """Same answer as recommend(), judged by the wish alone.

    With an unknown kitchen nothing can be called missing, so "uses" and both
    "missing" lists stay empty instead of claiming that everything is.
    """
    def entry(recipe, fit=2):
        return {"recipe": recipe, "uses": [], "missing_main": [],
                "missing_extras": [], "distance": FIT_COST[fit]}

    answer = _ask(_build_wish_prompt(recipes, wish))
    wanted = answer.get("asks_for")
    by_id = {r["id"]: r for r in recipes}
    found = []
    for judgement in answer["recipes"]:
        if not isinstance(judgement, dict) or judgement.get("fit") not in FIT_COST:
            continue
        # Asked only how well a dish suits "a warm soup", the model kept calling
        # meatballs partly one. So it names both kinds and they must be the same.
        if wanted in KINDS and judgement.get("kind") != wanted:
            continue
        recipe = by_id.pop(judgement.get("id"), None)
        if recipe:
            found.append(entry(recipe, judgement["fit"]))
    found.sort(key=lambda m: m["distance"])     # stable: ties keep the cookbook's order

    ideas = answer.get("ideas")
    titles = [t for t in ideas if isinstance(t, str) and t.strip()] if isinstance(ideas, list) else []
    return {
        "recipes": found[:MAX_RESULTS],
        "ideas": [entry({"title": t, "ingredients": []}) for t in titles[:MAX_IDEAS]],
    }


def recommend(recipes: list[dict], have: str, wish: str) -> dict:
    """What to cook: the user's own closest recipes, then a few new ideas.

    One Gemini request covers both.

    Args:
        recipes: all of the user's recipes, as list_recipes returns them.
        have: the ingredients at home, as typed.
        wish: what they feel like making, as typed.
        Either one may be empty, but not both.

    Returns:
        {"recipes": [...], "ideas": [...]}, every entry as in rank_recipes. An
        idea's "recipe" holds only a title and ingredients: nobody saved it, so
        it has no id, steps or video.

    Raises:
        NoAnswerError: Gemini is busy, or its answer was unreadable.
    """
    usable = [r for r in recipes if r.get("ingredients")]
    if not have.strip():
        return _recommend_by_wish(usable, wish)
    answer = _ask(_build_prompt(usable, have, wish))
    return {
        "recipes": rank_recipes(usable, _well_formed(answer["recipes"]), have),
        "ideas": _rank_ideas(_well_formed(answer.get("ideas")), have),
    }
