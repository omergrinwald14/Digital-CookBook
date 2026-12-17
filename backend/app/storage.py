"""Persistence layer — saves recipes into our Supabase (Postgres) database.

Isolates all database access behind simple functions (save_recipe, ...), so the
rest of the app never deals with Supabase directly. Uses the secret key, which
runs server-side only and bypasses Row Level Security.
"""

import functools
import hashlib
import io
import os
import threading
import time
from pathlib import Path

import requests
from PIL import Image, ImageOps
from dotenv import load_dotenv
from supabase import Client, create_client

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")


# Module-level singleton: created once, reused for every request. Creating a
# fresh client per call skipped connection pooling — each request re-paid the
# (currently ~11s) TLS/connect cost and leaked the connection, stalling the
# server. One shared client keeps the pool warm (~0.2s per query).
_client_instance: Client | None = None


def _client() -> Client:
    """Return the shared Supabase client, creating it once on first use."""
    global _client_instance
    if _client_instance is None:
        if not (SUPABASE_URL and SUPABASE_KEY):
            raise RuntimeError("SUPABASE_URL / SUPABASE_KEY missing in backend/.env")
        _client_instance = create_client(SUPABASE_URL, SUPABASE_KEY)
    return _client_instance


# The shared client uses one synchronous HTTP/2 connection, which isn't safe
# under concurrent use from FastAPI's threadpool (Windows raises WinError 10035
# when two requests race). Serialize all DB access through one lock — fine at
# personal-app scale. RLock so a decorated fn can call another without deadlock.
_lock = threading.RLock()


