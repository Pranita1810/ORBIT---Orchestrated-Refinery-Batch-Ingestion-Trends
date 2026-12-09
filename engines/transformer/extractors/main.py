"""Extract user uploaded data !!"""

import os
import re
from typing import Any
from dotenv import load_dotenv
from pathlib import Path
import polars as pl
from datetime import datetime
import pyarrow.parquet as pq

#ACCESS ENV & LOAD IT.
ROOT_DIR = Path(__file__).resolve().parents[3]
ENV_DIR =  ROOT_DIR / "user" / "inputs" /"metadata" / ".env_user_creds"
load_dotenv(ENV_DIR, override=True)

DEFAULT_DATABASE = "raw_parquets"
TRANSFORMED_DATABASE = "transformed_data"
ETL_LOADED_DATABASE = "etl_loaded"


def get_extractors_root() -> Path:
    return Path(__file__).resolve().parent


DEFAULT_PARQUET_PATH = get_extractors_root() / DEFAULT_DATABASE / "extracted.parquet"


def _resolve_default_source() -> Path:
    raw_dir = get_extractors_root() / DEFAULT_DATABASE
    if raw_dir.exists():
        parquets = sorted(
            (p for p in raw_dir.glob("*.parquet") if p.name != DEFAULT_PARQUET_PATH.name),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if parquets:
            return parquets[0]
    sample = ROOT_DIR / "user" / "inputs" / "raw" / "sample_sales.csv"
    if sample.exists():
        return sample
    raise FileNotFoundError("No input source provided and no default parquet/CSV found.")


def extract_to_parquet(
    source: Any = None,
    output_path: str | Path | None = DEFAULT_PARQUET_PATH,
) -> pl.LazyFrame:
    """Load any tabular source (DataFrame, CSV, TSV, Parquet, JSON, Excel) as a LazyFrame."""
    if source is None:
        source = _resolve_default_source()

    source_path: Path | None = None
    if isinstance(source, pl.LazyFrame):
        lf = source
    elif isinstance(source, pl.DataFrame):
        lf = source.lazy()
    elif type(source).__module__.startswith("pandas"):
        lf = pl.from_pandas(source).lazy()
    elif isinstance(source, (str, Path)):
        source_path = Path(source)
        if not source_path.exists():
            raise FileNotFoundError(f"Source file not found: {source_path}")
        ext = source_path.suffix.lower()
        if ext == ".parquet":
            lf = pl.scan_parquet(source_path)
        elif ext in (".csv", ".txt"):
            lf = pl.scan_csv(source_path, infer_schema_length=10_000, ignore_errors=True)
        elif ext == ".tsv":
            lf = pl.scan_csv(source_path, separator="\t", infer_schema_length=10_000, ignore_errors=True)
        elif ext in (".ndjson", ".jsonl"):
            lf = pl.scan_ndjson(source_path)
        elif ext == ".json":
            lf = pl.read_json(source_path).lazy()
        elif ext in (".xlsx", ".xls"):
            lf = pl.read_excel(source_path).lazy()
        else:
            raise ValueError(f"Unsupported tabular file extension: {ext}")
    else:
        raise TypeError(f"Unsupported tabular source type: {type(source).__name__}")

    if output_path is None:
        return lf

    out = Path(output_path)
    if source_path is not None and source_path.resolve() == out.resolve():
        return lf

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    try:
        lf.sink_parquet(tmp, compression="zstd")
        os.replace(tmp, out)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return pl.scan_parquet(out)


def sanitize_db_name(name: str | None) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", (name or "").strip().replace(" ", "_")).strip("._-")
    if not cleaned or cleaned.lower() == "__pycache__":
        return DEFAULT_DATABASE
    return cleaned


def list_database_folders(root: Path | None = None) -> list[str]:
    base = Path(root) if root else get_extractors_root()
    base.mkdir(parents=True, exist_ok=True)
    (base / DEFAULT_DATABASE).mkdir(parents=True, exist_ok=True)
    (base / ETL_LOADED_DATABASE).mkdir(parents=True, exist_ok=True)
    folders = sorted(
        p.name for p in base.iterdir()
        if p.is_dir() and not p.name.startswith((".", "_"))
    )
    for priority in reversed((DEFAULT_DATABASE, ETL_LOADED_DATABASE, TRANSFORMED_DATABASE)):
        if priority in folders:
            folders.remove(priority)
            folders.insert(0, priority)
    return folders


#UNIVERSLA OUPUT
def output_parquet():
    OUT_DIR = get_extractors_root() / DEFAULT_DATABASE
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return OUT_DIR / f"raw_{ts}.parquet"



#PARQUET EXTRACTOR
class ParquetSaver:
    def __init__(self, output_path):
        self.output_path = output_path
        self.writer = None

    def saver(self, df):
        table = df.to_arrow()
        if self.writer is None:
            self.writer = pq.ParquetWriter(
                self.output_path,
                table.schema,
                compression='lz4',
                write_statistics=False
            )
        self.writer.write_table(table)

    def close(self):
        if self.writer is not None:
            self.writer.close()
            self.writer = None



#CSV EXTRACTOR
class CSVExtractor:
    def __init__(self, chunk=100_000):
        self.csv_path = os.getenv('VAR_FILE_PATH')
        self.chunk_size = chunk

    @staticmethod
    def _estimate_total_rows(csv_path: str) -> int:
        try:
            file_size = os.path.getsize(csv_path)
            if file_size <= 0:
                return 1
            with open(csv_path, "rb") as f:
                sample = f.read(65536)
            newlines = sample.count(b"\n")
            if newlines > 0 and len(sample) > 0:
                return max(1, int(file_size * newlines / len(sample)))
        except OSError:
            pass
        return 0

    def extract(self, progress_cb=None, cancel_event=None):
        csv_path = self.csv_path
        chunk = self.chunk_size
        est_total = self._estimate_total_rows(csv_path) if progress_cb is not None else 0
        chunked_df = pl.scan_csv(csv_path)
        output_path = output_parquet()
        instance = ParquetSaver(output_path)
        rows_done = 0
        try:
            if progress_cb is not None:
                progress_cb(0, est_total, "Extracting CSV to Parquet")
            for batches in chunked_df.collect_batches(chunk_size=chunk):
                if cancel_event is not None and cancel_event.is_set():
                    instance.close()
                    Path(output_path).unlink(missing_ok=True)
                    raise InterruptedError("cancelled")
                instance.saver(batches)
                rows_done += batches.height
                if progress_cb is not None:
                    tot = max(est_total, rows_done + 1) if est_total else 0
                    progress_cb(rows_done, tot, f"Extracting CSV ({rows_done:,} rows)")
            instance.close()
            if progress_cb is not None:
                final_tot = max(1, rows_done)
                progress_cb(final_tot, final_tot, f"Extracted {rows_done:,} rows")
        except Exception:
            instance.close()
            raise



#POSTGRE EXTRACTOR
class PostGresExtractor:
    def __init__(self, offset=0, limit=25000):
        self.offset = offset
        self.limit = limit
        self.host = os.getenv("VAR_POSTGRES_HOST")
        self.port = os.getenv("VAR_POSTGRES_PORT")
        self.database = os.getenv("VAR_POSTGRES_DATABASE")
        self.username = os.getenv("VAR_POSTGRES_USERNAME")
        self.password = os.getenv("VAR_POSTGRES_PASSWORD")
        self.query = os.getenv("VAR_POSTGRES_QUERY")

    def server_connection(self):
        import psycopg2
        try:
            conn = psycopg2.connect(host=self.host, port=self.port, database=self.database, user=self.username, password=self.password)
            return conn
        except Exception as e:
            return e

    def extract(self, progress_cb=None, cancel_event=None):
        conn = self.server_connection()
        if isinstance(conn, Exception):
            return conn
        pr_instance = ParquetSaver(output_parquet())
        rows_done = 0
        try:
            cursor = conn.cursor()
            cursor.execute(self.query)
            col = [i[0] for i in cursor.description] if cursor.description else []
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("cancelled")
                batch = cursor.fetchmany(25_000)
                if not batch:
                    break
                df = pl.DataFrame(batch, schema=col, orient='row')
                pr_instance.saver(df)
                rows_done += len(batch)
                if progress_cb is not None:
                    progress_cb(rows_done, 0, f"Extracting PostgreSQL ({rows_done:,} rows)")
            pr_instance.close()
            cursor.close()
            conn.close()
        except Exception as e:
            pr_instance.close()
            try:
                conn.close()
            except Exception:
                pass
            return e



#SSMS EXTRACTOR
class SSMSExtractor:
    def __init__(self):
        self.server = os.getenv('VAR_MSSQL_SERVER')
        self.port = os.getenv('VAR_MSSQL_PORT')
        self.database = os.getenv('VAR_MSSQL_DATABASE')
        self.username = os.getenv('VAR_MSSQL_USERNAME')
        self.password = os.getenv('VAR_MSSQL_PASSWORD')
        self.query = os.getenv('VAR_MSSQL_QUERY')
        self.driver = '{ODBC Driver 17 for SQL Server}'

    def server_connection(self):
        import pyodbc
        try:
            conn = pyodbc.connect(
                f"SERVER={self.server};"
                f"DATABASE={self.database};"
                f"UID={self.username};"
                f"PWD={self.password};"
                f"DRIVER={self.driver};"
                "Trusted_Connection=yes;"
            )
            return conn
        except Exception as e:
            return e

    def extract(self, progress_cb=None, cancel_event=None):
        conn = self.server_connection()
        if isinstance(conn, Exception):
            return conn
        cursor = conn.cursor()
        ms_instance = ParquetSaver(output_parquet())
        rows_done = 0
        try:
            cursor.execute(self.query)
            col = [i[0] for i in cursor.description] if cursor.description else []
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("cancelled")
                batch = cursor.fetchmany(25_000)
                if not batch:
                    break
                data = [tuple(row) for row in batch]
                df = pl.DataFrame(data, orient='row', schema=col)
                ms_instance.saver(df)
                rows_done += len(batch)
                if progress_cb is not None:
                    progress_cb(rows_done, 0, f"Extracting MSSQL ({rows_done:,} rows)")
        except Exception as e:
            return e
        finally:
            ms_instance.close()
            cursor.close()
            try:
                conn.close()
            except Exception:
                pass