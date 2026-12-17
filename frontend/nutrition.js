// Estimated calories and nutrition, behind a small button in the open recipe.
//
// The server makes the estimate once and saves it with the recipe
// (nutrition.py), so only the very first tap has to wait for the AI.

// Returns the button and the panel it opens. Two elements, because the button
// sits beside a heading and the panel goes below it.
function renderNutrition(recipe) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "nutrition-open";
  button.textContent = "🔥 Nutrition";
  const panel = document.createElement("div");
  panel.className = "nutrition";
  panel.hidden = true;
  panel.addEventListener("click", (e) => e.stopPropagation());   // don't fold the card

  button.addEventListener("click", async (e) => {
    e.stopPropagation();
    if (recipe.nutrition) {
      if (panel.hidden) fillNutrition(panel, recipe.nutrition);
      panel.hidden = !panel.hidden;
      return;
    }
    button.disabled = true;            // every request spends AI quota: no double taps
    panel.hidden = false;
    panel.textContent = "Estimating… usually a few seconds, up to a minute when the AI is busy. Only the first time.";
    try {
      recipe.nutrition = await apiJson(`/recipes/${recipe.id}/nutrition`, "POST");
      persistList();
      fillNutrition(panel, recipe.nutrition);
    } catch (err) {
      panel.textContent = `That didn't work. ${err.message}`;
    } finally {
      button.disabled = false;
    }
  });
  return { button, panel };
}

// The server sends totals for the whole dish; people eat servings.
function fillNutrition(panel, { servings, calories, protein, carbs, fat, no_amount }) {
  // Tens, not units: "523 kcal" would look measured, and this is an estimate.
  const kcal = (n) => (Math.round(n / 10) * 10).toLocaleString("en-US");
  const grams = (n) => `${Math.round(n / servings)} g`;

  const grid = document.createElement("div");
  grid.className = "nutrition-grid";
  for (const [value, label] of [
    [kcal(calories / servings), "kcal"], [grams(protein), "protein"],
    [grams(carbs), "carbs"], [grams(fat), "fat"],
  ]) {
    const cell = document.createElement("div");
    const number = document.createElement("strong");
    number.textContent = value;
    cell.append(number, label);
    grid.appendChild(cell);
  }

  const portions = document.createElement("p");
  portions.textContent = "Per serving, out of about " + servings +
    `. The whole dish: ${kcal(calories)} kcal. Estimated by AI.`;
  panel.replaceChildren(grid, portions);

  if (no_amount.length) {
    const assumed = document.createElement("p");
    const names = document.createElement("bdi");     // keeps a Hebrew list in order
    names.textContent = no_amount.join(", ");
    assumed.append("The recipe gives no amount for ", names,
      ", so a usual one was assumed. Add it for a better estimate.");
    panel.appendChild(assumed);
  }
}