def _synchronized(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _lock:
            return fn(*args, **kwargs)
    return wrapper


# Reserved filter values, never real tags: they mean "no tag" to the frontend,
# so they must not resolve to a row even if someone creates one by that name.
RESERVED_TAG_NAMES = ("Untagged", "Unknown")


def _tag_ids(client: Client, names, owner: str) -> dict[str, int]:
    """Map several of OWNER's tag NAMES to their ids in ONE query.

    Owner-scoped: two users can each have a "Pasta" with different ids.
    Names that do not exist are simply absent from the result, which is how
    the "null -> Untagged" rule is enforced at the database boundary.

    One query, not one per name: every round trip crosses from Oregon to
    Mumbai, so a two-tag save was paying half a second just to look up ids
    it could have fetched together.
    """
    wanted = [n for n in dict.fromkeys(names or [])
              if n and n not in RESERVED_TAG_NAMES]
    if not wanted:
        return {}      # .in_(..., []) is an error in PostgREST — short-circuit
    rows = (
        client.table("tags")
        .select("id, name")
        .eq("owner", owner)
        .in_("name", wanted)
        .execute()
    ).data
    return {r["name"]: r["id"] for r in rows}


def _tag_id(client: Client, name: str | None, owner: str) -> int | None:
    """Map ONE of OWNER's tag names to its id, or None. Thin wrapper on
    _tag_ids so there is a single definition of how a name resolves."""
    return _tag_ids(client, [name], owner).get(name)


@_synchronized
def list_tags(*, owner: str) -> list[dict]:
    """Return OWNER's tags (id + name), sorted by name.

    A plain SELECT — the read counterpart to save_recipe's INSERT.
    """
    client = _client()
    result = (
        client.table("tags")
        .select("id, name")
        .eq("owner", owner)
        .order("name")
        .execute()
    )
    return result.data


@_synchronized
def create_tag(name: str, *, owner: str) -> dict:
    """Insert a new tag for OWNER and return the stored row (id + name).

    The write counterpart to list_tags. Duplicates are per owner (each
    user can have their own "Pasta"); they raise ValueError (endpoint turns it
    into a 409). The module lock makes the check-then-insert atomic, mirroring
    save_recipe's dedupe pattern.
    """
    client = _client()
    if _tag_id(client, name, owner) is not None:
        raise ValueError(f"tag {name!r} already exists")
    result = (
        client.table("tags").insert({"name": name, "owner": owner}).execute()
    )
    return result.data[0]


@_synchronized
def delete_tag(tag_id: int, *, owner: str) -> None:
    """Delete one of OWNER's tags; its recipes fall back to Untagged.

    Ownership is checked FIRST — before any mutation — so a wrong/foreign id
    can't delete another user's tag (LookupError -> 404 at the endpoint).
    Then a single DELETE: the recipe_tags join rows go with it via the FK's
    ON DELETE CASCADE, and the recipes themselves are untouched, which is
    what "deleting a tag leaves its recipes Untagged" means. The old manual
    "detach recipes.tag_id first" step is gone with the column itself (7-11).
    """
    client = _client()
    owned = (
        client.table("tags")
        .select("id")
        .eq("id", tag_id)
        .eq("owner", owner)
        .limit(1)
        .execute()
    )
    if not owned.data:
        raise LookupError(f"tag {tag_id} not found")
    client.table("tags").delete().eq("id", tag_id).execute()


@_synchronized
def list_recipes(
    tags: list[str] | None = None,
    collection: str | None = None,
    *,
    owner: str,
) -> list[dict]:
    """Return one owner's recipes (newest first), optionally filtered.

    `owner` scopes every query — users only ever see their own rows (5-3).
    `tags` is a list of tag names combined with AND — a recipe must carry
    EVERY one. The special value "Untagged" (used alone by the frontend)
    filters to recipes with no recipe_tags rows. `collection` filters by a
    cross-cutting flag: "favorites" -> is_favorite, "up_next" -> is_up_next.
    Each returned recipe carries "tags": a name-sorted list of
    {id, name} dicts read from the join table (empty list = Untagged).
    """
    client = _client()
    query = (
        client.table("recipes")
        .select("*, recipe_tags(tags(id, name))")
        .eq("owner", owner)
        .order("created_at", desc=True)
    )
    if tags and "Untagged" in tags:
        # Embed anti-join: keep only recipes with NO recipe_tags rows.
        query = query.is_("recipe_tags", "null")
    elif tags:
        # Two-step filter: names -> tag ids -> recipe ids. A filtered !inner
        # embed would hide the recipe's OTHER tags in the response, so plain
        # queries + Python beat one clever query here.
        wanted = list(dict.fromkeys(tags))
        found = _tag_ids(client, wanted, owner)
        if len(found) != len(wanted):
            return []          # an unknown tag name -> nothing can match ALL
        tag_ids = set(found.values())
        rows = (
            client.table("recipe_tags")
            .select("recipe_id, tag_id")
            .in_("tag_id", list(tag_ids))
            .execute()
        )
        # AND-intersection (PostgREST has no GROUP BY/HAVING): a recipe
        # qualifies only when it matched every requested tag id.
        matched: dict[int, set] = {}
        for row in rows.data:
            matched.setdefault(row["recipe_id"], set()).add(row["tag_id"])
        ids = [rid for rid, got in matched.items() if len(got) == len(tag_ids)]
        if not ids:
            return []          # .in_("id", []) would error — short-circuit
        query = query.in_("id", ids)
    if collection == "favorites":
        query = query.eq("is_favorite", True)
    elif collection == "up_next":
        query = query.eq("is_up_next", True)
    recipes = query.execute().data
    # Flatten the nested embed ([{tags: {id, name}}, ...]) into a simple
    # name-sorted list the frontend reads as recipe.tags.
    for r in recipes:
        r["tags"] = sorted(
            (rt["tags"] for rt in r.pop("recipe_tags", []) if rt.get("tags")),
            key=lambda t: t["name"],
        )
    return recipes


# Cards render 220-400px wide and crop to a 160px strip, so 800px is already
# more than a retina phone can show. Quality 82 is the usual "can't tell the
# difference" point for photos.
THUMB_MAX_DIM = 800
THUMB_QUALITY = 82

# A year. Safe because every stored URL is stable for its content: imported
# files are named after a hash of the source post, and uploaded ones carry a
# ?v= stamp that changes whenever the picture does. Supabase's default is
# no-cache, which made every card revalidate against Mumbai on every load.
THUMB_CACHE_SECONDS = "31536000"


def _shrink_image(data: bytes, content_type: str) -> tuple[bytes, str]:
    """Re-encode an image down to THUMB_MAX_DIM as JPEG.

    Returns (bytes, content_type) — the ORIGINAL pair if anything goes wrong
    or if shrinking wouldn't help. Storing a needlessly large picture is a
    performance problem; failing an import over one is a correctness problem,
    so every error here falls back rather than raises.
    """
    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)     # honour the phone's rotation flag
        img.thumbnail((THUMB_MAX_DIM, THUMB_MAX_DIM))   # in place, keeps aspect
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")           # JPEG has no alpha channel
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=THUMB_QUALITY, optimize=True)
        shrunk = buf.getvalue()
        if len(shrunk) < len(data):
            return shrunk, "image/jpeg"
    except Exception:
        pass        # unreadable or exotic format — keep what we were given
    return data, content_type


