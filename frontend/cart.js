// The Cart tab — one shopping list, collected from any number of recipes.
//
// The marks on a recipe (shopping.js) are a selection: "this is what I lack".
// The cart is what you take to the shop, so it outlives the recipe you were
// looking at and remembers what is already in your bag.
//
// Like the marks it lives in localStorage: instant, and it works with no
// signal in the shop. The key holds the user's email, so people sharing one
// device never see each other's cart.
//
// Shape: [{ id: 138, title: "Rice", items: [{ text: "2 cups rice", bought: false }] }]
const CART_EVENT = "cart-changed";

const cartKey = () => `cookbook-cart:${localStorage.getItem(USER_KEY) || ""}`;

function readCart() {
  try {
    const cart = JSON.parse(localStorage.getItem(cartKey()));
    return Array.isArray(cart) ? cart : [];
  } catch {
    return [];      // corrupt, or storage blocked — both mean "empty"
  }
}

function writeCart(cart) {
  try {
    // A recipe with nothing left to buy leaves the cart with its last item.
    localStorage.setItem(cartKey(), JSON.stringify(cart.filter((g) => g.items.length)));
  } catch { /* private mode / quota — nothing was saved, and the screen shows it */ }
  publish(CART_EVENT);
}

// Adding twice never doubles an item; adding one you already bought means
// you need it again.
function addToCart(recipe, texts) {
  const cart = readCart();
  let group = cart.find((g) => g.id === recipe.id);
  if (!group) {
    group = { id: recipe.id, items: [] };
    cart.push(group);
  }
  group.title = recipe.title || "Untitled";
  for (const text of texts) {
    const item = group.items.find((i) => i.text === text);
    if (item) item.bought = false; else group.items.push({ text, bought: false });
  }
  writeCart(cart);
}

// The marks on a recipe and its items in the cart are linked: whatever leaves
// one leaves the other, so the two lists never disagree. Every removal, on
// either side, goes through here. DROPS: [{ id: recipe id, texts: [text] }].
// Ticking an item as bought is not a removal: it is still on the list.
function dropEverywhere(drops) {
  const marks = readAllMissing();
  let cart = readCart();
  for (const { id, texts } of drops) {
    const gone = new Set(texts);
    const left = (marks[id] || []).filter((t) => !gone.has(t));
    if (left.length) marks[id] = left; else delete marks[id];
    cart = cart.map((g) => (g.id === id ? { ...g, items: g.items.filter((i) => !gone.has(i.text)) } : g));
  }
  writeAllMissing(marks);
  writeCart(cart);
}

// The cart's own groups, in the shape dropEverywhere takes.
const cartDrops = (cart, which) =>
  cart.map((g) => ({ id: g.id, texts: g.items.filter(which).map((i) => i.text) }));

// What is still to buy, in the shape the share buttons and the count expect.
function cartToBuy() {
  return readCart()
    .map((g) => ({ ...g, items: g.items.filter((i) => !i.bought).map((i) => i.text) }))
    .filter((g) => g.items.length);
}

// "Add to cart" for whatever getPicks() returns: [{ recipe, items: [text] }].
// Used by every shopping bar and by the Fridge tab.
function renderCartButton(className, getPicks) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = className;
  const paint = () => {
    const waiting = new Map(cartToBuy().map((g) => [g.id, g.items]));
    button.disabled = getPicks().every(({ recipe, items }) =>
      items.every((text) => waiting.get(recipe.id)?.includes(text)));
    button.textContent = button.disabled ? "✓ In your cart" : "Add to cart";
  };
  button.addEventListener("click", (e) => {
    e.stopPropagation();               // a tap on the card would open or fold it
    for (const { recipe, items } of getPicks()) addToCart(recipe, items);
  });
  paint();
  subscribe(button, CART_EVENT, paint);
  subscribe(button, MISSING_EVENT, paint);   // the selection itself changed
  return button;
}

// Redraws the whole tab; showView (meals.js) calls it when the tab opens.
function renderCart() {
  const box = document.getElementById("cart");
  const cart = readCart();
  box.innerHTML = "";
  if (!cart.length) {
    const empty = document.createElement("p");
    empty.className = "cart-empty";
    empty.textContent = "Your cart is empty. Open a recipe, tap what you're missing, then Add to cart.";
    box.appendChild(empty);
    return;
  }
  box.append(renderCartBar(cart), ...cart.map(renderCartGroup));
}
document.addEventListener(CART_EVENT, renderCart);

function renderCartBar(cart) {
  const bar = document.createElement("div");
  bar.className = "shopping-bar";
  const left = cartToBuy().reduce((sum, g) => sum + g.items.length, 0);
  const count = document.createElement("span");
  count.className = "shopping-count";
  count.textContent = left ? `🛒 ${left} to buy` : "All bought ✓";
  bar.appendChild(count);
  if (left) bar.append(...renderShareButtons(cartToBuy));

  if (cart.some((g) => g.items.some((i) => i.bought))) {
    bar.appendChild(makeBarButton("Remove bought", "shopping-clear", () =>
      dropEverywhere(cartDrops(readCart(), (i) => i.bought))));
  }
  bar.appendChild(makeBarButton("Clear all", "shopping-clear", () => {
    if (confirm("Empty the whole cart?")) dropEverywhere(cartDrops(readCart(), () => true));
  }));
  return bar;
}

// One recipe's items. Tap a row when it's in your bag; tap again to undo.
// × takes the item off the list, and its mark off the recipe.
function renderCartGroup(group) {
  const section = document.createElement("section");
  section.className = "cart-group";
  const title = document.createElement("h3");
  title.dir = "auto";
  title.textContent = group.title;
  const ul = document.createElement("ul");
  ul.className = "ingredient-list";
  for (const { text, bought } of group.items) {
    const li = document.createElement("li");
    li.dir = "auto";                   // Hebrew -> RTL, English -> LTR (per item)
    const label = document.createElement("span");
    label.textContent = text;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "cart-remove";
    remove.textContent = "×";
    remove.setAttribute("aria-label", `Remove ${text}`);
    remove.addEventListener("click", (e) => {
      e.stopPropagation();             // the row's own tap means "bought"
      dropEverywhere([{ id: group.id, texts: [text] }]);
    });
    li.append(label, remove);
    li.setAttribute("role", "checkbox");
    li.setAttribute("aria-checked", bought);
    li.classList.toggle("bought", bought);
    li.addEventListener("click", () => {
      const cart = readCart();
      const item = cart.find((g) => g.id === group.id)?.items.find((i) => i.text === text);
      if (item) item.bought = !item.bought;
      writeCart(cart);
    });
    ul.appendChild(li);
  }
  section.append(title, ul);
  return section;
}
