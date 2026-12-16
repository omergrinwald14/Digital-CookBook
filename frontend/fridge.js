// The Fridge tab — "what can I cook with what I have at home?"
//
// All the judging happens on the server (POST /recommend, recommender.py).
// This file only sends what was typed and draws the answer: the user's own
// recipes first, then a few new ideas.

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
    const found = await apiJson("/recommend", "POST", {
      have: document.getElementById("fridge-have").value,
      wish: document.getElementById("fridge-wish").value,
    });
    status.hidden = true;
    results.append(
      renderSuggestions("From your cookbook", "✓ you have · 🛒 you need to buy",
        found.recipes, "Nothing in your cookbook fits this time."),
      renderSuggestions("New ideas", "Written by AI, not tested by anyone.",
        found.ideas, "No new ideas this time."),
    );
  } catch (err) {
    status.textContent = `That didn't work. ${err.message}`;
  } finally {
    button.disabled = false;
  }
});

// One titled list of suggestions. An empty one says so: a missing section
// would leave you wondering whether it failed to load.
function renderSuggestions(title, note, matches, whenEmpty) {
  const section = document.createElement("section");
  const heading = document.createElement("h3");
  heading.textContent = title;
  const line = document.createElement("p");
  line.className = "fridge-note";
  line.textContent = matches.length ? note : whenEmpty;
  section.append(heading, line, ...matches.map(renderMatch));
  return section;
}

// One suggestion: its name, what it uses and what is missing. A saved recipe
// also opens on tap, showing the same block as the recipe cards and meals.
function renderMatch({ recipe, uses, missing_main, missing_extras }) {
  // An idea has no id: nobody saved it, so there are no steps to open.
  const saved = Boolean(recipe.id);
  const card = document.createElement("article");
  card.className = saved ? "match" : "match idea";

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
  text.append(title, renderMatchLine("match-have", uses));
  if (missing_main.length || missing_extras.length) {
    text.appendChild(renderMatchLine("match-buy", missing_extras, missing_main));
  }
  top.appendChild(text);
  card.appendChild(top);

  if (saved) {
    const details = renderDetails(recipe);
    card.appendChild(details);
    top.addEventListener("click", () => { details.hidden = !details.hidden; });
  }
  return card;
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