def store_thumbnail(source_url: str, thumbnail_url: str | None) -> str | None:
    """Copy an Instagram thumbnail into our own Supabase Storage bucket.

    Instagram's CDN URLs expire after days and browsers refuse to embed them
    (Cross-Origin-Resource-Policy), so at import time we download the image
    server-side and keep a permanent copy. Returns our public URL, or None on
    any failure — an import must never crash over a missing picture.

    The download runs OUTSIDE the lock — it can take up to 30s and doesn't
    touch the shared client; only the Supabase upload needs serializing.
    """
    if not thumbnail_url:
        return None
    try:
        image = requests.get(thumbnail_url, timeout=30)
        image.raise_for_status()
        # Shrink before storing: this is the one moment the bytes are already
        # in memory, and the result is written once but read on every list load.
        content, content_type = _shrink_image(image.content, "image/jpeg")
        # Stable filename per post: re-importing overwrites instead of piling up.
        name = hashlib.md5(source_url.encode()).hexdigest() + ".jpg"
        with _lock:
            client = _client()
            client.storage.from_("thumbnails").upload(
                name,
                content,
                file_options={"content-type": content_type, "upsert": "true",
                              "cache-control": THUMB_CACHE_SECONDS},
            )
            return client.storage.from_("thumbnails").get_public_url(name)
    except Exception:
        return None


@_synchronized
def set_recipe_photo(recipe_id: int, content: bytes, content_type: str, *, owner: str) -> dict:
    """Store an uploaded cover photo and point the recipe's thumbnail at it.

    Stable name per recipe: re-uploading replaces the old photo instead of
    piling up files. Ownership-checked like every other per-recipe write.
    """
    client = _client()
    found = (client.table("recipes").select("id")
             .eq("id", recipe_id).eq("owner", owner).execute())
    if not found.data:
        raise LookupError(f"Recipe {recipe_id} not found")
    name = f"manual-{recipe_id}"
    # The browser already downscales before sending, but the API is public and
    # the iOS Shortcut is not a browser — so enforce it here too.
    content, content_type = _shrink_image(content, content_type)
    client.storage.from_("thumbnails").upload(
        name, content,
        file_options={"content-type": content_type, "upsert": "true",
                      "cache-control": THUMB_CACHE_SECONDS},
    )
    # The filename is stable, so replacing a photo does NOT change the URL —
    # and with a year-long cache that would pin the old picture on every
    # client. The stamp makes each replacement its own cacheable URL.
    url = client.storage.from_("thumbnails").get_public_url(name)
    url += ("&" if "?" in url else "?") + f"v={int(time.time())}"
    # .eq("owner") on the write as well as the check above: the ownership
    # test and the update are two separate round trips, so the filter is what
    # actually guarantees we never write to someone else's row.
    result = (client.table("recipes").update({"thumbnail": url})
              .eq("id", recipe_id).eq("owner", owner).execute())
    return result.data[0]


