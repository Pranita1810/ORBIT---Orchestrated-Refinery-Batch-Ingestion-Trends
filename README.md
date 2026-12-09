# EDETH — Autonomous Lakehouse & Analytics Platform

## Run Everything with Docker Compose

Clone the repository and start the entire stack (PostgreSQL, Apache Airflow ETL, FastAPI backend, and EDETH Desktop Studio via browser noVNC):

```bash
docker compose up --build
```

Once healthy, open:
- **EDETH Studio UI (noVNC browser desktop):** http://localhost:6080/vnc.html?autoconnect=true&resize=scale
- **EDETH FastAPI Docs:** http://localhost:8000/docs
- **Apache Airflow UI:** http://localhost:8080 (`airflow` / `temp123`)

### Optional AI Configuration
Pass an OpenAI-compatible API key via environment variable or `core/.env` (see `core/.env.example`) to enable AI Summary & AI HTML report synthesis:

```bash
LLM_API_KEY=your-key docker compose up
```

## Run Locally (Python 3.12+)

```bash
pip install -r requirements.txt
python frontend/main.py
```
