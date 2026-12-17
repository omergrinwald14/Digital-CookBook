// Frontend behavior — talks to the backend and renders the result.
// Separate from index.html so structure (HTML) and logic (JS) don't mix.

const API_BASE = "https://digital-cookbook-api.onrender.com"; // live backend (Render)

// Identity (5-3c): the user's email, typed once on the login screen and kept
// in localStorage. Family-trust model — the backend trusts the X-User header.
const USER_KEY = "cookbook-user";

// One seam for every backend call: inject the X-User header here, so all
// requests are identified the same way and a future auth upgrade (real
// tokens) only touches this function.
function apiFetch(path, options = {}) {
  const user = localStorage.getItem(USER_KEY);
  return fetch(`${API_BASE}${path}`, {
    ...options,
    // Caller headers spread LAST so an explicit X-User (e.g. a queued
    // share's original owner) beats the logged-in default.
    headers: { ...(user ? { "X-User": user } : {}), ...(options.headers || {}) },
  });
}

// The same call for JSON endpoints: JSON in, JSON out, and the backend's own
// error message (its "detail") surfaced instead of a bare status code.
async function apiJson(path, method = "GET", body = null) {
  const res = await apiFetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    const detail = (await res.json().catch(() => ({}))).detail;
    throw new Error(detail || `HTTP ${res.status}`);
  }
  return res.json();
}

// Cache of tags (id+name), refreshed by loadTags(). Card pickers
// read this so each card can list every tag without its own fetch.
let tagsCache = [];

// Last-fetched recipe list. Search filters this in the browser — no refetch,
// so it stays instant even when the backend is cold.
let recipesCache = [];

// The same list, mirrored into localStorage so a return visit can paint
// immediately instead of staring at "Loading…" for the second it takes to
// reach Oregon and Mumbai. This does not make the network faster; it takes
// the network off the critical path of opening the app.
//
// The cached copy is only ever a first draft: a real fetch always follows and
// repaints. Only the UNFILTERED list is cached — that is the one the app opens
// with, and caching every filter combination would multiply the storage for a
// view the user explicitly asked for and is already expecting to wait on.
const LIST_CACHE_KEY = "cookbook-recipes";

function readListCache() {
  try {
    const { user, recipes } = JSON.parse(localStorage.getItem(LIST_CACHE_KEY));
    // Stamped with its owner: after a user switch the previous person's
    // cookbook must never flash up, even for a moment.
    return user === localStorage.getItem(USER_KEY) && Array.isArray(recipes)
      ? recipes : null;
  } catch {
    return null;    // absent, corrupt, or storage blocked — all mean "no cache"
  }
}

function writeListCache(recipes) {
  try {
    localStorage.setItem(LIST_CACHE_KEY, JSON.stringify({
      user: localStorage.getItem(USER_KEY), recipes,
    }));
  } catch { /* quota exceeded or private mode — the cache is optional */ }
}

// Called after any in-place edit to recipesCache, so a change the user just
// made cannot reappear undone on the next open.
function persistList() {
  if (!currentFilter.tags && !currentFilter.collection) writeListCache(recipesCache);
}

// The server-side filter behind the current list, remembered so widgets can
// re-apply it after changing a recipe (e.g. untagging while filtered).
let currentFilter = { tags: null, collection: null };

// Filter state. Tags AND-combine with each other and with ONE collection
// (Favorites/Up Next toggle each other off — the backend takes one).
// "Untagged" is a pseudo-tag: it excludes real tag picks but pairs with a
// collection. "All" is just "no filters".
let activeTags = new Set();
let activeCollection = null;   // "favorites" | "up_next" | null
let untaggedOn = false;

// Build one clickable tag chip that hands its li to the handler (each chip
// manages its own highlight). If tagId is given, add a ✕ to delete it.
function makeChip(label, onClick, tagId = null) {
  const li = document.createElement("li");
  const text = document.createElement("span");
  text.textContent = label;
  li.appendChild(text);
  li.addEventListener("click", () => onClick(li));
  if (tagId !== null) {
    const del = document.createElement("button");
    del.className = "chip-delete";
    del.textContent = "×";
    del.title = `Delete "${label}"`;
    del.addEventListener("click", (e) => {
      e.stopPropagation();                 // don't also trigger the filter
      deleteTag(tagId, label);
    });
    li.appendChild(del);
  }
  return li;
}

