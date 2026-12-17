"""Estimate the calories and nutrition of a recipe.

The work is split like in recommender.py:
  - Gemini brings the KNOWLEDGE, one ingredient at a time: what a can of
    chickpeas weighs, and what a nutrition table says about 100 g of them.
  - This module does the ARITHMETIC: multiply by the weight, add up, convert to
    calories.

Asked for finished totals, the model slipped on the multiplication: half the
carbs of a pot of rice went missing once. Table values it knows by heart.
"""

import re

from app.gemini import SPARE_MODELS, NoAnswerError, generate_json

# Calories in one gram of each: the factors behind every nutrition label.
KCAL_PER_GRAM = {"protein": 4, "carbs": 4, "fat": 9}

# Words that state an amount without a number: "כף שמן", "half a cup of rice".
AMOUNT_WORDS = {
    "כוס", "כף", "כפית", "חצי", "רבע", "שליש", "חופן", "אחד", "אחת",
    "cup", "tablespoon", "tbsp", "teaspoon", "tsp", "half", "quarter", "handful", "one",
}

# An assumed amount is worth telling about from this share of the calories up.
# Nobody needs to hear that the salt was a guess.
WORTH_TELLING = 0.05


def _line(ingredient: dict) -> str:
    """The ingredient the way a person writes it: "2 כפות סילאן"."""
    parts = (ingredient.get("quantity"), ingredient.get("unit"), ingredient.get("name"))
    return " ".join(str(p) for p in parts if p)


def _has_amount(line: str) -> bool:
    """Does the recipe say how much of this goes in?

    Checked here and not asked of the model, which kept quiet about the biggest
    guess of all: a chicken dish that never says how much chicken. The whole
    line counts, because an edited recipe holds the amount inside the name.
    """
    line = re.sub(r"[\d.,]+\s*%", "", line.lower())     # "cream 38%" is no amount
    return (any(c.isnumeric() for c in line)
            or not AMOUNT_WORDS.isdisjoint(re.findall(r"\w+", line)))


def _build_prompt(title: str | None, lines: list[str], steps: list[str] | None) -> str:
    """The question for Gemini: one table entry per ingredient, and no sums."""
    ingredients = "\n".join(f"[{n}] {line}" for n, line in enumerate(lines))
    method = "\n".join(f"- {s}" for s in steps or []) or "(not given)"
    return f"""You estimate the nutrition of a home-cooked recipe.

RECIPE: {title or "Untitled"}
INGREDIENTS:
{ingredients}
STEPS:
{method}

Return ONLY valid JSON:
{{"servings": int,
  "items": {{"0": {{"grams": number, "protein": number, "carbs": number, "fat": number}}, ...}}}}

"servings": how many normal portions the whole recipe makes. If the recipe says, use that. For
cookies, cakes and sweets count the pieces.

"items": one entry for EVERY ingredient number ({len(lines)} entries), skipping none:
- "grams": how much of it the WHOLE recipe uses. When no amount is given, assume the usual one
  for this dish. Canned food: the drained weight. Count only what is eaten: no bones, and for
  deep frying just the oil that the food absorbs.
- "protein", "carbs", "fat": grams of each PER 100 g of that food, as in a nutrition table, in
  the state it is weighed in (dry rice and cooked rice differ)."""


def _number(value, least: float, most: float) -> float:
    """VALUE, if it is a believable number; if not, the whole answer is useless."""
    # True is an int in Python, and NaN fails every comparison.
    if isinstance(value, (int, float)) and not isinstance(value, bool) and least <= value <= most:
        return value
    raise NoAnswerError(f"Gemini returned {value!r} where a number belongs")


def _contents(item) -> dict[str, float]:
    """Grams of protein, carbs and fat that one ingredient adds to the dish."""
    if not isinstance(item, dict):
        # Counting a skipped ingredient as zero would give a total that is too
        # low and looks complete. Failing lets the user simply try again.
        raise NoAnswerError("Gemini skipped an ingredient")
    grams = _number(item.get("grams"), 0, 20_000)
    per_100 = {name: _number(item.get(name), 0, 100) for name in KCAL_PER_GRAM}
    if sum(per_100.values()) > 105:     # 100 g cannot hold more; 5 for rounding
        raise NoAnswerError("Gemini returned an impossible food")
    return {name: grams * value / 100 for name, value in per_100.items()}


def estimate_nutrition(recipe: dict) -> dict:
    """What the whole dish contains, added up from its ingredients.

    Args:
        recipe: a saved recipe. It must have ingredients.

    Returns:
        Dict with keys:
        servings - how many portions it makes,
        calories, protein, carbs, fat - of the WHOLE dish, in kcal and grams,
        no_amount - ingredients that matter for the result although the recipe
            never says how much of them goes in, so the amount was assumed.

    Raises:
        NoAnswerError: Gemini is busy, or its answer cannot be trusted.
    """
    ingredients = recipe["ingredients"]
    lines = [_line(i) for i in ingredients]
    answer = generate_json(
        _build_prompt(recipe.get("title"), lines, recipe.get("steps")), SPARE_MODELS)
    if not isinstance(answer, dict) or not isinstance(answer.get("items"), dict):
        raise NoAnswerError("Gemini returned an unreadable answer")

    contents = [_contents(answer["items"].get(str(n))) for n in range(len(lines))]
    calories = [sum(KCAL_PER_GRAM[name] * grams for name, grams in c.items()) for c in contents]
    total = sum(calories)
    assumed = [i["name"] for i, line, kcal in zip(ingredients, lines, calories)
               if kcal > WORTH_TELLING * total and not _has_amount(line)]
    return {
        "servings": round(_number(answer.get("servings"), 1, 200)),
        "calories": round(total),
        **{name: round(sum(c[name] for c in contents)) for name in KCAL_PER_GRAM},
        "no_amount": list(dict.fromkeys(assumed)),      # unique, order kept
    }
