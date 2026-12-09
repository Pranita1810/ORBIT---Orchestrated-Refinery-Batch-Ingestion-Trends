# EDETH — Autonomous Lakehouse & Analytics Platform

## Quick Start (Native Desktop Window + Docker Backend)

1. Start the Docker backend (`PostgreSQL`, `Apache Airflow`, `FastAPI`):

```bash
docker compose up -d
```

2. Launch the native **EDETH Desktop Window**:

```bash
python frontend/main.py
```

Or run both in one command:

```bash
python start_edeth.py
```

### Linux / X11 Containerized Window (Optional)
On Linux (or Windows with an X11 server), you can also launch the desktop window inside Docker via X11 forwarding:

```bash
xhost +local:docker
docker compose --profile gui up
```

### Services
- **EDETH Desktop Studio:** Native PySide6 Window (`python frontend/main.py`)
- **EDETH FastAPI Docs:** http://localhost:8000/docs
- **Apache Airflow UI:** http://localhost:8080 (`airflow` / `temp123`)
