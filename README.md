# ORBIT — Orchestrated Refinery, Batch Ingestion & Trends

ORBIT (**O**rchestrated **R**efinery, **B**atch **I**ngestion & **T**rends) is a local-first Lakehouse, ETL, Data Profiling, Tabular Transformation, and AI Analytics Desktop Studio built with **PySide6**, **Polars**, and optional **Apache Airflow**.

## Quick Start

Requires **Python 3.11+**.

```bash
git clone https://github.com/Pranita1810/EDETH.git
cd EDETH
python start_edeth.py
```

`start_edeth.py` creates `.venv` (if missing), installs `requirements.txt` inside `.venv`, and launches the **ORBIT Desktop Studio** window.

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

---

## Running Tests

```bash
pytest -q
```

---

## License

This project is licensed under the [MIT License](LICENSE) — Copyright (c) 2026 Pranit Ugale.
