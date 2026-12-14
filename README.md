# InsightPilot

InsightPilot is a local AI workbench for one person, with two features:

1. **Knowledge assistant (Ask).** You ask questions about a set of 60 documents (PDF, Markdown, HTML, TXT). It answers
   only from passages it finds in those documents and cites the exact quote it used. If the documents don't contain the
   answer, it replies "I don't have that in the knowledge base." instead of guessing.
2. **Analysis agent (New analysis).** You describe an analysis goal in plain language. An agent plans the work, runs
   read-only SQL and pandas calculations over a sales database, retries queries that fail, and checks every number it
   reports. It then drafts a Markdown report. The report is saved only after you approve it.

The backend and UI run locally on `127.0.0.1`. In live mode, Gemini receives prompts, indexed document
text for embedding, retrieved passages, dataset schemas and selected tool results. An upload alone
creates a local snapshot and schema summary. Start a live analysis only with data you can send to Gemini.

| Part | Technology | Address |
|---|---|---|
| Backend (API, agent, retrieval) | Python 3.11, FastAPI, LangGraph, ChromaDB, SQLGlot, Google Gemini | http://127.0.0.1:8000 (docs at `/api/docs`) |
| Frontend (web UI) | Streamlit | http://127.0.0.1:8501 |

The frontend talks to the backend only over HTTP, so each one has its own folder and its own dependencies.

---

## Folder layout

```
InsightPilot-clean/
├── backend/
│   ├── insightpilot/        Python package: the API and all backend logic
│   │   ├── api/             FastAPI app (main.py) and routes: knowledge, analysis, ops
│   │   ├── agent/           LangGraph agent: plan/act/verify nodes, token budget, approvals, report rendering
│   │   ├── tools/           Agent tools: SQL guard, pandas ops, exact decimal calculations, document search, report writer
│   │   ├── ingestion/       Document loaders, text splitter, document registry, indexer
│   │   ├── retrieval/       Embeddings, vector search, citations, Ask answer service
│   │   ├── llm/             Gemini client, model adapter (retries, budget), offline fake model
│   │   ├── evaluation/      Golden-set evaluation, independent oracle, threshold calibration
│   │   ├── fixtures/        Generators for the sample documents and sales data
│   │   ├── observability/   Event traces, secret redaction, optional LangSmith
│   │   ├── persistence/     SQLite helpers, safe path handling
│   │   └── config.py, services.py, seed.py, datasets.py, cache.py
│   ├── corpus/              The 60 sample documents + manifest.json
│   ├── data/                sales.db (SQLite) and the same data as CSV files
│   ├── eval/                Golden question sets used by evaluation and calibration
│   ├── requirements.txt
│   ├── .env.example         Settings template for live mode (Gemini)
│   └── .env.offline.example Settings template for offline demo mode
├── frontend/
│   ├── app.py               Streamlit entry point
│   ├── ui/                  pages/, components/, theme/, client.py (HTTP client for the backend)
│   ├── static/fonts/        IBM Plex fonts (served by Streamlit)
│   ├── .streamlit/config.toml  Streamlit settings (port, theme, security)
│   └── requirements.txt
└── README.md
```

---

## Requirements

- **Python 3.11** (exactly 3.11; the backend refuses other versions).
- A **Google Gemini API key** for live mode. You can try the app without one in **offline mode** (see below).
- Optional: **Redis**, to cache embeddings and repeated answers. Without it, the app uses an in-memory cache.

---

## Setup (one time)

You can use one virtual environment for both parts. The commands below are for macOS / Linux. Windows
(PowerShell) equivalents are under each step.

### 1. Create a virtual environment and install dependencies

```bash
cd InsightPilot-clean
python3.11 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r backend/requirements.txt -r frontend/requirements.txt
```

Windows: `py -3.11 -m venv .venv`, then `.\.venv\Scripts\Activate.ps1`, then the same `pip install` line.

### 2. Configure the backend

```bash
cd backend
cp .env.example .env
python -c "import secrets; print(secrets.token_hex(32))"
```

Open `backend/.env` and set:

| Variable | What to put there |
|---|---|
| `GEMINI_API_KEY` | Your Gemini API key (used for both answers and embeddings). |
| `APPROVAL_HMAC_KEY` | The 64-character hex string printed by the command above. The backend won't start without it. It signs approved reports. |
| `GEMINI_MODEL` | Optional. Default is `gemini-3.5-flash-lite`; change it if your account uses another model. |
| `HYBRID_SEARCH` | Optional. Set `true` to combine SQLite FTS5 BM25 with vector search. Default is `false`. |
| `REDIS_URL` | Optional. Leave it empty to use the in-memory cache. |
| `LANGSMITH_TRACING`, `LANGSMITH_API_KEY` | Optional cloud tracing. Local trace files are always written. |

`.env` holds secrets. Don't commit it or share it.

### 3. Check the sample data

The sample documents and sales database are already included. To check that they are intact:

```bash
python -m insightpilot.seed --validate      # run inside backend/
```

To regenerate them from scratch (deterministic, so the output is identical), run
`python -m insightpilot.seed --seed 42`.

---

## Running the app

Use two terminals, both with the virtual environment activated.

**Terminal 1: backend**

```bash
cd InsightPilot-clean/backend
python -m uvicorn insightpilot.api.main:app --host 127.0.0.1 --port 8000
```

**Terminal 2: frontend**

```bash
cd InsightPilot-clean/frontend
python -m streamlit run app.py
```

Start Streamlit from inside `frontend/`, so it picks up `.streamlit/config.toml` and the fonts in `static/`.

