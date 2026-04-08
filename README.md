# Personal CRM

Lightweight pipeline that turns calendar exports, messaging signals, and LinkedIn data into a deduplicated contact list and syncs it to **Notion**—so you never drop the ball on follow-ups.

![Demo](./docs/demo.png)

## Why I built this

I was juggling intros from events, DMs, and coffee chats across calendar, WhatsApp, iMessage, and LinkedIn, and spreadsheets were not cutting it. This tool ingests those sources with explicit cutoffs and exclusion rules, then writes a single source of truth I can actually maintain.

## Tech stack

- **Python 3** — ingestion, deduplication, enrichment
- **SQLite** (macOS WhatsApp + Messages + Contacts paths) — read-only access to local databases where permitted
- **Notion API** — database sync for the living CRM
- **JSON / CSV** — calendar and LinkedIn exports as inputs

## Key features

- Merges **calendar attendees** and **event titles** (e.g. “coffee with …”) into structured contacts
- Pulls **new WhatsApp / iMessage** threads after a configurable cutoff date
- Parses **LinkedIn export** `messages.csv` / `Connections.csv` for DMs and enrichment
- **Deduplication** and name normalization with family / professional / pre-existing filters
- **Configurable rules** via `crm_private.json` (gitignored) so nothing sensitive ships to GitHub
- Optional **Notion** property updates and page creation for new contacts

## How to run locally

1. **Clone** the repo and `cd` into it.

2. **Python environment**

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install requests
   ```

3. **Private configuration** (required for real runs)

   ```bash
   cp crm_private.example.json crm_private.json
   ```

   Edit `crm_private.json`: data directory, Notion database id, WhatsApp DB paths (macOS), owner aliases, domain exclusions, and any professional / pre-existing contact lists. See comments in the example file.

4. **Secrets**

   ```bash
   cp .env.example .env
   # set NOTION_API_KEY and optionally NOTION_DATABASE_ID
   export $(grep -v '^#' .env | xargs)
   ```

5. **Inputs** — place exports under your `data_dir` (see `crm_private.json`):

   - `cal_data_*.json` — calendar JSON exports you generate
   - `linkedin_data/messages.csv`, `Connections.csv` — LinkedIn data export
   - Other paths as expected by `build_crm_v2.py` for Gmail rescue files, etc.

6. **Run**

   ```bash
   python3 build_crm_v2.py
   ```

   Outputs such as `crm_final_v2.json` are gitignored by default.

## What I'd improve next

- Replace file-based inputs with idempotent connectors and a small **SQLite staging DB**
- Add **tests** around dedupe and title parsing with fixture JSON
- Optional **web UI** for reviewing “suggested contacts” before Notion sync
- Packaging as a **CLI** (`pipx install …`) with clearer subcommands

## Security

Never commit `crm_private.json`, `.env`, or raw export files. This repository is structured so a public clone contains **code and examples only**.