@_synchronized
def clear_recipe_photo(recipe_id: int, *, owner: str) -> dict:
    """Remove OWNER's recipe's cover photo and return the updated row.

    The DB column is always cleared. The stored FILE is only deleted when we
    uploaded it ourselves (name "manual-<id>", unique to this one recipe).
    Imported thumbnails are named after a hash of the source URL, so two
    family members who imported the same reel point at the SAME object —
    deleting it here would silently blank the other person's card too.
    """
    client = _client()
    found = (client.table("recipes").select("id, thumbnail")
             .eq("id", recipe_id).eq("owner", owner).limit(1).execute())
    if not found.data:
        raise LookupError(f"Recipe {recipe_id} not found")
    thumbnail = found.data[0].get("thumbnail") or ""
    result = (client.table("recipes").update({"thumbnail": None})
              .eq("id", recipe_id).eq("owner", owner).execute())
    name = f"manual-{recipe_id}"
    if f"/{name}" in thumbnail:
        try:
            client.storage.from_("thumbnails").remove([name])
        except Exception:
            pass   # an orphaned file is harmless; a failed cleanup must not 500
    return result.data[0]


@_synchronized
def find_recipe_by_url(source_url: str, *, owner: str) -> dict | None:
    """Return OWNER's stored recipe for a source_url, or None if not saved yet.

    Dedupe is per user: two family members can each save the same reel into
    their own cookbook. Lets /import short-circuit on a known duplicate BEFORE
    paying for the Apify fetch + Gemini parse (save_recipe also uses it as a
    last-line guard).

    Carries "tags" like every other recipe-returning function: /import hands
    this row straight back when it recognises a URL, and a caller should not
    have to know whether a recipe was freshly imported or recognised in order
    to know whether it can read .tags.
    """
    client = _client()
    result = (
        client.table("recipes")
        .select("*, recipe_tags(tags(id, name))")
        .eq("source_url", source_url)
        .eq("owner", owner)
        .limit(1)
        .execute()
    )
    if not result.data:
        return None
    row = result.data[0]
    row["tags"] = sorted(
        (rt["tags"] for rt in row.pop("recipe_tags", []) if rt.get("tags")),
        key=lambda t: t["name"],
    )
    return row


@_synchronized
def save_recipe(recipe: dict, *, owner: str) -> dict:
    """Insert a parsed recipe for OWNER and return the stored row (new id).

    Idempotent on (source_url, owner): importing the same reel twice
    (double-submit, share + paste, or a Background Sync retry) returns the
    existing row instead of creating a duplicate — but different owners each
    get their own copy. The module lock makes this check-then-insert atomic
    (RLock, so the nested find_recipe_by_url call is fine).

    Args:
        recipe: dict with title, tags (list of names), ingredients, steps,
                source_url, thumbnail — the shape returned by POST /import.
        owner:  the saving user's identity, stamped onto the row.
    """
    client = _client()

    source_url = recipe.get("source_url")
    if source_url:
        existing = find_recipe_by_url(source_url, owner=owner)
        if existing:
            return existing          # already saved — return it, don't duplicate

    row = {
        "title": recipe.get("title"),
        "source_url": recipe.get("source_url"),
        "thumbnail": recipe.get("thumbnail"),
        "ingredients": recipe.get("ingredients"),  # list -> stored as jsonb
        "steps": recipe.get("steps"),              # list -> stored as jsonb
        "owner": owner,
    }
    result = client.table("recipes").insert(row).execute()
    stored = result.data[0]
    # Tags land ONLY in the join table now (7-10); recipes.tag_id is dead
    # weight until 7-11 drops it. Unknown names and repeats drop out.
    found = _tag_ids(client, recipe.get("tags"), owner)
    tag_rows = [{"recipe_id": stored["id"], "tag_id": tid}
                for tid in dict.fromkeys(found.values())]
    if tag_rows:
        client.table("recipe_tags").insert(tag_rows).execute()
    # Same "tags" shape as list_recipes and find_recipe_by_url — we already
    # know exactly which names resolved, so reporting them costs no query.
    stored["tags"] = sorted(
        ({"id": tid, "name": name} for name, tid in found.items()),
        key=lambda t: t["name"],
    )
    return stored