// Fetch the tag list and paint it as clickable filter chips.
async function loadTags() {
  const list = document.getElementById("tag-list");
  try {
    const res = await apiFetch("/tags");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const tags = await res.json();
    tagsCache = tags; // keep the cache in sync for card pickers
    list.innerHTML = ""; // clear "Loading…"
    activeTags.clear(); // fresh chips = fresh selection state
    activeCollection = null;
    untaggedOn = false;

    // One place recomputes the query from the toggle states; "All" lights
    // up only when nothing is filtered.
    const refresh = () => {
      const noFilter = !activeTags.size && !activeCollection && !untaggedOn;
      all.classList.toggle("active", noFilter);
      const names = untaggedOn ? ["Untagged"] : [...activeTags];
      loadRecipes(names.length ? names : null, activeCollection);
    };

    const all = makeChip("All", () => {
      activeTags.clear(); activeCollection = null; untaggedOn = false;
      list.querySelectorAll("li.active").forEach((li) => li.classList.remove("active"));
      refresh();
    });
    list.appendChild(all);
    all.classList.add("active"); // "All" highlighted on load
    // Cross-tag collections: toggles, one at a time, combinable with tags.
    const fav = makeChip("★ Favorites", (li) => {
      activeCollection = li.classList.toggle("active") ? "favorites" : null;
      if (activeCollection) upNext.classList.remove("active");
      refresh();
    });
    const upNext = makeChip("🔖 Up Next", (li) => {
      activeCollection = li.classList.toggle("active") ? "up_next" : null;
      if (activeCollection) fav.classList.remove("active");
      refresh();
    });
    list.append(fav, upNext);
    const untagged = makeChip("Untagged", (li) => {
      untaggedOn = li.classList.toggle("active");
      if (untaggedOn) {
        // Untagged replaces any real-tag selection (they can't co-match).
        activeTags.clear();
        list.querySelectorAll("li.tag-filter.active")
          .forEach((c) => c.classList.remove("active"));
      }
      refresh();
    });
    untagged.classList.add("extra");
    list.appendChild(untagged);
    for (const tag of tags) {
      // Tag chips TOGGLE (multi-select, AND). Turning the last filter off
      // falls back to "All".
      const chip = makeChip(tag.name, (li) => {
        const on = li.classList.toggle("active");
        if (on) {
          activeTags.add(tag.name);
          untaggedOn = false;
          untagged.classList.remove("active");
        } else {
          activeTags.delete(tag.name);
        }
        refresh();
      }, tag.id);
      chip.classList.add("extra", "tag-filter");
      list.appendChild(chip);
    }
    // Creating a bare tag is rare (cards have their own "+ New tag…"), so
    // its form hides behind this chip, itself tucked under More ▾.
    const newTag = document.createElement("li");
    newTag.textContent = "＋ New tag";
    newTag.className = "extra new-tag-chip";
    newTag.addEventListener("click", () => {
      const form = document.getElementById("add-tag-form");
      form.hidden = !form.hidden;
      if (!form.hidden) document.getElementById("new-tag-name").focus();
    });
    // Up in the control row, right after Untagged — not lost behind the tags.
    untagged.after(newTag);
    // An invisible full-width item: in a wrapping flex row it forces
    // everything after it onto a new line, so the user's own tags always
    // start on their own row beneath the controls.
    const rowBreak = document.createElement("li");
    rowBreak.className = "extra row-break";
    newTag.after(rowBreak);
    // Progressive disclosure: chips past the three pinned ones hide behind
    // a More/Less toggle so tags don't swallow the screen.
    const toggle = document.createElement("li");
    toggle.textContent = "More ▾";
    toggle.addEventListener("click", () => {
      const collapsed = list.classList.toggle("collapsed");
      toggle.textContent = collapsed ? "More ▾" : "Less ▴";
    });
    toggle.className = "more-toggle";
    // Placed right after the three pinned chips, BEFORE the extras: the
    // extras then unfold after it, so the button stays exactly where the
    // finger already is and a second tap folds them again.
    list.insertBefore(toggle, untagged);
    list.classList.add("collapsed");
  } catch (err) {
    list.textContent = `Could not load tags: ${err.message}`;
  }
}

