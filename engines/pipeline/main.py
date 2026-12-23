"""Simple Airflow DAG generator & deployment helper for orbit."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import time
from typing import Any

from engines.pipeline.airflow_client import AirflowClient, CONFIG_DIR, DAGS_DIR, ROOT_DIR
from engines.transformer.extractors.main import ETL_LOADED_DATABASE

STAGING_DIR = ROOT_DIR / "user" / "inputs" / "staging"


def sanitize_dag_id(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", (name or "").strip().lower()).strip("_") or "orbit_pipeline"
    return cleaned[:64] if cleaned[0].isalpha() else f"orbit_{cleaned}"[:64]


def _repo_rel(path_str: str) -> str:
    p = Path((path_str or "").strip())
    if not p.is_absolute():
        return p.as_posix()
    resolved = p.resolve()
    try:
        return resolved.relative_to(ROOT_DIR.resolve()).as_posix()
    except ValueError:
        if resolved.is_file():
            STAGING_DIR.mkdir(parents=True, exist_ok=True)
            dest = STAGING_DIR / resolved.name
            if dest.resolve() != resolved:
                shutil.copy2(resolved, dest)
            return dest.relative_to(ROOT_DIR.resolve()).as_posix()
        return resolved.as_posix()


@dataclass
class PipelineSpec:
    name: str
    source_type: str = "parquet"   # parquet | csv | postgres | mssql
    source_path: str = ""
    sql_query: str = ""
    target_db: str = ETL_LOADED_DATABASE
    schedule: str | None = None
    run_clean: bool = True
    run_profile: bool = True
    trigger_now: bool = True

    @property
    def dag_id(self) -> str:
        return sanitize_dag_id(self.name)


def generate_dag(spec: PipelineSpec) -> Path:
    """Save pipeline JSON config and write a TaskFlow Airflow DAG into `dags/`."""
    dag_id = spec.dag_id
    src_path = _repo_rel(spec.source_path) if spec.source_type in ("parquet", "csv") else ""
    sched = (spec.schedule or "").strip() or None

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    cfg = asdict(spec)
    cfg.update({"dag_id": dag_id, "source_path": src_path, "schedule": sched})
    (CONFIG_DIR / f"{dag_id}.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")

    now = datetime.now(timezone.utc)
    start_expr = f"datetime({now.year}, {now.month}, {now.day}, {now.hour}, {now.minute}, {now.second}, tzinfo=timezone.utc)"

    code = f'''"""Auto-generated orbit ETL DAG: {spec.name}"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from airflow.decorators import dag, task

ROOT = Path("/opt/airflow/orbit")
DAG_ID = {dag_id!r}
SOURCE_TYPE = {spec.source_type!r}
SOURCE_PATH = {src_path!r}
SQL_QUERY = {spec.sql_query.strip()!r}
TARGET_DB = {spec.target_db!r}
RUN_CLEAN = {spec.run_clean!r}
RUN_PROFILE = {spec.run_profile!r}