@_synchronized
def get_recipe(recipe_id: int, *, owner: str) -> dict:
    """One of OWNER's recipes, without its tags.

    Someone else's recipe raises the same LookupError as one that does not
    exist (-> 404 upstream), so the answer never hints that it is there.
    """
    found = (
        _client().table("recipes")
        .select("*")
        .eq("id", recipe_id)
        .eq("owner", owner)
        .limit(1)
        .execute()
    )
    if not found.data:
        raise LookupError(f"recipe {recipe_id} not found")
    return found.data[0]


@_synchronized
def save_nutrition(recipe_id: int, nutrition: dict, *, owner: str) -> None:
    """Keep an estimate with its recipe, so the AI is asked only once.

    update_recipe throws it away when the recipe it was made from changes.
    """
    (_client().table("recipes")
     .update({"nutrition": nutrition})
     .eq("id", recipe_id)
     .eq("owner", owner)
     .execute())


@_synchronized
def update_recipe(
    recipe_id: int,
    *,
    owner: str,
    is_favorite: bool | None = None,
    is_up_next: bool | None = None,
    tags: list[str] | None = None,
    title: str | None = None,
    ingredients: list | None = None,
    steps: list | None = None,
) -> dict:
    """Partial-update a recipe and return the updated row (with its tags).

    Only the fields passed (non-None) are written, so a caller can toggle a
    collection flag OR re-tag independently. `tags` is a full REPLACEMENT
    list of tag names — [] clears them all; unrecognized names are skipped.
    Keyword-only args prevent positional mix-ups.
    """
    client = _client()
    updates: dict = {}
    if is_favorite is not None:
        updates["is_favorite"] = is_favorite
    if is_up_next is not None:
        updates["is_up_next"] = is_up_next
    if title is not None:
        updates["title"] = title
    if ingredients is not None:
        updates["ingredients"] = ingredients   # list -> stored as jsonb
    if steps is not None:
        updates["steps"] = steps               # list -> stored as jsonb
    if ingredients is not None or steps is not None:
        updates["nutrition"] = None            # estimated from the old text
    if not updates and tags is None:
        raise ValueError("no fields to update")

    if updates:
        result = (
            client.table("recipes")
            .update(updates)
            .eq("id", recipe_id)
            .eq("owner", owner)
            .execute()
        )
        if not result.data:
            # LookupError (not HTTPException): storage stays HTTP-agnostic;
            # the endpoint layer translates this into a 404. Someone else's
            # recipe id takes this same path — a 404, not a hint it exists.
            raise LookupError(f"recipe {recipe_id} not found")
        row = result.data[0]
    else:
        # Tags-only PATCH: no row update to prove ownership, so check it
        # explicitly before touching the join table.
        row = get_recipe(recipe_id, owner=owner)

    if tags is not None:
        # Full replacement: swap ALL of this recipe's join rows for the new
        # set. Names are resolved per owner; unknowns and repeats drop out.
        client.table("recipe_tags").delete().eq("recipe_id", recipe_id).execute()
        found = _tag_ids(client, tags, owner)
        tag_rows = [{"recipe_id": recipe_id, "tag_id": tid}
                    for tid in dict.fromkeys(found.values())]
        if tag_rows:
            client.table("recipe_tags").insert(tag_rows).execute()

    # Return a fresh tags list (same shape as list_recipes) so callers can
    # trust the response instead of guessing what the replacement produced.
    joined = (
        client.table("recipe_tags")
        .select("tags(id, name)")
        .eq("recipe_id", recipe_id)
        .execute()
    )
    row["tags"] = sorted(
        (j["tags"] for j in joined.data if j.get("tags")),
        key=lambda t: t["name"],
    )
    return row