Then open **http://127.0.0.1:8501** and do this the first time:

1. **System → Check connection.** Confirms the Gemini key works for answers and embeddings.
2. **Knowledge base → Re-index changes.** Embeds the 60 documents. You must do this before Ask returns answers.
3. Use **Ask** to ask questions, or **New analysis** to start an agent run.

If the backend runs on a different address, tell the frontend before starting it:

```bash
export API_BASE_URL=http://127.0.0.1:8000/api     # Windows: $env:API_BASE_URL="http://127.0.0.1:8000/api"
```

### Offline demo mode (no API key)

Offline mode replaces Gemini with a scripted fake model and simple hash-based embeddings. Use it to look around the
UI, not to judge answer quality. The UI shows an "OFFLINE / TEST" banner while it runs.

```bash
cd InsightPilot-clean/backend
cp .env.offline.example .env.offline
# put a key from `python -c "import secrets; print(secrets.token_hex(32))"` into APPROVAL_HMAC_KEY in .env.offline
set -a; . ./.env.offline; set +a
python -m uvicorn insightpilot.api.main:app --host 127.0.0.1 --port 8000
```

Start the frontend the same way as above. Offline mode writes to `state_offline/`, `reports_offline/` and
`evaluations_offline/`, separate from live data.

---

## Behaviour and recovery

- Use one API process per data directory. Analysis requests are persisted as queued runs and executed
  in submission order by one worker. You can cancel a queued run. After API restart, queued runs are
  picked up automatically and interrupted runs still require explicit resume. Evaluation remains exclusive.
- When retrying a timed-out API request, reuse its request ID with the same payload. A changed payload
  with that ID returns a conflict. The New analysis page keeps the ID across retries.
- Upload one SQLite file or up to ten CSV/XLSX files totalling 50 MB. Tabular imports use temporary
  disk space for type inference. Each sheet or CSV supports up to 500,000 data rows.
  The bundled sales recipe applies only to the bundled dataset. The offline upload demo supports
  simple row counts and unfiltered numeric aggregates on one table. Use live mode for open-ended analysis.
- Live numeric SQL and pandas findings use the selected result cell, with its metric and row identity.
  Review the query and supporting numbers before approving. A calculation can still use an incorrect
  business definition or filter.
- The first incremental re-index after this upgrade refreshes the splitter fingerprint. Subsequent
  unchanged builds reuse the active generation. Concurrent edits trigger up to two staging retries.
- Optional hybrid retrieval reranks candidates with reciprocal rank fusion. The score threshold
  still applies to cosine similarity. Test with your own questions before changing the default.

Run regression tests in `backend/` with `python -m unittest discover -s tests -v` (no API key required,
SQLite FTS5 required for the hybrid test). The full evaluation below also works with `HYBRID_SEARCH=true`.

## Screens

| Screen | What it does |
|---|---|
| Ask | Chat over the documents, with `[1]`-style citations, a sources panel, highlighted quotes and filters (type, product, version, top-k). |
| Knowledge base | Upload or remove documents, edit their metadata, re-index changes, or rebuild the whole index. |
| New analysis | Set an objective, pick a dataset (bundled `sales.db` or your own CSV/XLSX/SQLite upload, opened read-only), and set the budget and step limits. |
| Runs / Run | Watch the agent step by step, see the exact SQL it ran, and stop or resume it. |
| Approvals | Preview the exact report and what will be written, then approve and save, or reject. |
| Report | Read, copy or download an approved report. |
| Evaluation | Run the smoke or full evaluation suites and see metrics against their targets. |
| Traces | Search and download the redacted event log for each run. |
| System | Read-only view of the configuration, plus the connection check. |

The sun/moon button at the top right switches between light and dark mode.

---

## Evaluation and calibration (optional)

Run these inside `backend/`, with the backend's `.env` in place:

```bash
python -m insightpilot.evaluation.calibrate                 # after the first live re-index; prints a recommended MIN_SCORE
python -m insightpilot.evaluation.run --suite smoke --mode live
python -m insightpilot.evaluation.run --suite full  --mode live
python -m insightpilot.evaluation.run --suite smoke --mode offline   # no key needed
```

Results are written to `backend/evaluations/<id>/report.md`. Expected numbers come from an independent pandas and
exact-decimal calculator (`insightpilot/evaluation/oracle.py`), never from the model.

---

## Files created at runtime

The backend creates these folders inside `backend/` the first time it runs. You can delete them to reset the app:

`state/` (app database, vector index, checkpoints) · `reports/` (approved reports) · `traces/` (event logs) ·
`evaluations/` · `docs/data_card.md` (written by `seed`).

To reset everything: stop both processes, delete `backend/state/`, `backend/reports/` and `backend/traces/`, start
again, then re-index.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| Red "API is not reachable" banner in the UI | The backend isn't running, or `API_BASE_URL` points to the wrong address. Start the backend, then press Retry. |
| Error about `APPROVAL_HMAC_KEY` at startup | Generate a key (command in Setup step 2) and put it in `backend/.env`. |
| System shows "key missing" | Put `GEMINI_API_KEY` in `backend/.env`, restart the backend, then use System → Check connection. |
| Ask always says "I don't have that in the knowledge base." | Run Knowledge base → Re-index changes first. |
| 429 / quota errors | Wait and retry. The backend already retries temporary errors twice. |
| "embedding model changed" when re-indexing | Use Full rebuild (it asks for confirmation). |
| Fonts look wrong or settings are ignored | Start Streamlit from inside `frontend/`. |