// Fetch recipes (optionally filtered by tags) and render each as a card.
// `tags` is an array of names; ?tag= repeats and the backend ANDs them.
async function loadRecipes(tags = null, collection = null) {
  currentFilter = { tags, collection };
  const container = document.getElementById("recipe-list");
  const unfiltered = !tags && !collection;
  const cached = unfiltered ? readListCache() : null;
  if (cached) {
    recipesCache = cached;
    renderRecipes(applySearch(recipesCache));   // instant, from the last visit
  } else {
    container.textContent = "Loading…";
  }
  try {
    // Build an encoded query string; filter by tags OR collection.
    const params = new URLSearchParams();
    for (const t of tags || []) params.append("tag", t);
    if (collection) params.set("collection", collection);
    const qs = params.toString();
    const res = await apiFetch(`/recipes${qs ? `?${qs}` : ""}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    recipesCache = await res.json();
    if (unfiltered) writeListCache(recipesCache);
    renderRecipes(applySearch(recipesCache));
  } catch (err) {
    // With a cached list already on screen, showing an error instead would
    // trade real (if slightly stale) recipes for nothing. Leave them up.
    if (!cached) container.textContent = `Could not load recipes: ${err.message}`;
  }
}

// Paint a list of recipes as cards (used by both fetch and search).
function renderRecipes(recipes) {
  const container = document.getElementById("recipe-list");
  container.innerHTML = ""; // clear "Loading…" / previous cards
  if (recipes.length === 0) {
    container.textContent = "No recipes here yet.";
    return;
  }
  for (const recipe of recipes) {
    container.appendChild(renderRecipeCard(recipe));
  }
}

// Narrow a recipe list by the search box: match title, ingredient, or tag names.
function applySearch(recipes) {
  const q = document.getElementById("search-box").value.trim().toLowerCase();
  if (!q) return recipes;
  return recipes.filter((r) =>
    (r.title || "").toLowerCase().includes(q) ||
    (r.ingredients || []).some((i) => (i.name || "").toLowerCase().includes(q)) ||
    (r.tags || []).some((t) => (t.name || "").toLowerCase().includes(q))
  );
}

// Re-filter on every keystroke — pure in-browser work, so it's instant.
document.getElementById("search-box").addEventListener("input",
  () => renderRecipes(applySearch(recipesCache)));

// The action row: "＋ Add recipe" and "🔍 Search" each reveal their input on
// demand, so the recipe list starts near the top of the screen. Each button
// stays highlighted while its panel is open, so it is obvious what a second
// tap will close.
const addToggle = document.getElementById("add-toggle");
const addPanel = document.getElementById("import");
function setAddPanel(open) {
  addPanel.hidden = !open;
  addToggle.classList.toggle("active", open);
  if (open) document.getElementById("import-url").focus();
}
addToggle.addEventListener("click", () => setAddPanel(addPanel.hidden));

const searchToggle = document.getElementById("search-toggle");
searchToggle.addEventListener("click", () => {
  const box = document.getElementById("search-box");
  box.hidden = !box.hidden;
  searchToggle.classList.toggle("active", !box.hidden);
  if (!box.hidden) {
    box.focus();
  } else if (box.value) {
    // A hidden box must not keep filtering: nothing on screen would explain
    // why recipes are missing.
    box.value = "";
    renderRecipes(applySearch(recipesCache));
  }
});

// Split a textarea into trimmed, non-empty lines (edit form + manual entry).
const toLines = (s) => s.split("\n").map((l) => l.trim()).filter(Boolean);

// A phone camera photo is 3-5 MB, and a recipe card renders it about 400px
// wide — so we were sending ten times more bytes than anything could ever
// display, over a link that runs Israel -> Oregon -> Mumbai. Redrawing the
// image onto a smaller canvas first turns a ~4 MB upload into ~200 KB.
// Anything unexpected (a format the canvas cannot decode, a browser that
// refuses toBlob) falls back to the original file: a slow upload beats a
// failed one.
const PHOTO_MAX_DIM = 1200;   // plenty for a full-width card on a retina phone

function downscaleImage(file) {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      const scale = Math.min(1, PHOTO_MAX_DIM / Math.max(img.width, img.height));
      if (scale === 1 && file.size < 400 * 1024) return resolve(file);  // already small
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(img.width * scale);
      canvas.height = Math.round(img.height * scale);
      canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
      canvas.toBlob(
        (blob) => resolve(blob && blob.size < file.size ? blob : file),
        "image/jpeg",
        0.85,
      );
    };
    img.onerror = () => { URL.revokeObjectURL(url); resolve(file); };
    img.src = url;
  });
}

// Resolve only once the browser has actually fetched and decoded `src`.
// Without this the form closed the moment the upload finished, while the new
// picture was still downloading — exactly the "it looks done but it is not"
// gap. Never rejects: a broken image must not fail an otherwise good save.
function imageReady(src) {
  return new Promise((resolve) => {
    const img = new Image();
    img.onload = img.onerror = () => resolve();
    img.src = src;
  });
}

// Photo field shared by the create form and the edit form: a preview plus
// "Take photo" / "Choose photo" / remove. It only records an INTENT —
// `action` is null (leave as is), "replace" (with `file`) or "remove" — and
// the form that owns it decides what to send on Save. That is what makes
// Cancel mean "cancel".
//
// Camera vs gallery is one HTML attribute: a file input with `capture` opens
// the phone's camera directly, one without opens the gallery/file chooser.
// So: two hidden inputs, each behind its own visible button.
function makePhotoField(currentUrl = null) {
  let action = null;
  let file = null;
  let objectUrl = null;                         // preview of a picked file

  const box = document.createElement("div");
  box.className = "photo-edit";
  const preview = document.createElement("img");
  preview.alt = "";
  preview.referrerPolicy = "no-referrer";       // Instagram CDN 403s cross-site referers
  const empty = document.createElement("span");
  empty.className = "photo-empty";
  empty.textContent = "No photo";
  const buttons = document.createElement("div");
  buttons.className = "photo-buttons";
  const removeBtn = document.createElement("button");
  removeBtn.type = "button";                    // type=button: do not submit
  removeBtn.className = "photo-remove";

  // One function paints the whole widget from the current intent, so what you
  // see can never drift out of step with what Save will actually do.
  function paint() {
    if (objectUrl) { URL.revokeObjectURL(objectUrl); objectUrl = null; }
    if (action === "replace") objectUrl = URL.createObjectURL(file);
    const showing = action === "remove" ? null : objectUrl || currentUrl;
    preview.hidden = !showing;
    if (showing) preview.src = showing;
    empty.hidden = !!showing;
    removeBtn.hidden = !showing;
    removeBtn.textContent = action === "replace" ? "Undo" : "Remove photo";
  }

  function addSource(label, useCamera) {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = "image/*";
    input.hidden = true;
    if (useCamera) input.setAttribute("capture", "environment");  // rear camera
    input.addEventListener("change", () => {
      if (input.files[0]) {
        file = input.files[0];
        action = "replace";
        paint();
      }
      input.value = "";     // so picking the very same file again still fires
    });
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = label;
    btn.addEventListener("click", () => input.click());
    buttons.append(btn, input);
  }
  // `capture` is ignored on a laptop (it would just open the same file
  // dialog twice), so only offer the camera on touch devices.
  if (window.matchMedia("(pointer: coarse)").matches) addSource("📷 Take photo", true);
  addSource("🖼 Choose photo", false);

  removeBtn.addEventListener("click", () => {
    if (action === "replace") {
      action = null;                            // undo the pick, keep the old photo
      file = null;
    } else {
      action = "remove";
    }
    paint();
  });

  box.append(preview, empty, buttons, removeBtn);
  paint();
  return {
    el: box,
    get action() { return action; },
    get file() { return file; },
    reset() { action = null; file = null; paint(); },
  };
}

// Format one ingredient: "320 g Spaghetti", "2 cloves Garlic", or just
// "Olive oil" when quantity/unit are null. filter(Boolean) drops the blanks.
function formatIngredient(ing) {
  return [ing.quantity, ing.unit, ing.name].filter(Boolean).join(" ");
}

// Build the collapsible details (ingredients + steps) for a recipe.
function renderDetails(recipe, { cookButton = true } = {}) {
  const details = document.createElement("div");
  details.className = "recipe-details";
  details.hidden = true; // collapsed until the card is clicked

  // First thing in the opened card: the one action you opened it for.
  if (cookButton && recipe.steps?.length) details.appendChild(makeCookButton(recipe));

  const ingHead = document.createElement("div");
  ingHead.className = "ingredients-head";
  const ingTitle = document.createElement("h4");
  ingTitle.textContent = "Ingredients";
  ingHead.appendChild(ingTitle);
  details.appendChild(ingHead);
  if (recipe.ingredients?.length) {
    const nutrition = renderNutrition(recipe);              // nutrition.js
    ingHead.appendChild(nutrition.button);
    details.appendChild(nutrition.panel);
    // Tappable list + its WhatsApp/Copy bar — both live in shopping.js.
    const hint = document.createElement("p");
    hint.className = "ingredient-hint";
    hint.textContent = "Tap what you're missing to build a shopping list.";
    details.appendChild(hint);
    details.appendChild(renderIngredientList(recipe));
    details.appendChild(renderShoppingBar(() => [recipe]));
  } else {
    const p = document.createElement("p");
    p.textContent = "No ingredients listed.";
    details.appendChild(p);
  }

  const stepTitle = document.createElement("h4");
  stepTitle.textContent = "Steps";
  details.appendChild(stepTitle);
  if (recipe.steps?.length) {
    const ol = document.createElement("ol");
    for (const step of recipe.steps) {
      const li = document.createElement("li");
      li.textContent = step;
      li.dir = "auto";                 // Hebrew -> RTL, English -> LTR (per item)
      ol.appendChild(li);
    }
    details.appendChild(ol);
  } else {
    const p = document.createElement("p");
    p.textContent = "No steps listed.";
    details.appendChild(p);
  }
  return details;
}

// Build a flag toggle button for a recipe card (★ Favorites / 🔖 Up Next).
function makeFlagToggle(recipe, key, onGlyph, offGlyph, label) {
  const btn = document.createElement("button");
  btn.className = "flag-toggle";
  const render = () => {
    btn.textContent = recipe[key] ? onGlyph : offGlyph;
    btn.classList.toggle("active", recipe[key]);
    btn.title = recipe[key] ? `Remove from ${label}` : `Add to ${label}`;
  };
  render();
  btn.addEventListener("click", async (e) => {
    e.stopPropagation();                  // don't expand the card
    btn.disabled = true;
    try {
      const res = await apiFetch(`/recipes/${recipe.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ [key]: !recipe[key] }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      recipe[key] = !recipe[key];          // reflect new state locally
      persistList();
      render();
    } catch (err) {
      alert(`Could not update: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  });
  return btn;
}

// Render a card's tags as small chips (× removes one) plus a "+" button
// that swaps into a select for adding one. Every change PATCHes the FULL
// list (replacement semantics) and rebuilds this widget from the response.
function renderTagChips(recipe) {
  const wrap = document.createElement("div");
  wrap.className = "recipe-tags";
  wrap.addEventListener("click", (e) => e.stopPropagation()); // don't toggle card

  const names = (recipe.tags || []).map((t) => t.name);

  // One save path for add and remove: send the complete new list, trust
  // the server's answer, repaint. No local bookkeeping to drift.
  async function saveTags(newNames) {
    const res = await apiFetch(`/recipes/${recipe.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tags: newNames }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    recipe.tags = (await res.json()).tags;
    persistList();
    // A tag change can add/remove this card from a tag-filtered view (incl.
    // "Untagged"), so refetch the list; otherwise repaint just this widget.
    if (currentFilter.tags?.length) {
      await loadRecipes(currentFilter.tags, currentFilter.collection);
    } else {
      wrap.replaceWith(renderTagChips(recipe));
    }
  }

  for (const name of names) {
    const chip = document.createElement("span");
    chip.className = "tag-chip";
    const label = document.createElement("span");
    label.textContent = name;
    chip.appendChild(label);
    const del = document.createElement("button");
    del.className = "chip-delete";
    del.textContent = "×";
    del.title = `Remove "${name}"`;
    del.addEventListener("click", async () => {
      del.disabled = true;
      chip.classList.add("pending");   // fade NOW; the repaint confirms later
      try {
        await saveTags(names.filter((n) => n !== name));
      } catch (err) {
        alert(`Could not remove tag: ${err.message}`);
        chip.classList.remove("pending");
        del.disabled = false;
      }
    });
    chip.appendChild(del);
    wrap.appendChild(chip);
  }

  // The "+" swaps into a select: existing tags not yet on the recipe,
  // plus the "new tag" sentinel (same create flow as the add form).
  function makeAddSelect() {
    const select = document.createElement("select");
    select.className = "tag-select";
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Add tag…";
    placeholder.disabled = true;
    placeholder.selected = true;
    select.appendChild(placeholder);
    for (const t of tagsCache) {
      if (names.includes(t.name)) continue;   // already on the recipe
      const opt = document.createElement("option");
      opt.value = t.name;
      opt.textContent = t.name;
      select.appendChild(opt);
    }
    const newOpt = document.createElement("option");
    newOpt.value = "__new__";
    newOpt.textContent = "＋ New tag…";
    select.appendChild(newOpt);

    let busy = false; // guards the blur-restore while a change is in flight
    select.addEventListener("change", async () => {
      busy = true;
      let chosen = select.value;
      if (chosen === "__new__") {
        const name = (prompt("New tag name:") || "").trim();
        if (!name) { wrap.replaceWith(renderTagChips(recipe)); return; } // cancelled
        // Only create it if it's genuinely new (avoids duplicate-insert errors).
        if (!tagsCache.some((t) => t.name === name)) {
          try {
            const res = await apiFetch("/tags", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ name }),
            });
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            await loadTags(); // refresh filter chips + cache with the new one
          } catch (err) {
            alert(`Could not create tag: ${err.message}`);
            wrap.replaceWith(renderTagChips(recipe));
            return;
          }
        }
        chosen = name;
      }
      try {
        await saveTags([...names, chosen]);
      } catch (err) {
        alert(`Could not add tag: ${err.message}`);
        wrap.replaceWith(renderTagChips(recipe));
      }
    });
    // Clicking away without choosing restores the "+" button.
    select.addEventListener("blur", () => {
      if (!busy) wrap.replaceWith(renderTagChips(recipe));
    });
    setTimeout(() => select.focus(), 0);
    return select;
  }

  const add = document.createElement("button");
  add.className = "tag-add";
  add.textContent = "+";
  add.title = "Add tag";
  add.addEventListener("click", () => add.replaceWith(makeAddSelect()));
  wrap.appendChild(add);

  return wrap;
}