@_synchronized
def delete_user(owner: str) -> dict:
    """Erase every row belonging to OWNER; returns counts per table.

    Recipes go first — they reference tags via the FK, so deleting
    tags first would be blocked. Thumbnails in Storage are left behind
    as harmless orphans (stable names, overwritten on any re-import).

    shared_recipes needs explicit cleanup: only its recipe_id column has a
    cascading FK, so deleting the user's recipes clears the offers they SENT
    but leaves the offers they RECEIVED pointing at an account that no longer
    exists — rows nothing would ever delete again.
    """
    client = _client()
    inbox = (client.table("shared_recipes").delete()
             .eq("to_owner", owner).execute())
    # Meals carry an owner but no FK to anything that is deleted here, so
    # nothing would cascade them away; their meal_recipes rows do cascade.
    client.table("meals").delete().eq("owner", owner).execute()
    recipes = client.table("recipes").delete().eq("owner", owner).execute()
    tags = client.table("tags").delete().eq("owner", owner).execute()
    # Registry row last: its FK cascades erase the user from every friends
    # list (theirs and other people's).
    users = client.table("users").delete().eq("email", owner).execute()
    return {"recipes": len(recipes.data), "tags": len(tags.data),
            "users": len(users.data), "shares": len(inbox.data)}


@_synchronized
def delete_recipe(recipe_id: int, *, owner: str) -> bool:
    """Delete one of OWNER's recipes by id; True if a row actually went.

    Recipes are leaf rows (nothing references them), so this is a straight
    DELETE — simpler than delete_tag, which first detaches its recipes.
    Returning the outcome lets the endpoint answer 404 instead of reporting
    success for an id that never existed (or belongs to someone else).
    """
    client = _client()
    result = (client.table("recipes").delete()
              .eq("id", recipe_id).eq("owner", owner).execute())
    return bool(result.data)


@_synchronized
def register_user(email: str) -> dict:
    """Upsert EMAIL into the users registry (idempotent — login calls this)."""
    result = _client().table("users").upsert(
        {"email": email}, on_conflict="email"
    ).execute()
    return result.data[0]


@_synchronized
def user_exists(email: str) -> bool:
    """Is EMAIL in the users registry? (friend/recipient validation)."""
    rows = _client().table("users").select("email").eq("email", email).execute()
    return bool(rows.data)


@_synchronized
def list_friends(*, owner: str) -> list[dict]:
    """OWNER's friends (their personal share address book)."""
    result = (_client().table("friends").select("friend_email, created_at")
              .eq("owner", owner).order("friend_email").execute())
    return result.data


@_synchronized
def add_friend(friend_email: str, *, owner: str) -> dict:
    """Add FRIEND_EMAIL to OWNER's list. Must be a registered user.

    Upsert: adding an existing friend is a harmless no-op, not an error.
    """
    if not user_exists(friend_email):
        raise LookupError(f"{friend_email} is not a registered user")
    result = _client().table("friends").upsert(
        {"owner": owner, "friend_email": friend_email},
        on_conflict="owner,friend_email",
    ).execute()
    return result.data[0]


@_synchronized
def remove_friend(friend_email: str, *, owner: str) -> None:
    """Drop FRIEND_EMAIL from OWNER's list (unknown email is a no-op)."""
    (_client().table("friends").delete()
     .eq("owner", owner).eq("friend_email", friend_email).execute())


