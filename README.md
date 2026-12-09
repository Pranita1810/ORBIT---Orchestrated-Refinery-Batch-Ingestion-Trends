# EDETH — Autonomous Lakehouse & Analytics Platform

EDETH is a local-first Lakehouse, ETL, Data Profiling, Tabular Transformation, and AI Analytics Desktop Studio built with **PySide6**, **Polars**, **FastAPI**, and optional **Apache Airflow**.

## Quick Start

1. **Create and activate a virtual environment** (Python 3.11+ recommended):

```bash
python -m venv .venv
# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# macOS / Linux:
source .venv/bin/activate
```

2. **Install dependencies:**

```bash
pip install -r requirements.txt
```

3. **Run EDETH:**

```bash
python start_edeth.py
```

`start_edeth.py` prepares the local runtime directories, seeds `core/.env` from `core/.env.example` if missing, starts the FastAPI backend (`http://localhost:8000/docs`), and opens the **EDETH Desktop Studio** window.

> **Demo Login:** `pranit` / `edeth123` (or click *Quick demo fill* on the login screen).

---

## Optional Configuration

### AI / LLM Narrative Enhancement
AI Analytics works offline out of the box using built-in deterministic templates. To enable optional OpenAI-compatible LLM narrative & dashboard planning, copy `core/.env.example` to `core/.env` and set `LLM_API_KEY` (or enter it directly in the **AI Analytics** page).

### Apache Airflow ETL Orchestration (Optional)
If you want to run scheduled Airflow DAGs from the **ETL** page, start the Airflow services (requires Docker):

```bash
docker compose -f engines/pipeline/ariflow_services/docker-compose.yaml up -d
```

- **Apache Airflow UI:** http://localhost:8080 (`airflow` / `temp123`)
- **EDETH FastAPI Docs:** http://localhost:8000/docs

---

## Running Tests

```bash
pytest -q
```
