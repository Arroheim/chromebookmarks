# 🔖 Chrome Bookmarks Sorter

🇬🇧 English | [🇷🇺 Русский](README.ru.md)

A CLI tool that sorts years of accumulated Chrome bookmark clutter into
categories and subcategories using an LLM — local or cloud.

![Python](https://img.shields.io/badge/python-3.11+-blue.svg)

At the time of writing: 5924 bookmarks (5615 unique after deduplication) →
19 categories → 2–8 subcategories each.

## ✨ Features

- 🤖 LLM-based classification: any local OpenAI-compatible server (LM Studio,
  Ollama, llama.cpp server, vLLM…) **or** the cloud (OpenRouter)
- 🌳 Auto-generated taxonomy: categories → subcategories tailored to the
  user's actual bookmarks, not a hardcoded list
- 🔁 **Resume out of the box** — progress is written to disk after every
  batch; `run_until_done.sh` auto-restarts a step on connection drop / process
  kill
- 🧷 **Atomic state writes** — killing the process mid-write won't corrupt the
  progress file
- 🪪 **Bookmark GUIDs are preserved** — the output file won't break Chrome
  Sync by replacing every bookmark's identity with a fresh random UUID
- 💰 Token usage tracking that survives kill/resume, with a cost estimate
- 👀 `--preview` and `--stats` — quick sanity checks on a sample and plain
  stats, no LLM calls involved
- 🖥️ Preview the result in a separate Chrome profile, without touching your
  main profile
- 🧪 Test coverage for the deterministic logic (pytest)

## 🚀 Quick Start

### 1. Install

```bash
git clone <repository-url>
cd chromebookmarks
```

Dependencies are pulled automatically by `uv run` (PEP 723 inline metadata in
`sort.py`) — nothing to install by hand.

### 2. Configure (cloud provider only)

```bash
cp .env.example .env
```

```env
OPENROUTER_API_KEY=your_key_here
# LOCAL_API_URL=http://localhost:1234/v1   # optional, if your server isn't on localhost:1234
```

For the local provider (`--provider local`, the default) you don't need
`.env` at all — just have LM Studio/Ollama/llama.cpp server running on
localhost.

### 3. Run

Everything in one go, with pauses after `--taxonomy` and `--subtaxonomy` to
review the generated files by hand:

```bash
uv run sort.py --all                                                          # local
uv run sort.py --all --provider openrouter --model deepseek/deepseek-v4-pro   # cloud
```

Or step by step — same process, manual control at every stage:

```bash
uv run sort.py --taxonomy       # generate the top-level category list
uv run sort.py --subtaxonomy    # split large categories into subcategories
./run_until_done.sh --classify        # assign a category to every bookmark
./run_until_done.sh --subclassify     # assign a subcategory
uv run sort.py --build          # assemble run/Bookmarks

./preview.sh                    # open the result in a separate Chrome profile
```

Once you're happy with the result — close Chrome and:

```bash
cp run/Bookmarks "$HOME/Library/Application Support/Google/Chrome/Default/Bookmarks"
```

## 📋 Commands

| Command | What it does | LLM? |
|---|---|---|
| `--stats` | Bookmark stats (duplicates, top domains) | no |
| `--taxonomy` | Generate top-level categories → `run/taxonomy.json` | yes |
| `--subtaxonomy` | Split categories with ≥50 bookmarks into subcategories → `run/subtaxonomy.json` | yes |
| `--classify` | Assign a category to every bookmark (batches of 50) → `run/classified.json` | yes |
| `--subclassify` | Assign a subcategory to every classified bookmark | yes |
| `--build` | Assemble `run/Bookmarks` from categories/subcategories — pure folder-tree layout | **no** |
| `--preview` | Run classification on a random sample (300 bookmarks) without writing files | yes |
| `--all` | Everything in order, with pauses for manual review after `--taxonomy`/`--subtaxonomy` | yes |

Shared flags: `--provider {local,openrouter}` (default `local`),
`--model <id>` (required for `openrouter`).

## 🏗️ Pipeline

```
--taxonomy      → run/taxonomy.json       (top-level categories)
--subtaxonomy   → run/subtaxonomy.json    (subcategories for large categories)
--classify      → run/classified.json     (category per bookmark)
--subclassify   → run/classified.json     (+ subcategory)
--build         → run/Bookmarks           (final file for Chrome, no LLM)
```

Intermediate state (`run/*.json`) is gitignored — it holds personal bookmark
data. `run/Bookmarks.backup` is refreshed automatically before the
completeness check in `--build`.

## 🤖 Providers & Cost

- **`local`** (default) — any local server exposing an OpenAI-compatible
  `/v1` API: LM Studio, Ollama, llama.cpp server, vLLM. Address comes from
  `LOCAL_API_URL` in `.env` (defaults to `http://localhost:1234/v1`). Free,
  but slower and lower quality than cloud models — see the research below.
- **`openrouter`** — cloud API, requires `--model` and `OPENROUTER_API_KEY`.

**On the cost of cloud runs — lessons learned the hard way:**

1. `--preview` on a sample gives a *very* rough estimate. Our preview on 300
   bookmarks showed ~$0.006, extrapolated to the full corpus (5615) that's
   ~$0.13. The real cost of a full `--classify` + `--subclassify` on a
   reasoning model came out noticeably higher: spend per batch is uneven — a
   "thinking" model can burn several times more tokens on an ambiguous batch
   than on an easy one. **Don't treat the preview extrapolation as a cost
   ceiling.**
2. Token usage is persisted to `run/usage.json` after every single API call
   — it survives a killed/resumed background process.
   `print_usage_summary()` shows both "this run" and "accumulated across all
   runs (including interrupted ones)" for the current model.
3. Still, **the only reliable source of truth is the provider's own
   dashboard** (for OpenRouter: `openrouter.ai/settings/keys` → Usage per
   key). Console numbers are a ballpark, not accounting.
4. Use a dedicated API key for this project (not one shared across all your
   other work), so the per-key usage figure actually reflects only these
   runs.

## 🔬 Research: local model vs. cloud

The question behind all of this: how much worse is a local MoE model than a
top-tier cloud model at bookmark categorization, and is paying for the
cloud one worth it?

**Setup**: the same taxonomy/subtaxonomy (generated once, reused for both
runs — otherwise the comparison isn't valid), two classify+subclassify runs
over the same set of 5615 bookmarks:

- **qwen3.6-35B-A3B-Q4** (MoE, ~35B/A3B active, `--provider local`, LM
  Studio in our case) — free
- **deepseek/deepseek-v4-pro** (cloud, OpenRouter) — ~$1–3 for the full run

### Result

| Metric | Value |
|---|---|
| Category agreement | 80.0% (4491 of 5613 shared URLs) |
| Subcategory agreement (given matching category) | 80.3% |
| Full agreement (category + subcategory) | 64.3% |

The most notable distribution shift: deepseek dumped **120 fewer bookmarks**
into the catch-all "Разное" (Misc) category (355 → 235 out of 5615) and 67
fewer into the vague "Железо и периферия" (Hardware & Peripherals) — part of
those correctly moved to "Покупки и маркетплейсы" (Shopping & Marketplaces),
because they're marketplace links, not hardware write-ups.

Disagreements are mostly not random noise but a systematic difference in how
the two models draw boundaries between adjacent categories:

| qwen | → | deepseek | count |
|---|---|---|---|
| Programming / Languages & Frameworks | → | Development & Tools | 47 |
| Development & Tools | → | Programming / Languages & Frameworks | 39 |
| Hardware & Peripherals | → | Shopping & Marketplaces | 33 |
| Misc | → | Blogs | 29 |
| Misc | → | Programming / Languages & Frameworks | 27 |
| Misc | → | Shopping & Marketplaces | 27 |
| Linux & Terminal | → | Development & Tools | 24 |
| Misc | → | Development & Tools | 23 |
| DevOps & Infrastructure | → | System Administration & Networking | 22 |
| Modern Games | ↔ | Retro Games & Hardware | 22 / 20 (both directions) |

Concrete examples (where each model put the same bookmark):

- `AliExpress: Xiaomi 60W charger` — qwen: *Hardware & Peripherals*,
  deepseek: *Shopping & Marketplaces*. **Deepseek is more accurate** — it's a
  product listing, not a review/article.
- `JETBRA.IN hack` (JetBrains license crack), `GitHub: oscp-geopose-protocol`,
  an "Obsidian — my setup" article — qwen dumped all three into the *Misc*
  fallback, deepseek sorted them into *Development & Tools*. **Deepseek is
  more accurate** — it gives up on the catch-all less often.
- Medium blogs and personal author pages — qwen: *Misc*, deepseek: *Blogs*.
  **Deepseek is more accurate**.
- Fallout 3/New Vegas mods show up classified **both ways** (as "Retro" and
  as "Modern Games") by both models. This isn't a model error — it's the
  taxonomy itself being fuzzy: Fallout 3 (2008) isn't quite classic-retro
  (DOS/NES) but isn't a "modern" game either.
- A Homer server dashboard, a 3X-UI VPN panel, a home backup server — qwen:
  *DevOps & Infrastructure*, deepseek: *System Administration & Networking*.
  Both are reasonable — the boundary itself is fuzzy for home-server content.

**Takeaway**: 80% agreement on an identical taxonomy isn't noise — it's a
genuine difference in how the two models draw the line between adjacent
categories. Across the sampled disagreements, deepseek looks more accurate
mainly because it dumps ambiguous bookmarks into fallback categories less
often — it commits to a specific bucket more decisively. The rest of the
disagreements (retro/modern games, DevOps/sysadmin) come from fuzziness in
the taxonomy itself, not one model being "right" and the other "wrong". If
categorization quality matters, a top-tier cloud model is well worth $1–3
for 5.6k bookmarks. If it's a one-off cleanup, a local MoE gives a perfectly
usable result for free.

## 🔌 Adding a different model/provider

Every provider goes through the `openai` client
(`OpenAI(base_url=..., api_key=...)`), so any service with an OpenAI-
compatible `/chat/completions` endpoint works: Groq, Together, Fireworks,
DeepInfra, etc. Changes go in `sort.py`:

1. **Provider URL** — a constant next to the existing ones:
   ```python
   GROQ_URL = "https://api.groq.com/openai/v1"
   ```
2. **`get_client()`** — a branch mirroring `openrouter`:
   ```python
   if PROVIDER == "groq":
       api_key = os.environ.get("GROQ_API_KEY")
       if not api_key:
           raise RuntimeError("GROQ_API_KEY not found in .env or environment")
       return OpenAI(base_url=GROQ_URL, api_key=api_key)
   ```
3. **`get_model_name()`** — if the provider doesn't expose a single "current"
   model via `client.models.list()` (unlike most local servers), add a
   branch requiring `--model` explicitly, mirroring `openrouter`.
4. **`argparse`** — add the name to `choices=["local", "openrouter", ...]`.
5. **`.env.example`** — add a `GROQ_API_KEY=` line.
6. **(optional) `PRICING`** — `"provider/model-id": (input_price, output_price)`
   per 1M tokens, taken straight from the provider's pricing page — don't
   guess.

Batching, resume, `run/usage.json`, `run_until_done.sh` are already provider-
agnostic — nothing else to touch.

**Before a full run on a new paid provider** — always run `--preview` first,
and keep in mind that the preview estimate understates real cost,
especially for reasoning models (see Providers & Cost above).

## ⚠️ Known pitfalls (already fixed)

- **Reconciling against a stale snapshot.** `cmd_build` and `is_done()` in
  `run_until_done.sh` used to check completeness against `run/Bookmarks.backup`
  — a static snapshot from the very first `--taxonomy` run. Live Chrome
  bookmarks keep changing for the entire duration of the pipeline (which can
  take days) → false "not done yet" loops, or false "missing" URLs. **Fix**:
  both checks now compare against the live Chrome file directly.
- **Bookmark GUIDs were regenerated from scratch on every `--build`.** The
  output file got a fresh random UUID for every bookmark. With Chrome Sync
  enabled, this looks to Sync like deleting every old bookmark and creating
  new ones on every synced device. **Fix**: `--build` now builds a
  `url → guid` map from the live file and reuses the original GUID.
- **State writes weren't atomic.** Killing the process mid-`write_text()`
  left behind corrupted JSON — resume would crash parsing the file instead of
  continuing. **Fix**: `atomic_write()` — temp file + `os.replace()`
  everywhere progress is written.
- **The cost counter didn't survive restarts.** It only printed on a clean
  command exit — spend from killed processes never made it into the stats
  (it drifted from the real OpenRouter dashboard total by roughly 2.5x).
  **Fix**: every API call now appends straight to `run/usage.json`.
- **Fuzzy category matching was silent and arbitrary.** When a model's
  answer overlapped two categories by substring (e.g. "Games" ⊂ both "Modern
  Games" and "Retro Games & Hardware"), the pick was essentially arbitrary
  and never logged. **Fix**: auto-resolution only kicks in for a single
  candidate; otherwise it falls back explicitly with a console warning.
- **Coupling to one specific app.** The provider used to be called
  `lmstudio`, with a private IP hardcoded into the source. **Fix**:
  `--provider local` + `LOCAL_API_URL` in `.env` — works with any
  OpenAI-compatible local server.

## 🧪 Development

Pure functions with no network calls are covered by pytest:

```bash
uv run --with pytest --with openai pytest tests/ -q
```

Logic that makes real LLM calls (`cmd_classify` etc.) isn't covered — that
would need either mocking the `OpenAI` client or manual verification via
`--preview`.

## 🤝 Contributing

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/my-feature`)
3. Commit your changes
4. Push the branch
5. Open a Pull Request

## 📝 License

MIT License — see the [LICENSE](LICENSE) file for details.

## 📦 Project files

```
sort.py              — the whole pipeline (taxonomy/subtaxonomy/classify/subclassify/build/preview/stats)
run_until_done.sh     — auto-resume wrapper for --classify/--subtaxonomy/--subclassify
preview.sh            — open run/Bookmarks in an isolated Chrome profile
tests/test_sort.py    — pytest tests for the pure functions
conftest.py           — so pytest can import sort.py as a module
.env.example          — placeholders for OPENROUTER_API_KEY and LOCAL_API_URL
run/                  — working files and personal data, gitignored
  taxonomy.json         — category list
  subtaxonomy.json      — subcategories per category
  classified.json       — classification progress (resume state)
  usage.json            — accumulated token usage per model, survives kill/resume
  Bookmarks             — the final output file for Chrome
  Bookmarks.backup      — live Chrome file snapshot used for reconciliation
  snapshots/            — saved results from past runs, for model comparisons
```
