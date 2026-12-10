# ORBIT — Orchestrated Refinery, Batch Ingestion & Trends

ORBIT (**O**rchestrated **R**efinery, **B**atch **I**ngestion & **T**rends) is a local-first Lakehouse, ETL, Data Profiling, Tabular Transformation, and AI Analytics Desktop Studio built with **PySide6**, **Polars**, and optional **Apache Airflow**.

## Quick Start

Requires **Python 3.11+**.

```bash
git clone https://github.com/Pranita1810/EDETH.git
cd EDETH
python start_edeth.py
```

`start_edeth.py` copies `.env.example` / `core/.env.example` if missing, creates `.venv`, installs `requirements.txt` inside `.venv`, and launches the **ORBIT Desktop Studio** window.

> **Desktop App Login:** Configured via `ORBIT_USERNAME` and `ORBIT_PASSWORD` in root `.env` (copy from `.env.example` if setting up manually; `start_edeth.py` creates `.env` automatically on first run).

---

## Initial Setup & Setting Passwords (`.env`)

### 0. ORBIT Desktop Login (`.env`)
Copy `.env.example` to `.env` in the repository root and set your login credentials:

```env
ORBIT_USERNAME=pranit
ORBIT_PASSWORD=your_new_app_password
```

### 1. Core App & AI Config (`core/.env`)
Copy `core/.env.example` to `core/.env` (if missing) and configure your AI key and Airflow credentials:

```env
LLM_API_KEY=your_openai_or_compatible_key
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-4o-mini

AIRFLOW_BASE_URL=http://localhost:8080
AIRFLOW_USERNAME=airflow
AIRFLOW_PASSWORD=your_new_password
```

AI Analytics still works offline out of the box using deterministic templates if `LLM_API_KEY` is left empty (you can also enter an API key directly in the **AI Analytics** page).

### 2. Apache Airflow & Postgres Docker Passwords (`engines/pipeline/ariflow_services/.env`)
Edit `engines/pipeline/ariflow_services/.env` (auto-created on first Airflow start if missing):

```env
POSTGRES_USER=airflow
POSTGRES_PASSWORD=your_new_postgres_password
POSTGRES_DB=airflow

AIRFLOW_ADMIN_USERNAME=airflow
AIRFLOW_ADMIN_PASSWORD=your_new_password
AIRFLOW_ADMIN_EMAIL=admin@example.com

AIRFLOW__CORE__FERNET_KEY=cDie1VV7scaWGP1va4UTAwIUeDK8ycOiDhdPYs86VUE=
AIRFLOW__WEBSERVER__SECRET_KEY=edeth-airflow-webserver-secret-key-2026
```

- Keep `AIRFLOW_USERNAME` / `AIRFLOW_PASSWORD` in `core/.env` matching `AIRFLOW_ADMIN_USERNAME` / `AIRFLOW_ADMIN_PASSWORD` in `engines/pipeline/ariflow_services/.env` so the **ETL** tab can connect.
- If you change these Docker passwords after Airflow has already been initialized once, reset and restart the containers so the new passwords take effect:

```bash
docker compose -f engines/pipeline/ariflow_services/docker-compose.yaml down -v
docker compose -f engines/pipeline/ariflow_services/docker-compose.yaml up -d
```

### 3. Database Source Credentials (`user/inputs/metadata/.env_user_creds`)
Connection settings (`VAR_POSTGRES_USERNAME`, `VAR_POSTGRES_PASSWORD`, `VAR_MSSQL_USERNAME`, `VAR_MSSQL_PASSWORD`, etc.) are automatically saved when you test or ingest in the **Data Ingestion** tab, or can be edited directly in `user/inputs/metadata/.env_user_creds`.

### 4. Starting Apache Airflow from ORBIT (Optional)
Open the **ETL** tab in ORBIT and click **ACTIVATE DOCKER** (if Airflow is offline), or run manually with Docker:

```bash
docker compose -f engines/pipeline/ariflow_services/docker-compose.yaml up -d
```

- **Apache Airflow UI:** http://localhost:8080 (default `airflow` / `temp123`, or the credentials set in `.env`)

---

## Running Tests

```bash
pytest -q
```

---

## License

This project is licensed under the [MIT License](LICENSE) — Copyright (c) 2026 Pranit Ugale.
