# Digital CookBook

Turn Instagram, TikTok, YouTube and Facebook cooking videos into a browsable, tagged recipe book.

See a reel you like → tap **Share** → the app fetches the caption, asks an LLM to pull
out the title, ingredients (with quantities) and steps, and saves it with a link back to
the original video. Later, open the app and browse your recipes by tag to actually cook.

- **App:** https://digital-cookbook.omergrinwald14.workers.dev
- **API:** https://digital-cookbook-api.onrender.com

Built as a learning project, in small reviewed steps.

## Features

- **Import from a link** — Instagram reels, TikTok and YouTube videos, Facebook reels; the caption is parsed into
  structured ingredients and steps. Unreadable or caption-less posts are still saved,
  just with empty fields.
- **Add your own** — type a recipe by hand and attach a photo, no video needed.
- **Tags** — create your own tag list; the LLM picks from it and can't invent new ones.
  Filter the recipe list by tag, search by title, ingredient or tag name.
- **Favorites and "Up next"** — flags for the recipes you cook often or plan to cook.
- **Cook with what you have** — type what is at home, what you feel like making, or both; your
  own recipes that need the least shopping come first, then a few new AI ideas.
- **Shopping cart** — collect the missing ingredients of any recipes in one list, then tick
  them off in the shop, send them to WhatsApp or copy them.
- **Nutrition estimate** — calories, protein, carbs and fat per serving, worked out by AI
  the first time you ask and then saved with the recipe.
- **Edit anything** — title, ingredients, steps and tags are all editable after import.
- **Share with family** — send a recipe to another user by email; they get it in a
  "Shared with me" inbox and can accept it into their own book or dismiss it.
- **Installable PWA** — on Android it registers as a share target, so the phone's native
  Share sheet lists CookBook alongside WhatsApp. Shares made offline are queued and sent
  when the connection returns.

## Stack

| Layer | Tech | Why |
|---|---|---|
| Backend API | Python 3, FastAPI, uvicorn | the import pipeline + REST endpoints |
| Video metadata | [Apify](https://apify.com) Instagram / TikTok / Facebook scrapers; YouTube Data API v3 | Apify handles logins and cookies; YouTube's official API is free |
| Parsing | Google Gemini (`gemini-2.5-flash`) | caption + tag list → structured recipe JSON |
| Database + storage | Supabase (Postgres + object storage) | recipes, tags, users, thumbnails |
| Frontend | Vanilla HTML/CSS/JS, PWA + service worker | no build step, installable on phones |
| Hosting | Render (API) + Cloudflare Workers (static frontend) | free tiers, auto-deploy on push to `main` |

## How it works

```
Instagram / TikTok / YouTube / Facebook URL  (Share sheet, or pasted into the app)
        │
        ▼
  FastAPI backend
   1. Apify / YouTube API → caption + thumbnail + video link
   2. Gemini  → caption + your tag list → { title, ingredients[], steps[], tags[] }
   3. Supabase→ save the recipe (duplicate source URLs are de-duplicated)
        │
        ▼
  PWA frontend → browse / filter / edit / share
```

## Project structure

```
backend/
  app/
    main.py       FastAPI app — all HTTP endpoints, request/response models
    instagram.py  Instagram URL → caption + thumbnail (Apify)
    tiktok.py     same, for TikTok
    youtube.py    same, for YouTube (official Data API, not Apify)
    facebook.py   same, for Facebook reels (Apify)
    gemini.py     the one place that talks to Gemini (key, client, backup model, retry)
    parser.py     Gemini prompt + JSON parsing into a recipe
    recommender.py  what to cook with what is at home: Gemini prompt + ranking rules
    nutrition.py  calories and nutrition of a dish: Gemini prompt + the arithmetic
    storage.py    every Supabase read/write lives here
  requirements.txt
frontend/
  index.html      the whole UI (single page)
  app.js          rendering, filtering, all API calls
  styles.css
  share.html      landing page for Android's share target
  share-queue.js  offline queue for shares
  sw.js           service worker (installability + offline queue)
  manifest.json   PWA manifest, incl. share_target
render.yaml       Render blueprint for the backend
wrangler.jsonc    Cloudflare config for the static frontend
```

## API

All endpoints take an `X-User` header with the caller's email — a deliberately light
identity model (see below).

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/` | health check |
| `POST` | `/import` | `{ "url": ... }` → fetch, parse and save a recipe |
| `POST` | `/recommend` | `{ "have": ..., "wish": ... }` → what to cook with what is at home |
| `POST` | `/recipes/{id}/nutrition` | estimated nutrition of a recipe (worked out once, then saved) |
| `GET` | `/recipes` | list recipes (optionally filtered) |
| `POST` | `/recipes` | create a recipe manually |
| `PATCH` | `/recipes/{id}` | edit title, ingredients, steps, tags, favorite, up-next |
| `DELETE` | `/recipes/{id}` | delete a recipe |
| `POST` | `/recipes/{id}/photo` | upload a photo for a manual recipe |
| `GET` `POST` `DELETE` | `/tags` | manage the tag list |
| `POST` | `/recipes/{id}/share` | share a recipe with another user |
| `GET` | `/shared` | pending recipes shared with me |
| `POST` | `/shared/{id}/accept` \| `/dismiss` | resolve a shared recipe |
| `GET` `POST` `DELETE` | `/friends` | manage the people you share with |
| `POST` `DELETE` | `/users` | register / remove a user |

Interactive docs are generated by FastAPI at `/docs`.

## Running locally (Windows)

Prerequisites: Python 3.11+, and API keys for Apify, Gemini and Supabase.

```powershell
# 1. Backend dependencies
cd backend
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Create `backend/.env`:

```
APIFY_TOKEN=...
GEMINI_API_KEY=...
SUPABASE_URL=https://xxxx.supabase.co
SUPABASE_KEY=...
```

```powershell
# 2. Run the API (from backend/)
uvicorn app.main:app --reload
```

```powershell
# 3. Run the frontend in another terminal (from the repo root)
py -m http.server 5500 -d frontend
```

Then open http://localhost:5500. Point the frontend at your local API by editing the
`API_BASE` constant at the top of [frontend/app.js](frontend/app.js).

The database schema is managed by hand in the Supabase SQL editor: tables `recipes`,
`tags`, `recipe_tags`, `users`, `friends` and `shared_recipes`, plus a public
`thumbnails` storage bucket. Every query against them lives in `backend/app/storage.py`,
which is the quickest way to read the exact columns.

## Deployment

Push to `main` and both halves redeploy automatically: Render builds the backend from
`render.yaml` (~2–4 min), Cloudflare publishes `frontend/` from `wrangler.jsonc` (~1 min).
Secrets are set by hand in the Render dashboard, never committed.

## A note on auth

This is a family app, not a public product. "Login" is just an email stored in the
browser and sent as an `X-User` header — the threat model is *typos*, not attackers.
Everything is scoped per user by that email, so swapping in real authentication later
means changing one function (`current_user` in `backend/app/main.py`) and nothing else.
