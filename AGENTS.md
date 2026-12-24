# t6-drives

## Purpose & Boundaries
- **Purpose**: Server-rendered Flask web app for the Drive custodian (`mclbautista/t6-drives`), plus macOS USB helper scripts.
- **In scope**: UI screens, local JSON outbox retry queue (`outbox.py`), helper upload endpoint, and Mac helper (`helper/`).
- **Boundaries**: **Synthetic data only** (public repo; omit PII, secrets, `.env`, and `*.db`). Client of the t6 API (`t6.client` / `t6.verbs` via `gateway.py`): owns no database, no studio rules, and no Notion/LLM credentials. Plain HTTP office-network only; bind loopback or office IP, never `0.0.0.0`.

## Repo Map
- `app.py`, `runtime.py`, `gateway.py`, `outbox.py` — Flask app factory, container WSGI entrypoint, t6 API gateway, atomic outbox
- `today.py`, `drives.py`, `drive_page.py`, `projects.py`, `log.py` — Primary UI screens (Today, Drives, Drive, Projects, Log)
- `custody.py`, `shipments.py`, `batch.py`, `catalog.py`, `people.py`, `reload.py`, `undo.py`, `present.py`, `attention.py`, `forms.py`, `movement_photos.py`, `glossary.py` — Workflow routes, presentation helpers, and plain-word glossary
- `templates/`, `static/` — Jinja templates, CSS, self-hosted Maven Pro Bold font, and T6 marks
- `helper/` — Shell/AppleScript/launchd USB drive scanner for macOS
- `tools/`, `tests/` — Container smoke script (`tools/container_smoke.py`) and pytest/unittest/Playwright suites

## Commands
- **Single test**: `uv run --locked python -m pytest tests/test_present.py -q`
- **Full suite (non-browser)**: `uv run --locked python -m pytest -n auto --ignore=tests/test_browser.py --ignore=tests/test_keyboard_browser.py --ignore=tests/test_focus_browser.py -q`
- **Consumer contract**: `uv run --locked t6 admin consumer-check .`
- **Full lint**: `uv run --locked ruff check . && uv run --locked ruff format --check . && uv run --locked python -m mypy && uv run --locked python -m build`
- **macOS helper suite**: `uv run --locked python -m unittest tests/test_helper_macos.py -v`

## Guardrails & Gotchas
- **No Python in `helper/`**: `tests/test_helper_macos.py` fails on any mention of `python`/`python3` in `helper/`, and validates `zsh -n` + `plutil -lint`.
- **t6 imports**: App code imports only `t6.client` and `t6.verbs`. Tests reach t6 internals only through `tests/support.py`. CI runs `t6 admin consumer-check .`; its only exceptions are in `.t6-consumer-allowlist.json`.
- **Plain words required**: Use `glossary.py` terms on every visible page and pass API errors through `plain()`; keep `t6*_*` IDs out of visible text (except `/drive/<id>` collapsed Details). Add every new route to `tests/test_plain_pages.py`.
- **Clean-checkout env & browser tests**: Run via `uv run --locked` (creates/syncs `.venv` cleanly without relying on stale script shebangs; CI installs `requirements.lock` + `requirements-dev.lock` and sets `TMPDIR=/dev/shm/ci-tmp` on Linux). Browser specs (`tests/test_browser.py`, `tests/test_keyboard_browser.py`, `tests/test_focus_browser.py`) require Playwright Chromium (`playwright install --with-deps chromium`).
- **Outbox & helper limits**: Only standard forms queue in `/data/outbox.json` (scans and movement photos never queue); `POST /helper/catalog` returns `404` when `DRIVES_HELPER_TOKEN` is unset.

## Agent Skills & Deeper Docs
- `README.md` — Read for screen-to-verb mapping, plain-word rules, and `/helper/catalog` API contract.
- `docs/deployment.md` — Read before changing container runtime, `DRIVES_BIND` / `DRIVES_ALLOWED_HOST`, or outage behavior.
- `.github/workflows/ci.yml` — Read for exact CI jobs (`lint-and-type`, `unit-tests`, `browser-tests`, `container-smoke`, `macos-helper`).
