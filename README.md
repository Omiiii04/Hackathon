# OSINT Multimodal Verification Engine

Check a text claim, article headline, or text extracted from an image against public sources and inspect the evidence behind the verdict.

## Overview

The dashboard and Chrome extension let you investigate a claim and review which sources support it, contradict it, or take no position. Developers can run the same verification pipeline through FastAPI and choose whether to wait for a report or track a background job.

| Goal | What to run |
|---|---|
| Check a claim directly | FastAPI with the model dependencies. Use the dashboard, extension, or `POST /verify`. |
| Keep report history and find related claims | Add PostgreSQL with pgvector. |
| Reuse cached results | Add Redis. |
| Queue checks and stream progress | Run FastAPI, Redis, and a Celery worker. |

For a first local run, follow [Installation](#installation), then [Start the API](#start-the-api). The built dashboard works without a separate frontend server.

## Features

- Check text, headlines, or images.
- Translate claims into English.
- Compare evidence for and against a claim.
- Split complex claims into parts.
- Find similar claims in past reports.
- Export reports as HTML, Word, or PDF.

## Architecture

The dashboard and Chrome extension call `POST /verify` for a direct response. API clients can queue a job with `POST /v1/verify` and track progress by polling or WebSocket.

```mermaid
---
config:
  themeVariables:
    fontSize: 18px
  flowchart:
    nodeSpacing: 22
    rankSpacing: 36
    padding: 10
    wrappingWidth: 268
---
flowchart TD
    accTitle: How a claim becomes a verification report
    accDescr: FastAPI prepares the claim. Direct requests and queued Celery jobs share the same evidence search, scoring rules and report format.
    input["<b>Submit a claim</b><br/>Text, article URL or image"]
    api["<b>FastAPI</b><br/>Extract text and translate<br/>when needed"]
    direct["<b>Direct</b><br/>/verify<br/>Run now"]
    queue["<b>Queued</b><br/>/v1/verify<br/>Redis → Celery"]
    search["<b>Find evidence</b><br/>Search public sources"]
    score["<b>Evaluate evidence</b><br/>MiniLM ranks results<br/>BART checks each source<br/>for support or contradiction"]
    verdict["<b>Apply verdict rules</b><br/>Weigh source reliability,<br/>agreement and dates"]
    report["<b>Return the report</b><br/>Verdict, confidence,<br/>explanation and sources"]

    input --> api
    api --> direct & queue
    direct & queue --> search
    search --> score --> verdict --> report

    classDef endpoint fill:#16365A,stroke:#16365A,color:#FFFFFF,stroke-width:2px
    classDef route fill:#E0F5EE,stroke:#14745D,color:#0C493F,stroke-width:2px
    classDef step fill:#EFF6FF,stroke:#3B6EAB,color:#132E51,stroke-width:2px
    class input,report endpoint
    class direct,queue route
    class api,search,score,verdict step
    linkStyle default stroke:#6484A3,stroke-width:3px
```

Both routes use the [same pipeline](backend/pipeline/verification.py). Redis can return a cached report before the search starts. PostgreSQL with pgvector can store reports and find related claims.

## Tech stack

| Web | API & ML | Services |
|:---:|:---:|:---:|
| <img src="https://cdn.jsdelivr.net/gh/devicons/devicon@v2.17.0/icons/react/react-original.svg" width="36" height="36" alt=""><br><sub>React</sub> | <img src="https://cdn.jsdelivr.net/gh/devicons/devicon@v2.17.0/icons/python/python-original.svg" width="36" height="36" alt=""><br><sub>Python</sub> | <img src="https://cdn.jsdelivr.net/gh/devicons/devicon@v2.17.0/icons/docker/docker-original.svg" width="36" height="36" alt=""><br><sub>Docker</sub> |
| <img src="https://cdn.jsdelivr.net/gh/devicons/devicon@v2.17.0/icons/javascript/javascript-original.svg" width="36" height="36" alt=""><br><sub>JavaScript</sub> | <img src="https://cdn.jsdelivr.net/gh/devicons/devicon@v2.17.0/icons/fastapi/fastapi-original.svg" width="36" height="36" alt=""><br><sub>FastAPI</sub> | <img src="https://cdn.simpleicons.org/celery/37814A" width="36" height="36" alt=""><br><sub>Celery</sub> |
| <img src="https://cdn.jsdelivr.net/gh/devicons/devicon@v2.17.0/icons/html5/html5-original.svg" width="36" height="36" alt=""><br><sub>HTML</sub> | <img src="https://cdn.jsdelivr.net/gh/devicons/devicon@v2.17.0/icons/pytorch/pytorch-original.svg" width="36" height="36" alt=""><br><sub>PyTorch</sub> | <img src="https://cdn.jsdelivr.net/gh/devicons/devicon@v2.17.0/icons/redis/redis-original.svg" width="36" height="36" alt=""><br><sub>Redis</sub> |
| <img src="https://cdn.jsdelivr.net/gh/devicons/devicon@v2.17.0/icons/css3/css3-original.svg" width="36" height="36" alt=""><br><sub>CSS</sub> | <img src="https://cdn.simpleicons.org/huggingface/FFD21E" width="36" height="36" alt=""><br><sub>Transformers</sub> | <img src="https://cdn.jsdelivr.net/gh/devicons/devicon@v2.17.0/icons/postgresql/postgresql-original.svg" width="36" height="36" alt=""><br><sub>PostgreSQL</sub> |

See [Python requirements](requirements.txt), the [frontend lockfile](frontend/package-lock.json), and [Docker Compose](docker-compose.yml) for dependency versions.

## Prerequisites

- Python 3.10 or later with pip and venv. For the dashboard build and browser tests, use Node.js 18 or later with npm.
- Docker Compose if you want the bundled PostgreSQL and Redis services. Chrome is needed only for the [extension](extension/GUIDE.md).
- Network access for online searches and the first download of uncached models. No training dataset or GPU is required for the default inference path.

| Model | How it runs |
|---|---|
| `all-MiniLM-L6-v2` | Encodes claims and evidence on CPU. The database stores 384-dimensional claim vectors. |
| `facebook/bart-large-mnli` | Classifies stance. The loader uses the configured local model directory when it exists and otherwise requests this model by name. CPU is the default. |
| `en_core_web_sm` | Optional spaCy model for entity extraction. The parser uses simpler keyword rules if loading fails. |
| Vision and OCR | A vision-capable LM Studio model can read an uploaded image. EasyOCR initializes on demand and uses CUDA when available. |

LM Studio and Gemini are optional for explanations. If neither produces a usable response, the engine returns a verdict-specific template.

## Installation

### 1. Clone the repository

```bash
git clone https://github.com/Omiiii04/Hackathon.git
cd Hackathon
```

### 2. Configure local services

The API has defaults for every setting. To override them, copy [.env.example](.env.example) to `.env` in the repository root and edit the copy. **Fill the blank database fields and set a matching `DATABASE_URL` before using the copied file.** Set `WIKIPEDIA_EMAIL` to your own contact address for online searches. See [Configuration](#configuration).

For history, caching, or background jobs, run these commands from the repository root. Wait for `osint_postgres` and `osint_redis` to become healthy.

```bash
docker compose up -d
docker compose ps
```

### 3. Install the backend

From the repository root, create the virtual environment inside `backend/`.

```bash
cd backend
python -m venv venv
```

Activate it in PowerShell.

```powershell
.\venv\Scripts\Activate
```

For a Bash shell, use the following activation command instead.

```bash
source venv/bin/activate
```

Install the Python dependencies while still in `backend/`. The ML and vision packages can require substantial downloads.

```bash
pip install -r ../requirements.txt
```

### 4. Build the dashboard

In a separate terminal at the repository root, install the locked dependencies and build the dashboard before starting FastAPI.

```bash
npm ci --prefix frontend
npm run build --prefix frontend
```

For frontend development, you can also run `npm start` from `frontend/` and open [localhost:3000](http://localhost:3000).

### 5. Load the optional extension

Follow the [Chrome extension setup](extension/GUIDE.md#setup). The manifest loads the service worker, content script, and popup from their respective subdirectories.

## Configuration

[Backend settings](backend/config.py) read the root `.env` case-insensitively. Unknown fields are ignored. Restart the API and any workers after editing the settings.

**Required** indicates whether you must supply a value yourself. Defaults below apply when a variable is absent. An empty value in the example file can override a default. Credential values and the bundled contact address are omitted.

### Database, queue and cache

[Compose](docker-compose.yml) reads the database name, user, and password. The [Python connection pool](backend/db/database.py) uses `DATABASE_URL` directly. Changing individual `POSTGRES_*` fields does not rebuild that URL.

| Variable | Required | Description | Default |
|---|---|---|---|
| `POSTGRES_DB` | No | Database initialized by Compose | `osint_verify` |
| `POSTGRES_USER` | No | PostgreSQL role initialized by Compose | Local role, redacted |
| `POSTGRES_PASSWORD` | No | Password for that role | Redacted |
| `POSTGRES_HOST` | No | Declared host setting, separate from the connection URL | `localhost` |
| `POSTGRES_PORT` | No | Declared port setting, separate from the connection URL | `5432` |
| `DATABASE_URL` | No | Full PostgreSQL connection URL for asyncpg | Local `osint_verify` database on port `5432`, credentials redacted |
| `REDIS_URL` | No | Cache, Celery broker and result backend, job status and events | `redis://localhost:6379/0` |
| `CACHE_TTL_DAYS` | No | Lifetime of a cached report in days | `7` |
| `OFFLINE_MODE` | No | Skip online searches, remote inputs, translation and model warm-up | `false` |

### Models and explanation providers

| Variable | Required | Description | Default |
|---|---|---|---|
| `BART_MODEL_PATH` | No | Local stance model directory | `models/bart_mnli` under the repository root |
| `BART_DEVICE` | No | Stance inference device. Use `-1` for CPU or `0` for the first GPU. | `-1` |
| `LM_STUDIO_BASE_URL` | No | Model discovery, vision and text completions | `http://localhost:1234/v1` |
| `LM_STUDIO_MODEL` | No | Text model identifier used when discovery cannot select a loaded model | `local-model` |
| `LM_STUDIO_TIMEOUT` | No | Completion request timeout in seconds | `60` |
| `GEMINI_API_KEY` | Only for Gemini | Enable the cloud explanation fallback | Empty |
| `GEMINI_MODEL` | No | Model requested for Gemini explanations | `gemini-3-flash-preview` |

### Evidence retrieval

| Variable | Required | Description | Default |
|---|---|---|---|
| `WIKIPEDIA_EMAIL` | No | Contact sent in Wikipedia and Reddit user-agent headers | Bundled contact, omitted |
| `NEWS_API_KEY` | Only for NewsAPI | Enable NewsAPI retrieval | Empty |
| `GOOGLE_FACTCHECK_API_KEY` | Only for Google Fact Check | Enable claim review searches | Empty |
| `SERP_API_KEY` | Only for SerpApi | Enable SerpApi searches | Empty |
| `GDELT_ENABLED` | No | Search GDELT | `true` |
| `DDG_ENABLED` | No | Search DuckDuckGo | `true` |
| `REDDIT_ENABLED` | No | Search Reddit | `true` |
| `EVIDENCE_MAX_ARTICLES` | No | Per-provider result target. The main pipeline classifies up to three times this many ranked items. | `5` |
| `EVIDENCE_MAX_SENTENCES` | No | Maximum sentences retained per snippet | `5` |
| `HTTP_REQUEST_TIMEOUT_SECONDS` | No | Provider request timeout and remote input download deadline | `8` |
| `GATHER_TIMEOUT_SECONDS` | No | Total wait for parallel collectors. Completed results are retained. | `20` |

### Scoring and resilience

| Variable | Required | Description | Default |
|---|---|---|---|
| `EARLY_EXIT_TIER1_THRESHOLD` | No | Minimum agreeing tier-one domains for an early verdict, with a floor of two | `2` |
| `EARLY_EXIT_RATIO_HIGH` | No | Minimum support ratio for an early `TRUE` verdict | `0.80` |
| `EARLY_EXIT_RATIO_LOW` | No | Maximum support ratio for an early `FALSE` verdict | `0.20` |
| `MUTATION_SIMILARITY_THRESHOLD` | No | Minimum cosine similarity for linking related claims | `0.75` |
| `CONFIDENCE_SIGMOID_SCALE` | No | Scale of the confidence curve | `10.0` |
| `CIRCUIT_BREAKER_FAIL_MAX` | No | Failure limit for explanation provider circuit breakers | `3` |
| `CIRCUIT_BREAKER_RESET_SECONDS` | No | Wait before retrying an open explanation provider circuit | `60.0` |
| `ADVERSARIAL_PARAPHRASE_THRESHOLD` | No | Declared in settings but unused in the active verification path | `0.70` |
| `FREEZE_CREDIBILITY` | No | Declared in settings but unused in the active verification path | `false` |
| `SECRET_KEY` | No | Declared in settings but unused in the active verification path | Placeholder, omitted |

## Usage

### Start the API

Run this in `backend/` with its virtual environment active.

```bash
uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

Open [the verification page](http://localhost:8000/) or [the dashboard](http://localhost:8000/dashboard). When a frontend build is absent, FastAPI redirects these pages to the frontend development server. Check [service health](http://localhost:8000/health) for the database, Redis, offline mode, and stance model status.

### Verify a claim

Paste the sentence below into **Verify a Claim** and select **Verify**. An API client can send the same [example request](extension/GUIDE.md#request-formats) as JSON to `POST /verify`.

```json
{ "input_type": "text", "claim": "The city approved a rail project." }
```

Read `claim_text` first, especially after extraction. Then compare `verdict` and `explanation` with the linked `sources` and `trace`. Results depend on the evidence available at request time.

| Input | What the engine checks |
|---|---|
| Text | A claim of up to 20,000 characters. |
| Article URL | The first `h1`, then `og:title`, then `title` from up to 2 MiB of static HTML. For JavaScript-rendered pages, paste the headline directly. |
| Image | Text or a caption extracted from `image_url` or `image_base64`. The limits are 10 MiB and 25 megapixels. The verdict applies to the extracted claim. Image provenance remains unverified. |

Remote URLs must use public HTTP or HTTPS addresses on default ports. Online checks can send claim text to search and translation services. If Gemini is enabled, the explanation fallback can also send claim and evidence details to Gemini.

For a single claim, the [verdict rules](backend/pipeline/verdict.py) require evidence taking a position from at least two independent publisher domains before returning `TRUE` or `FALSE`. Closely divided evidence can yield `CONFLICTING`. Mixed evidence or a timing mismatch can yield `MISLEADING`. Insufficient evidence yields `UNVERIFIED`. Neutral-only evidence has no support bar.

### Queue a verification

Start a separate worker in `backend/` with the same environment active and Redis running. On Windows, use the solo pool.

```powershell
celery -A tasks.celery_app worker --loglevel=info --pool=solo
```

On Linux or macOS, use the worker command below.

```bash
celery -A tasks.celery_app worker --loglevel=info
```

Send the same request body to `POST /v1/verify`. The response includes `job_id`, `poll_url` and `websocket_url`. Poll the returned path every two seconds or connect to the returned WebSocket URL. The polling response includes `result` on completion and `error` on failure.

| Endpoint | Purpose |
|---|---|
| `GET /v1/status/{job_id}` | Read job status. Missing or expired jobs return HTTP 404. |
| `WS /ws/{job_id}` | Receive stages, completion or failure for one job. |
| `GET /v1/history` or `GET /history` | Read the latest 30 reports by default. The `limit` parameter accepts 1 through 100. |
| `GET /v1/mutation-chains` | Read grouped pairs of related claims and their similarity scores. |
| `GET /v1/source-credibility` | Inspect the [configured publisher scores](backend/credibility.py) and tiers. |
| `GET /v1/metrics` | Read connection status, circuit breakers, report totals and verdict counts. |

## Project structure

```text
.
├── .env.example             Configuration template
├── requirements.txt         Python dependencies
├── docker-compose.yml       Local PostgreSQL and Redis services
├── backend/                 API and verification engine
│   ├── main.py              FastAPI routes, startup and dashboard serving
│   ├── config.py            Environment settings and defaults
│   ├── media.py             Article and image input handling
│   ├── tasks.py             Celery worker entry point
│   ├── pipeline/            Verification, ranking, scoring and claim comparison
│   ├── sources/             Parallel evidence collectors
│   ├── services/            Explanation providers and circuit breakers
│   ├── cache/               Redis results, job state and events
│   ├── db/                  Connection pool and database queries
│   └── ws/                  WebSocket delivery
├── frontend/                Web application and build tooling
│   ├── package.json         npm scripts and dependency ranges
│   ├── public/index.html    Verification interface, dashboard views and exports
│   └── src/index.js         React service status panel
├── extension/               Chrome extension and installation guide
├── infra/init.sql           Initial database schema, indexes and publisher scores
└── tests/                   Python and JavaScript regression suites
```

## Testing

Run these commands at the repository root with the backend environment active and the frontend dependencies installed. Build the dashboard first to include the static asset test. The backend requirements do not include pytest.

```bash
python -m pip install pytest
npm run build --prefix frontend
python -m pytest -q
node --test tests/browser.test.cjs
```

The [integration tests](tests/test_integration.py) use local fixtures for external services and model calls. The [browser tests](tests/browser.test.cjs) use jsdom and simulated extension APIs. These tests can run without a live database, worker, or GPU.

## Deployment

[Docker Compose](docker-compose.yml) provisions two local services. Run the API and optional worker separately.

| Service | Image | Host port | Persistence |
|---|---|---|---|
| `osint_postgres` | `pgvector/pgvector:pg16` | `5432` | `pgdata`. [The initialization script](infra/init.sql) enables vector and pgcrypto and creates tables and indexes on first initialization. |
| `osint_redis` | `redis:7-alpine` | `6379` | `redisdata`. Append-only persistence with a 512 MB memory limit and all-keys LRU eviction. |

## Contributing

1. Fork the repository and create a branch for your change.
2. Add or update a regression test for changed behavior. Keep [.env.example](.env.example) synchronized with any settings changes and leave credentials out of commits.
3. Run the [testing commands](#testing) and describe the change and verification results in your pull request.

## Troubleshooting

| Symptom | What to check |
|---|---|
| Health says `ok` but history fails | Inspect `db` separately. History and mutation queries return HTTP 503 when PostgreSQL is unavailable. Check that `DATABASE_URL` matches the initialized database. |
| The first check is slow or a model is unavailable | Check the local BART directory and access to uncached model weights. The health field `models_loaded` checks the BART classifier only. |
| A queued request fails or stays queued | Check Redis and the Celery worker. Use `POST /verify` to run directly while diagnosing the queue. |
| Offline checks return `UNVERIFIED` | Offline mode uses cached reports and skips fresh searches. A cache miss yields `UNVERIFIED`. Remote URLs are disabled. Uploaded images still use the configured vision endpoint or locally installed OCR weights. |

## License

<!-- NEEDS INPUT: No license file is tracked. Confirm the license and add its terms before publishing. -->