@dag(
    dag_id=DAG_ID,
    start_date={start_expr},
    schedule={sched!r},
    catchup=False,
    default_args={{"owner": "orbit", "retries": 1, "retry_delay": timedelta(minutes=1)}},
    tags=["orbit", SOURCE_TYPE],
)
def pipeline():
    @task
    def run_etl() -> str:
        from dotenv import dotenv_values
        import polars as pl

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        if SOURCE_TYPE == "parquet":
            lf = pl.scan_parquet(ROOT / SOURCE_PATH)
        elif SOURCE_TYPE == "csv":
            lf = pl.scan_csv(ROOT / SOURCE_PATH)
        else:
            import re
            creds = dotenv_values(ROOT / "user/inputs/metadata/.env_user_creds")
            q = SQL_QUERY.strip()
            if not q.upper().startswith(("SELECT", "WITH")) or re.search(r"\\b(INSERT|UPDATE|DELETE|DROP|CREATE|ALTER|TRUNCATE)\\b", q, re.I):
                raise ValueError("Only read-only SELECT/WITH queries are allowed.")
            if SOURCE_TYPE == "postgres":
                import psycopg2
                with psycopg2.connect(
                    host=creds.get("VAR_POSTGRES_HOST"), port=creds.get("VAR_POSTGRES_PORT") or "5432",
                    database=creds.get("VAR_POSTGRES_DATABASE"), user=creds.get("VAR_POSTGRES_USERNAME"),
                    password=creds.get("VAR_POSTGRES_PASSWORD"),
                ) as conn, conn.cursor() as cur:
                    cur.execute(q)
                    df = pl.DataFrame(cur.fetchall(), schema=[d[0] for d in cur.description], orient="row")
            else:
                import pyodbc
                srv = creds.get("VAR_MSSQL_SERVER") or ""
                port = creds.get("VAR_MSSQL_PORT") or "1433"
                s = f"{{srv}},{{port}}" if port and port != "1433" else srv
                with pyodbc.connect(
                    "DRIVER={{ODBC Driver 18 for SQL Server}};"
                    + f"SERVER={{s}};DATABASE={{creds.get('VAR_MSSQL_DATABASE')}};"
                    + f"UID={{creds.get('VAR_MSSQL_USERNAME')}};PWD={{creds.get('VAR_MSSQL_PASSWORD')}};TrustServerCertificate=yes;"
                ) as conn:
                    cur = conn.cursor()
                    cur.execute(q)
                    df = pl.DataFrame([list(r) for r in cur.fetchall()], schema=[d[0] for d in cur.description], orient="row")
            lf = df.lazy()

        if RUN_CLEAN:
            from engines.transformer.trans_pipeline import TransformConfig, transform_lazy
            lf, _, _ = transform_lazy(lf, config=TransformConfig())

        out_dir = ROOT / "engines/transformer/extractors" / TARGET_DB
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{{DAG_ID}}_{{ts}}.parquet"
        lf.sink_parquet(out_path, compression="zstd")

        if RUN_PROFILE:
            from engines.transformer.profiling.profiling_main import DataProfiler
            profiler = DataProfiler(pl.read_parquet(out_path), file_path=out_path)
            r_dir = ROOT / "user/deliverables/reports"
            r_dir.mkdir(parents=True, exist_ok=True)
            (r_dir / f"{{out_path.stem}}_profile.json").write_text(
                json.dumps({{"overview": profiler.overview(), "issues": profiler.detect_issues()}}, indent=2, default=str),
                encoding="utf-8",
            )
        return str(out_path)

    run_etl()


pipeline()
'''
    DAGS_DIR.mkdir(parents=True, exist_ok=True)
    dag_path = DAGS_DIR / f"{dag_id}_dag.py"
    dag_path.write_text(code, encoding="utf-8")
    return dag_path


def deploy_pipeline(spec: PipelineSpec, client: AirflowClient | None = None, *, start_if_offline: bool = False, progress_cb=None) -> dict[str, Any]:
    af = client or AirflowClient()
    if progress_cb:
        progress_cb(15, 100, f"Writing DAG '{spec.dag_id}'")
    dag_path = generate_dag(spec)

    ok, msg = af.health()
    if not ok and start_if_offline:
        if progress_cb:
            progress_cb(30, 100, "Starting Airflow containers")
        started, err = af.start_docker()
        if not started:
            raise RuntimeError(err)
        for _ in range(30):
            ok, msg = af.health()
            if ok:
                break
            time.sleep(3)

    if not ok:
        return {"dag_id": spec.dag_id, "dag_path": str(dag_path), "registered": False, "triggered": False, "message": msg}

    if progress_cb:
        progress_cb(60, 100, f"Waiting for scheduler to load '{spec.dag_id}'")
    for _ in range(18):
        if af.get_dag(spec.dag_id) is not None:
            af.set_paused(spec.dag_id, False)
            run = af.trigger(spec.dag_id) if spec.trigger_now else None
            return {
                "dag_id": spec.dag_id,
                "dag_path": str(dag_path),
                "registered": True,
                "triggered": run is not None,
                "dag_run_id": (run or {}).get("dag_run_id"),
            }
        time.sleep(2)

    return {"dag_id": spec.dag_id, "dag_path": str(dag_path), "registered": False, "triggered": False}