// Share (9-5): ↗ swaps into a picker — friends drop-list + "someone else…"
// by email. The backend validates the recipient (404 for an unknown email)
// and auto-adds new recipients to the friends list for next time.
function makeShareButton(recipe) {
  const btn = document.createElement("button");
  btn.className = "share-btn";
  // Feather "share-2" — the standard web share icon (three linked dots).
  btn.innerHTML =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/>' +
    '<circle cx="18" cy="19" r="3"/>' +
    '<line x1="8.6" y1="10.7" x2="15.4" y2="6.3"/>' +
    '<line x1="8.6" y1="13.3" x2="15.4" y2="17.7"/></svg>Share';
  btn.title = "Share recipe";
  btn.addEventListener("click", async (e) => {
    e.stopPropagation();                  // don't expand the card
    btn.disabled = true;
    let friends = [];
    try {
      const res = await apiFetch("/friends");
      if (res.ok) friends = await res.json();
    } catch { /* offline — the picker still offers "someone else…" */ }
    btn.replaceWith(makeSharePicker(recipe, friends));
  });
  return btn;
}

function makeSharePicker(recipe, friends) {
  const select = document.createElement("select");
  select.className = "tag-select";
  select.addEventListener("click", (e) => e.stopPropagation());
  const restore = () => select.replaceWith(makeShareButton(recipe));

  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = "Share with…";
  placeholder.disabled = true;
  placeholder.selected = true;
  select.appendChild(placeholder);
  for (const f of friends) {
    const opt = document.createElement("option");
    opt.value = f.friend_email;
    opt.textContent = f.friend_email;
    select.appendChild(opt);
  }
  const other = document.createElement("option");
  other.value = "__other__";
  other.textContent = "✉ Someone else…";
  select.appendChild(other);

  let busy = false;                // guards the blur-restore mid-request
  select.addEventListener("change", async () => {
    busy = true;
    let to = select.value;
    if (to === "__other__") {
      to = (prompt("Recipient's email (they must have used this app):") || "").trim();
      if (!to) { restore(); return; }
    }
    try {
      const res = await apiFetch(`/recipes/${recipe.id}/share`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ to }),
      });
      if (!res.ok) {
        // Surface the backend's own message (e.g. "No user with the email …").
        const detail = (await res.json().catch(() => ({}))).detail;
        throw new Error(detail || `HTTP ${res.status}`);
      }
      alert(`Recipe shared with ${to}.`);
    } catch (err) {
      alert(`Could not share: ${err.message}`);
    }
    restore();
  });
  select.addEventListener("blur", () => { if (!busy) restore(); });
  setTimeout(() => select.focus(), 0);
  return select;
}