@_synchronized
def share_recipe(recipe_id: int, *, from_owner: str, to_owner: str) -> dict:
    """Offer one of FROM_OWNER's recipes to TO_OWNER (status: pending).

    Upsert on (recipe_id, to_owner): re-sharing revives a dismissed offer
    instead of stacking duplicate rows.
    """
    client = _client()
    found = (client.table("recipes").select("id")
             .eq("id", recipe_id).eq("owner", from_owner).execute())
    if not found.data:
        raise LookupError(f"Recipe {recipe_id} not found")
    result = client.table("shared_recipes").upsert(
        {"recipe_id": recipe_id, "from_owner": from_owner,
         "to_owner": to_owner, "status": "pending"},
        on_conflict="recipe_id,to_owner",
    ).execute()
    return result.data[0]


@_synchronized
def list_shares(*, owner: str) -> list[dict]:
    """Pending share offers for OWNER, each with a preview of the recipe."""
    result = (
        _client().table("shared_recipes")
        .select("id, from_owner, created_at,"
                " recipes(title, thumbnail, ingredients, steps)")
        .eq("to_owner", owner)
        .eq("status", "pending")
        .order("created_at", desc=True)
        .execute()
    )
    return result.data


@_synchronized
def resolve_share(share_id: int, *, owner: str, accept: bool) -> dict:
    """Accept (copy the recipe into OWNER's cookbook) or dismiss an offer.

    The copy goes through save_recipe, so URL-dedupe applies and tags map
    by name (names the recipient doesn't own are skipped).
    """
    client = _client()
    found = (client.table("shared_recipes").select("*")
             .eq("id", share_id).eq("to_owner", owner)
             .eq("status", "pending").execute())
    if not found.data:
        raise LookupError(f"Share {share_id} not found")
    share = found.data[0]
    copied = None
    if accept:
        src = (client.table("recipes").select("*, recipe_tags(tags(name))")
               .eq("id", share["recipe_id"]).execute()).data[0]
        copied = save_recipe(
            {
                "title": src["title"],
                "source_url": src["source_url"],
                "thumbnail": src["thumbnail"],
                "ingredients": src["ingredients"],
                "steps": src["steps"],
                "tags": [rt["tags"]["name"] for rt in src["recipe_tags"]
                         if rt.get("tags")],
            },
            owner=owner,
        )
    client.table("shared_recipes").update(
        {"status": "accepted" if accept else "dismissed"}
    ).eq("id", share_id).execute()
    return copied or {"status": "dismissed", "id": share_id}


# ---- Meals: named groups of recipes ("Friday dinner") ----------------------
# Two tables: meals (id, owner, name) and the join table meal_recipes
# (meal_id, recipe_id, added_at). A join table is how a database stores a
# many-to-many link — one meal holds many recipes AND one recipe can sit in
# many meals — exactly like recipe_tags does for tags.

def _flatten_meal(row: dict) -> dict:
    """Turn PostgREST's nested embed into the shape the frontend reads.

    In:  {..., "meal_recipes": [{"added_at": ..., "recipes": {...}}, ...]}
    Out: {..., "recipes": [{...}, ...]}  — in the order they were added.

    Pure (no database), so it is unit-testable on its own. A join row whose
    recipe is missing is skipped rather than surfacing a null to the UI.
    """
    links = sorted(row.pop("meal_recipes", None) or [],
                   key=lambda link: link.get("added_at") or "")
    row["recipes"] = [link["recipes"] for link in links if link.get("recipes")]
    return row


def _owned_meal(client: Client, meal_id: int, owner: str) -> None:
    """Raise LookupError unless MEAL_ID belongs to OWNER (-> 404 upstream)."""
    found = (client.table("meals").select("id")
             .eq("id", meal_id).eq("owner", owner).limit(1).execute())
    if not found.data:
        raise LookupError(f"meal {meal_id} not found")


