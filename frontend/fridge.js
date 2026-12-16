// The Fridge tab — "what can I cook with what I have at home?"
//
// All the judging happens on the server (POST /recommend, recommender.py).
// This file only sends what was typed and draws the answer: the user's own
// recipes first, then a few dish names as new ideas.

document.getElementById("fridge-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const button = e.target.querySelector("button");
  const status = document.getElementById("fridge-status");
  const results = document.getElementById("fridge-results");
  button.disabled = true;              // every search spends AI quota: no double taps
  results.innerHTML = "";              // old answers don't belong to a new question
  status.hidden = false;
  status.textContent = "Checking your cookbook… this takes about 10 seconds.";
  try {
    const have = document.getElementById("fridge-have").value;
    const found = await apiJson("/recommend", "POST", {
      have,
      wish: document.getElementById("fridge-wish").value,
    });
    status.hidden = true;
    results.append(
      renderSuggestions("From your cookbook",
        // Without a kitchen to compare with, there are no ✓ and 🛒 to explain.
        have.trim() ? "✓ you have · 🛒 you need to buy" : "Tap a recipe to open it.",
        found.recipes.map(renderMatch), "Nothing in your cookbook fits this time."),
      renderSuggestions("New ideas", "Dish names from AI, no recipe attached.",
        found.ideas.map(renderIdea), "No new ideas this time."),
    );
  } catch (err) {
    status.textContent = `That didn't work. ${err.message}`;
  } finally {
    button.disabled = false;
  }
});

// One titled list of suggestions. An empty one says so: a missing section
// would leave you wondering whether it failed to load.
function renderSuggestions(title, note, cards, whenEmpty) {
  const section = document.createElement("section");
  const heading = document.createElement("h3");
  heading.textContent = title;
  const line = document.createElement("p");
  line.className = "fridge-note";
  line.textContent = cards.length ? note : whenEmpty;
  section.append(heading, line, ...cards);
  return section;
}

// A new idea is only the name of a dish: inspiration, not a recipe to follow.
function renderIdea({ recipe }) {
  const card = document.createElement("article");
  card.className = "match idea";
  const title = document.createElement("h4");
  title.dir = "auto";
  title.textContent = recipe.title;
  card.appendChild(title);
  return card;
}

// One saved recipe: its name, what it uses and what is missing. Opens on tap,
// showing the same block as the recipe cards and meals.
function renderMatch({ recipe, uses, missing_main, missing_extras }) {
  const card = document.createElement("article");
  card.className = "match";

  const top = document.createElement("div");
  top.className = "match-top";
  if (recipe.thumbnail) {
    const img = document.createElement("img");
    img.referrerPolicy = "no-referrer";
    img.loading = "lazy";
    img.src = recipe.thumbnail;
    img.alt = "";
    top.appendChild(img);
  }
  const text = document.createElement("div");
  text.className = "match-text";
  const title = document.createElement("h4");
  title.dir = "auto";
  title.textContent = recipe.title || "Untitled";
  text.appendChild(title);
  if (uses.length) text.appendChild(renderMatchLine("match-have", uses));
  const details = renderDetails(recipe);
  if (missing_main.length || missing_extras.length) {
    text.append(renderMatchLine("match-buy", missing_extras, missing_main),
      renderBuyButton(recipe, [...missing_main, ...missing_extras], details));
  }
  top.appendChild(text);
  card.appendChild(top);
  card.appendChild(details);
  top.addEventListener("click", () => { details.hidden = !details.hidden; });
  return card;
}

// Marks everything the recipe is missing, then opens it: the marked list and
// its WhatsApp/Copy bar (shopping.js) are right there to check and send.
function renderBuyButton(recipe, names, details) {
  // The server names what is missing ("flour"); the shopping list marks the
  // recipe's full line ("2 cups flour"), so the amount gets sent too.
  const lines = recipe.ingredients
    .filter((ing) => names.includes(ing.name)).map(formatIngredient);
  const button = document.createElement("button");
  button.type = "button";
  button.className = "match-add";
  const paint = () => {
    const marked = missingItems(recipe);
    button.disabled = lines.every((line) => marked.includes(line));
    button.textContent = button.disabled ? "✓ On your shopping list" : "Add to shopping list";
  };
  button.addEventListener("click", (e) => {
    e.stopPropagation();               // a tap on the card would fold it again
    addMissing(recipe, lines);
    details.hidden = false;
  });
  paint();
  subscribe(button, MISSING_EVENT, paint);
  return button;
}

// "✓ rice, onion" or "🛒 chicken, cumin". Bold = a big gap, so "you have no
// chicken" stands out from "you have no cumin".
function renderMatchLine(className, items, bold = []) {
  const line = document.createElement("p");
  line.className = className;
  line.dir = "auto";
  const strong = document.createElement("strong");
  strong.textContent = bold.join(", ");
  line.append(strong, bold.length && items.length ? ", " : "", items.join(", "));
  return line;
}