// Build one recipe card. Uses textContent/attributes (not innerHTML) so
// caption-derived text can't inject markup (XSS-safe).
function renderRecipeCard(recipe) {
  const card = document.createElement("article");
  card.className = "recipe-card";

  const del = document.createElement("button");
  del.className = "recipe-delete";
  del.textContent = "×";
  del.title = "Delete recipe";
  del.addEventListener("click", async (e) => {
    e.stopPropagation();                       // don't expand the card
    if (!confirm(`Delete "${recipe.title || "this recipe"}"? This can't be undone.`)) return;
    del.disabled = true;
    try {
      const res = await apiFetch(`/recipes/${recipe.id}`, { method: "DELETE" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      recipesCache = recipesCache.filter((r) => r.id !== recipe.id);
      persistList();
      card.remove();                           // drop just this card from the view
      // The database drops it from every meal by itself (FK cascade); mirror
      // that in the in-memory meals so the Meals tab doesn't show a ghost.
      for (const m of mealsCache) m.recipes = m.recipes.filter((r) => r.id !== recipe.id);
      mealsChanged();
    } catch (err) {
      alert(`Could not delete: ${err.message}`);
      del.disabled = false;
    }
  });
  card.appendChild(del);

  const edit = document.createElement("button");
  edit.className = "recipe-edit";
  edit.textContent = "✎";
  edit.title = "Edit recipe";
  edit.addEventListener("click", (e) => {
    e.stopPropagation();                       // don't expand the card
    card.replaceWith(renderEditForm(recipe));  // swap card -> edit form
  });
  card.appendChild(edit);

  if (recipe.thumbnail) {
    const img = document.createElement("img");
    img.referrerPolicy = "no-referrer";   // Instagram's CDN 403s cross-site referers
    // Thumbnails are ~250 KB each and a full list is 30+ cards, so eagerly
    // loading them all costs several MB before the first card is readable.
    // lazy = the browser fetches each one as it nears the viewport.
    img.loading = "lazy";
    img.src = recipe.thumbnail;
    img.alt = recipe.title || "Recipe";
    card.appendChild(img);
  }

  const title = document.createElement("h3");
  title.textContent = recipe.title || "Untitled";
  title.dir = "auto";                  // Hebrew -> RTL, English -> LTR (per title)
  card.appendChild(title);

  card.appendChild(renderTagChips(recipe));

  const tools = document.createElement("div");
  tools.className = "recipe-tools";
  tools.appendChild(makeFlagToggle(recipe, "is_favorite", "★", "☆", "Favorites"));
  tools.appendChild(makeFlagToggle(recipe, "is_up_next", "🔖", "🔖", "Up Next"));
  tools.appendChild(makeMealButton(recipe));        // meals.js
  tools.appendChild(makeShareButton(recipe));
  card.appendChild(tools);

  if (recipe.source_url) {
    const link = document.createElement("a");
    link.href = recipe.source_url;
    link.textContent = "Watch Video";
    link.target = "_blank";   // open in a new tab
    link.rel = "noopener";    // don't expose our page to the opened tab
    link.addEventListener("click", (e) => e.stopPropagation()); // don't toggle
    card.appendChild(link);
  }

  const details = renderDetails(recipe);
  card.appendChild(details);
  card.addEventListener("click", () => { details.hidden = !details.hidden; });

  return card;
}

// Build the in-place edit form that temporarily replaces a recipe card.
// Ingredients/steps are edited as plain text, one per line. Edited
// ingredients are saved as name-only (quantity/unit null) — cards display
// the same either way, we just stop guessing structure from free text.
function renderEditForm(recipe) {
  const card = document.createElement("article");
  card.className = "recipe-card editing";
  const form = document.createElement("form");
  form.className = "edit-form";

  // Small helper: a labelled field, so the form reads top-to-bottom.
  function field(labelText, el, tag = "label") {
    const label = document.createElement(tag);
    label.className = "field";
    label.textContent = labelText;
    label.appendChild(el);
    form.appendChild(label);
  }

  const titleIn = document.createElement("input");
  titleIn.type = "text";
  titleIn.value = recipe.title || "";
  titleIn.dir = "auto";
  field("Title", titleIn);

  const ingIn = document.createElement("textarea");
  ingIn.rows = 6;
  ingIn.dir = "auto";
  ingIn.value = (recipe.ingredients || []).map(formatIngredient).join("\n");
  field("Ingredients (one per line)", ingIn);

  const stepsIn = document.createElement("textarea");
  stepsIn.rows = 8;
  stepsIn.dir = "auto";
  stepsIn.value = (recipe.steps || []).join("\n");
  field("Steps (one per line)", stepsIn);

  // Photo: the widget only records an intent; nothing is sent until Save.
  // The text fields go over PATCH (JSON) while the photo needs its own
  // multipart request, so one save can be up to two calls.
  // "div", not the default label: clicking a label's text "clicks" the first
  // button inside it, which here would pop the camera open.
  const photo = makePhotoField(recipe.thumbnail || null);
  field("Photo", photo.el, "div");

  const buttons = document.createElement("div");
  buttons.className = "edit-buttons";
  const save = document.createElement("button");
  save.type = "submit";
  save.textContent = "Save";
  const cancel = document.createElement("button");
  cancel.type = "button";                     // type=button: don't submit
  cancel.textContent = "Cancel";
  cancel.addEventListener("click", () => {
    card.replaceWith(renderRecipeCard(recipe)); // discard edits, restore card
  });
  buttons.append(save, cancel);
  form.appendChild(buttons);

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const body = {
      title: titleIn.value.trim(),
      ingredients: toLines(ingIn.value).map((name) => ({ name, quantity: null, unit: null })),
      steps: toLines(stepsIn.value),
    };
    if (!body.title) { alert("Title cannot be empty."); return; }
    // Disabling alone looked like nothing happened on a cold server. Say so.
    const label = save.textContent;
    save.disabled = true;
    save.textContent = "Saving…";
    try {
      const res = await apiFetch(`/recipes/${recipe.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      // Reflect saved edits locally. The estimate was made from the old text,
      // so the server dropped it too.
      Object.assign(recipe, body, { nutrition: null });

      if (photo.action === "replace") {
        save.textContent = "Shrinking photo…";
        const blob = await downscaleImage(photo.file);
        save.textContent = "Uploading photo…";
        const fd = new FormData();
        fd.append("photo", blob, photo.file.name);
        const up = await apiFetch(`/recipes/${recipe.id}/photo`, { method: "POST", body: fd });
        if (!up.ok) throw new Error(`photo upload failed (HTTP ${up.status})`);
        // The URL the server returns already carries its own ?v= stamp (the
        // stored filename is stable, so replacing a photo would otherwise
        // reuse the cached image), so take it as given.
        recipe.thumbnail = (await up.json()).thumbnail;
        save.textContent = "Loading photo…";
        await imageReady(recipe.thumbnail);
      } else if (photo.action === "remove") {
        const rm = await apiFetch(`/recipes/${recipe.id}/photo`, { method: "DELETE" });
        if (!rm.ok) throw new Error(`photo removal failed (HTTP ${rm.status})`);
        recipe.thumbnail = null;
      }
      persistList();
      card.replaceWith(renderRecipeCard(recipe));
    } catch (err) {
      // The text edits may already be saved even if the photo step failed, so
      // say what went wrong and leave the form open rather than pretending.
      alert(`Could not save: ${err.message}`);
      save.disabled = false;
      save.textContent = label;
    }
  });

  card.appendChild(form);
  return card;
}

// Create a tag from the add form, then refresh the chips.
async function addTag(event) {
  event.preventDefault();           // don't reload the page on submit
  const input = document.getElementById("new-tag-name");
  const name = input.value.trim();
  if (!name) return;                // ignore empty; backend also guards (400)
  try {
    const res = await apiFetch("/tags", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    input.value = "";               // clear the box
    document.getElementById("add-tag-form").hidden = true;   // done — fold it away
    await loadTags();               // repaint chips, now including the new one
  } catch (err) {
    alert(`Could not add tag: ${err.message}`);
  }
}

document.getElementById("add-tag-form").addEventListener("submit", addTag);

// Import a recipe from a pasted URL via POST /import (slow: fetch + LLM parse).
async function importRecipe(event) {
  event.preventDefault();
  const input = document.getElementById("import-url");
  const button = event.target.querySelector("button");
  const status = document.getElementById("import-status");
  const url = input.value.trim();
  if (!url) return;

  button.disabled = true;                       // prevent double-submit
  status.hidden = false;
  status.textContent = "Importing… this can take 10–30s.";
  try {
    const res = await apiFetch("/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const recipe = await res.json();
    input.value = "";
    status.textContent = `Added: ${recipe.title || "Untitled"}`;
    setAddPanel(false);                          // done — back to the recipes
    await loadRecipes();                         // show the new recipe
  } catch (err) {
    status.textContent = `Import failed: ${err.message}`;
  } finally {
    button.disabled = false;                     // always re-enable
  }
}

document.getElementById("import-form").addEventListener("submit", importRecipe);

// Manual entry (8-2): the toggle reveals a form; submit POSTs /recipes.
const manualForm = document.getElementById("manual-form");
// The same camera/gallery widget as the edit form, mounted into the static form.
const manualPhoto = makePhotoField();
document.getElementById("manual-photo-box").appendChild(manualPhoto.el);
document.getElementById("manual-toggle").addEventListener("click", () => {
  manualForm.hidden = !manualForm.hidden;
});
document.getElementById("manual-cancel").addEventListener("click", () => {
  manualForm.reset();
  manualPhoto.reset();      // form.reset() only knows about real form fields
  manualForm.hidden = true;
});
manualForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const status = document.getElementById("import-status");
  const title = document.getElementById("manual-title").value.trim();
  if (!title) return;                    // required attr guards; belt+braces
  const body = {
    title,
    ingredients: toLines(document.getElementById("manual-ingredients").value)
      .map((name) => ({ name, quantity: null, unit: null })),
    steps: toLines(document.getElementById("manual-steps").value),
  };
  const save = manualForm.querySelector('button[type="submit"]');
  const label = save.textContent;
  save.disabled = true;
  save.textContent = "Saving…";   // a disabled button alone reads as "nothing happened"
  try {
    const res = await apiFetch("/recipes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const rec = await res.json();
    const photo = manualPhoto.file;
    if (photo) {
      // FormData = the browser's multipart encoding; no manual Content-Type
      // header, or the boundary marker is lost and the upload breaks.
      save.textContent = "Shrinking photo…";
      const blob = await downscaleImage(photo);
      const fd = new FormData();
      fd.append("photo", blob, photo.name);
      save.textContent = "Uploading photo…";
      const up = await apiFetch(`/recipes/${rec.id}/photo`, { method: "POST", body: fd });
      if (!up.ok) alert("Recipe saved, but the photo upload failed.");
    }
    manualForm.reset();
    manualPhoto.reset();
    manualForm.hidden = true;
    setAddPanel(false);
    status.hidden = false;
    status.textContent = `Added: ${title}`;
    await loadRecipes();
  } catch (err) {
    alert(`Could not save: ${err.message}`);
  } finally {
    save.disabled = false;
    save.textContent = label;
  }
});

// Remove a tag (after confirm), then refresh chips + recipes.
async function deleteTag(id, label) {
  if (!confirm(`Delete "${label}"? Its recipes will become Untagged.`)) return;
  try {
    const res = await apiFetch(`/tags/${id}`, { method: "DELETE" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    await loadTags();         // repaint chips without the deleted one
    await loadRecipes();      // recipes may have become Untagged
  } catch (err) {
    alert(`Could not delete tag: ${err.message}`);
  }
}

// Shared-with-me inbox (9-6): pending offers land here. Add copies the
// recipe into this cookbook, Dismiss declines. Hidden when empty.
async function loadSharedInbox() {
  const section = document.getElementById("shared-inbox");
  const list = document.getElementById("shared-list");
  let offers = [];
  try {
    const res = await apiFetch("/shared");
    if (res.ok) offers = await res.json();
  } catch { /* offline — leave the section hidden */ }
  section.hidden = offers.length === 0;
  list.innerHTML = "";
  for (const offer of offers) list.appendChild(renderOffer(offer));
}

function renderOffer(offer) {
  const row = document.createElement("div");
  row.className = "shared-offer";
  if (offer.recipes?.thumbnail) {
    const img = document.createElement("img");
    img.referrerPolicy = "no-referrer";
    img.src = offer.recipes.thumbnail;
    img.alt = "";
    row.appendChild(img);
  }
  const text = document.createElement("span");
  text.className = "offer-title";
  text.dir = "auto";
  text.textContent = `${offer.recipes?.title || "Untitled"} — from ${offer.from_owner}`;
  row.appendChild(text);

  // One handler for both buttons: hit the endpoint, repaint the inbox.
  function actionButton(label, cls, path, refreshRecipes) {
    const btn = document.createElement("button");
    btn.className = cls;
    btn.textContent = label;
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      row.classList.add("pending");   // fade NOW; the repaint confirms later
      try {
        const res = await apiFetch(`/shared/${offer.id}/${path}`, { method: "POST" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        await loadSharedInbox();
        if (refreshRecipes) await loadRecipes();
      } catch (err) {
        alert(`Could not ${label.toLowerCase()}: ${err.message}`);
        row.classList.remove("pending");
        btn.disabled = false;
      }
    });
    return btn;
  }
  row.appendChild(actionButton("Add", "offer-add", "accept", true));
  row.appendChild(actionButton("Dismiss", "offer-dismiss", "dismiss", false));
  return row;
}

// Deliver queued shares from the page. Background Sync alone proved
// unreliable: Chrome stops retrying after ~3 attempts, and each attempt can
// die against Render's ~50s cold start — entries then sit in IndexedDB
// forever. Opening the app is now the guaranteed delivery path; the SW sync
// remains as a best-effort fast path. Mirrors sw.js's rule:
// ok -> remove; 4xx -> keep, marked failed with the reason; 5xx/network -> keep.
async function drainPendingShares() {
  const banner = document.getElementById("pending-shares");
  let shares;
  try { shares = await listShares(); } catch { return; }  // IndexedDB unavailable
  const pending = shares.filter((s) => !s.failed);
  if (pending.length) {
    banner.hidden = false;
    let saved = 0;
    let rejected = 0;
    for (const [i, share] of pending.entries()) {
      banner.textContent = `Saving ${pending.length} pending shared recipe(s)… (${i} done)`;
      try {
        // Queued entries carry who shared them; that owner wins over whoever
        // is logged in now (someone else may have opened the app since).
        const res = await apiFetch("/import", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...(share.owner ? { "X-User": share.owner } : {}),
          },
          body: JSON.stringify({ url: share.url }),
        });
        if (res.ok) {
          await removeShare(share.id);
          saved++;
        } else if (res.status >= 400 && res.status < 500) {
          await markShareFailed(share, await rejectionReason(res));
          rejected++;
        }
      } catch { /* offline / server down — keep queued for the next visit */ }
    }
    // Rejections get their own banner below, so this one only reports
    // what was saved and what is still waiting for a retry.
    const waiting = pending.length - saved - rejected;
    const parts = [];
    if (saved) parts.push(`Saved ${saved} shared recipe(s).`);
    if (waiting) parts.push(`${waiting} will retry on the next visit.`);
    banner.textContent = parts.join(" ");
    banner.hidden = !parts.length;
    setTimeout(() => { banner.hidden = true; }, 6000);
    if (saved) await loadRecipes();
  }
  await showRejectedShares();
}

// Shares the server rejected (a bad or unsupported link), shown until
// dismissed. The server's reason names the link itself, so a failed share
// says exactly what arrived instead of vanishing.
async function showRejectedShares() {
  const banner = document.getElementById("rejected-shares");
  let rejected;
  try { rejected = (await listShares()).filter((s) => s.failed); } catch { return; }
  if (!rejected.length) { banner.hidden = true; return; }
  const msg = document.createElement("span");
  // textContent, never innerHTML: the reason quotes a link from outside.
  msg.textContent = `Couldn't import ${rejected.length} shared link(s): `
    + rejected.map((s) => s.error).join(" · ");
  const dismiss = document.createElement("button");
  dismiss.type = "button";
  dismiss.textContent = "Dismiss";
  dismiss.addEventListener("click", async () => {
    for (const s of rejected) {
      try { await removeShare(s.id); } catch { /* already gone */ }
    }
    banner.hidden = true;
  });
  banner.replaceChildren(msg, dismiss);
  banner.hidden = false;
}

// Boot: tags first so card pickers have the cache; recipes render
// before the (possibly slow, cold-start) queue drain so the app is usable
// immediately.
function boot() {
  loadTags().then(loadRecipes).then(drainPendingShares).then(loadSharedInbox);
  loadMeals();   // independent of the chain above; fills the Meals tab + 🍽 buttons
}

// Login gate (5-3c): with a stored identity, boot straight in; without one,
// show the login screen and boot after the email is saved.
const loginScreen = document.getElementById("login-screen");
const userBadge = document.getElementById("user-badge");

// The badge is just a 👤 icon (saves header width on phones); the email
// itself is revealed on tap, alongside the switch-user prompt.
let currentUserEmail = null;
function showUserBadge(email) {
  currentUserEmail = email;
  userBadge.textContent = "👤";
  userBadge.title = email;   // long-press / hover shows it too
  userBadge.hidden = false;
}

// The 👤 badge toggles a small dropdown (email + switch-user), instead of
// a native confirm — smoother, and it stays inside the app's own styling.
const userMenu = document.getElementById("user-menu");
userBadge.addEventListener("click", (e) => {
  e.stopPropagation();                       // don't trip the outside-click close
  document.getElementById("user-menu-email").textContent = currentUserEmail;
  userMenu.hidden = !userMenu.hidden;
});
document.getElementById("user-menu-switch").addEventListener("click", () => {
  localStorage.removeItem(USER_KEY);         // clear identity, start over
  localStorage.removeItem(LIST_CACHE_KEY);   // and their recipes with it
  location.reload();
});

// Share the app itself (not a recipe): the phone's native share sheet when
// the browser has one (Web Share API — feature detection, not browser
// sniffing), else copy the link. location.origin, not a hard-coded address,
// so the link is always the site the person is actually using.
const shareAppBtn = document.getElementById("share-app");
const SHARE_APP_LABEL = shareAppBtn.textContent;
shareAppBtn.addEventListener("click", async () => {
  const url = location.origin + "/";
  if (navigator.share) {
    try {
      await navigator.share({
        title: "Digital CookBook",
        text: "My recipe book — save recipes from Instagram, TikTok, YouTube and Facebook:",
        url,
      });
      return;
    } catch (e) {
      if (e.name === "AbortError") return;   // they closed the share sheet
    }
  }
  // No share sheet (most desktops) or it failed: copy the link instead.
  const ok = await copyText(url);
  shareAppBtn.textContent = ok ? "✓ Link copied" : "Copy failed";
  setTimeout(() => { shareAppBtn.textContent = SHARE_APP_LABEL; }, 2000);
});

// 5-3f: erase everything belonging to the signed-in user. The backend refuses
// to delete anyone else (403 unless X-User matches), so the damage is bounded
// to the person clicking — but for them it is total and there is no undo.
//
// Hence two gates, not one: a confirm() that states the consequence, then
// typing the address out in full. A second "are you sure?" trains people to
// click through; retyping the address cannot be done by reflex.
const deleteBtn = document.getElementById("user-menu-delete");
deleteBtn.addEventListener("click", async () => {
  const email = localStorage.getItem(USER_KEY);
  const count = recipesCache.length;
  if (!confirm(
    `Delete EVERYTHING in ${email}'s cookbook?

` +
    `${count} recipe(s), all tags, and every recipe shared with you.

` +
    `This cannot be undone.`
  )) return;
  const typed = prompt(`To confirm, type the address:
${email}`);
  if (typed === null) return;                       // cancelled at the prompt
  if (typed.trim().toLowerCase() !== email) {
    alert("That does not match — nothing was deleted.");
    return;
  }
  deleteBtn.disabled = true;
  deleteBtn.textContent = "Deleting…";
  try {
    const res = await apiFetch(`/users/${encodeURIComponent(email)}`, { method: "DELETE" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const out = await res.json();
    localStorage.removeItem(cartKey());      // named after the user, so before USER_KEY goes
    localStorage.removeItem(USER_KEY);
    localStorage.removeItem(LIST_CACHE_KEY);
    alert(`Deleted ${out.recipes} recipe(s) and ${out.tags} tag(s). Goodbye!`);
    location.reload();                              // back to the login screen
  } catch (err) {
    alert(`Could not delete: ${err.message}`);
    deleteBtn.disabled = false;
    deleteBtn.textContent = "Delete my cookbook";
  }
});
// Tap anywhere outside the menu closes it.
document.addEventListener("click", (e) => {
  if (!userMenu.hidden && !userMenu.contains(e.target)) userMenu.hidden = true;
});

document.getElementById("login-form").addEventListener("submit", (e) => {
  e.preventDefault();
  // Normalize (trim + lowercase) so "Omer@x" and "omer@x" are one cookbook.
  const email = document.getElementById("login-email").value.trim().toLowerCase();
  if (!email) return;
  localStorage.setItem(USER_KEY, email);
  apiFetch("/users", { method: "POST" }).catch(() => {}); // fire-and-forget
  loginScreen.hidden = true;
  showUserBadge(email);
  boot();
});

const storedUser = localStorage.getItem(USER_KEY);
if (storedUser) {
  showUserBadge(storedUser);
  boot();
} else {
  loginScreen.hidden = false;
}

// Install guide: auto-open the tab matching the visitor's phone; the tab
// pills let them switch anyway (covers iPads that report a Mac userAgent).
const installGuide = document.getElementById("install-guide");

function detectPlatform() {
  return /iPhone|iPad|iPod/.test(navigator.userAgent) ? "ios" : "android";
}

function selectGuideTab(platform) {
  document.getElementById("guide-android").hidden = platform !== "android";
  document.getElementById("guide-ios").hidden = platform !== "ios";
  document.querySelectorAll(".guide-tab").forEach((tab) =>
    tab.classList.toggle("active", tab.dataset.platform === platform)
  );
}

function openInstallGuide() {
  selectGuideTab(detectPlatform());
  installGuide.hidden = false;
}

document.getElementById("install-help").addEventListener("click", openInstallGuide);
document.getElementById("login-install-help").addEventListener("click", openInstallGuide);
document.getElementById("install-guide-close").addEventListener("click", () => {
  installGuide.hidden = true;
});
document.querySelectorAll(".guide-tab").forEach((tab) =>
  tab.addEventListener("click", () => selectGuideTab(tab.dataset.platform))
);

// Usage guide: same overlay pattern, no tabs — plain open/close.
const usageGuide = document.getElementById("usage-guide");
document.getElementById("usage-help").addEventListener("click", () => {
  usageGuide.hidden = false;
});
document.getElementById("usage-guide-close").addEventListener("click", () => {
  usageGuide.hidden = true;
});

// Register the service worker (enables PWA install + Web Share Target).
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("sw.js").catch((err) =>
    console.warn("SW registration failed:", err)
  );
}