@_synchronized
def list_meals(*, owner: str) -> list[dict]:
    """OWNER's meals, newest first, each carrying its full recipe rows.

    Full rows (ingredients + steps included) so the Meals screen can open a
    recipe, start cooking mode and build a shopping list without asking the
    server again. One query: the recipes come along as an embed.
    """
    rows = (
        _client().table("meals")
        .select("id, name, created_at, meal_recipes(added_at, recipes(*))")
        .eq("owner", owner)
        .order("created_at", desc=True)
        .execute()
    ).data
    return [_flatten_meal(r) for r in rows]


@_synchronized
def create_meal(name: str, *, owner: str) -> dict:
    """Insert an empty meal for OWNER and return it (with "recipes": []).

    Duplicate names are allowed on purpose: "Friday dinner" happens every week.
    """
    row = (_client().table("meals")
           .insert({"name": name, "owner": owner}).execute()).data[0]
    return {"id": row["id"], "name": row["name"],
            "created_at": row["created_at"], "recipes": []}


@_synchronized
def rename_meal(meal_id: int, name: str, *, owner: str) -> dict:
    """Rename one of OWNER's meals; LookupError if it isn't theirs."""
    result = (_client().table("meals").update({"name": name})
              .eq("id", meal_id).eq("owner", owner).execute())
    if not result.data:
        raise LookupError(f"meal {meal_id} not found")
    row = result.data[0]
    return {"id": row["id"], "name": row["name"]}


@_synchronized
def delete_meal(meal_id: int, *, owner: str) -> bool:
    """Delete one of OWNER's meals; True if a row actually went.

    Only the grouping is deleted: meal_recipes rows cascade away with the
    meal, the recipes themselves are untouched.
    """
    result = (_client().table("meals").delete()
              .eq("id", meal_id).eq("owner", owner).execute())
    return bool(result.data)


@_synchronized
def add_meal_recipe(meal_id: int, recipe_id: int, *, owner: str) -> None:
    """Put one of OWNER's recipes into one of OWNER's meals.

    BOTH sides are ownership-checked: the join row itself has no owner
    column, so without these checks a guessed id could attach someone else's
    recipe (and list_meals would then hand its contents over). Upsert makes a
    repeat add a harmless no-op.
    """
    client = _client()
    _owned_meal(client, meal_id, owner)
    recipe = (client.table("recipes").select("id")
              .eq("id", recipe_id).eq("owner", owner).limit(1).execute())
    if not recipe.data:
        raise LookupError(f"recipe {recipe_id} not found")
    client.table("meal_recipes").upsert(
        {"meal_id": meal_id, "recipe_id": recipe_id},
        on_conflict="meal_id,recipe_id",
        ignore_duplicates=True,      # keep the original added_at (the ordering)
    ).execute()


@_synchronized
def remove_meal_recipe(meal_id: int, recipe_id: int, *, owner: str) -> None:
    """Take a recipe out of one of OWNER's meals (not-in-it is a no-op)."""
    client = _client()
    _owned_meal(client, meal_id, owner)
    (client.table("meal_recipes").delete()
     .eq("meal_id", meal_id).eq("recipe_id", recipe_id).execute())


# Direct test:  py app/storage.py  — inserts one sample recipe.
if __name__ == "__main__":
    import json
    import sys

    sys.stdout.reconfigure(encoding="utf-8")

    sample = {
        "title": "Test — Spaghetti alla Nerano",
        "tags": ["Pasta"],
        "ingredients": [{"name": "Spaghetti", "quantity": 320, "unit": "g"}],
        "steps": ["Fry zucchini.", "Cook pasta.", "Toss with provolone."],
        "source_url": "https://www.instagram.com/reel/DZ1ydoFKh1p/",
        "thumbnail": None,
    }
    stored = save_recipe(sample, owner="omergrinwald14@gmail.com")
    print("Saved row:")
    print(json.dumps(stored, indent=2, ensure_ascii=False))
