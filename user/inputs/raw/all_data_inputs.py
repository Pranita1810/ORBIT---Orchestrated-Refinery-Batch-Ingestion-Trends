from __future__ import annotations

import array
import csv
import io
import json
import os
import re
import tempfile
import urllib.request
import urllib.parse
import fastexcel
import polars as pl
import psycopg2
import pyodbc

from frontend.pages.data_ingestion import page


# ════════════════════════════════════════════════════════════════════════════
#  STRICT READ-ONLY QUERY VALIDATOR (SECURITY ENFORCEMENT)
# ════════════════════════════════════════════════════════════════════════════
READONLY_FORBIDDEN_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|CREATE|ALTER|TRUNCATE|REPLACE|MERGE|EXEC|EXECUTE|GRANT|REVOKE|INTO|CALL|LOCK)\b",
    re.IGNORECASE,
)


def validate_readonly_query(query: str) -> tuple[bool, str]:
    """Validates that a SQL query is strictly read-only (SELECT / WITH / EXPLAIN).
    Strictly blocks INSERT, UPDATE, DELETE, CREATE, DROP, ALTER, TRUNCATE, etc.
    """
    clean = re.sub(r"--.*?$|/\*.*?\*/", "", query, flags=re.MULTILINE | re.DOTALL).strip()
    if not clean:
        return False, "Query is empty."

    # Must start with a read-only keyword
    if not clean.upper().startswith(("SELECT", "WITH", "EXPLAIN")):
        return False, "Query must begin with a read-only statement (SELECT or WITH)."

    # Check for forbidden mutation keywords anywhere in query tokens
    match = READONLY_FORBIDDEN_RE.search(clean)
    if match:
        cmd = match.group(0).upper()
        return False, f"Forbidden mutation command '{cmd}' detected. Only data viewing is permitted."

    return True, ""


# ════════════════════════════════════════════════════════════════════════════
#  1. FILE INPUTS (CSV & EXCEL)
# ════════════════════════════════════════════════════════════════════════════
class CsvDiskSource:
    """Memory-efficient disk-backed CSV pager using sparse byte offsets.

    Builds a tiny sparse row-offset index (1 uint64 every `stride` rows) in
    bounded 4 MB streaming chunks so multi-GB CSV files can be paginated and
    filtered without loading the dataset into RAM. Supports deferred/async indexing
    so the GUI never freezes while opening large files.
    """

    def __init__(
        self,
        path: str,
        delimiter: str = ",",
        stride: int = 500,
        build_index: bool = True,
        delete_on_close: bool = False,
    ):
        self.path = path
        self.delimiter = delimiter
        self.stride = max(1, stride)
        self.delete_on_close = delete_on_close
        self._offsets = array.array("Q")
        self.headers: list[str] = []
        self.total_rows: int = 0
        self.file_size: int = 0
        self.index_ready: bool = False
        self._data_start: int = 0
        self._read_header()
        if build_index:
            self.build_index()

    def _read_header(self):
        self.headers = []
        self._data_start = 0
        self.file_size = os.path.getsize(self.path)
        with open(self.path, "rb") as f:
            header_bytes = bytearray()
            in_quotes = False
            while True:
                line = f.readline()
                if not line:
                    break
                header_bytes.extend(line)
                if line.count(b'"') & 1:
                    in_quotes = not in_quotes
                if not in_quotes:
                    break
            if not header_bytes:
                return
            header_text = bytes(header_bytes).decode("utf-8-sig", errors="replace").rstrip("\r\n")
            self.headers = next(csv.reader([header_text], delimiter=self.delimiter), [])
            self._data_start = f.tell()

    def read_head_slice(self, limit: int) -> list[list[str]]:
        """Immediately read up to `limit` initial rows before full index completes."""
        if not self.path or not self.headers or limit <= 0:
            return []
        ncols = len(self.headers)
        rows: list[list[str]] = []
        with open(self.path, "rb") as f:
            f.seek(self._data_start)
            wrapper = io.TextIOWrapper(f, encoding="utf-8-sig", errors="replace", newline="")
            reader = csv.reader(wrapper, delimiter=self.delimiter)
            for _ in range(limit):
                r = next(reader, None)
                if r is None:
                    break
                rows.append(self._normalize_row(r, ncols))
        return rows

    def build_index(self, progress_cb=None, cancel_event=None) -> bool:
        """Scan file in 4 MB chunks to populate sparse offsets. Returns False if cancelled."""
        self.index_ready = False
        self._offsets = array.array("Q")
        self.total_rows = 0
        if not self.headers:
            self.index_ready = True
            return True

        data_start = self._data_start
        self._offsets.append(data_start)
        pos = data_start
        buf_size = 4 * 1024 * 1024
        in_quotes = False
        last_byte_nl = True
        total_bytes = self.file_size or 1
        last_emit = 0

        with open(self.path, "rb") as f:
            f.seek(data_start)
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    self._offsets = array.array("Q")
                    self.total_rows = 0
                    return False
                buf = f.read(buf_size)
                if not buf:
                    break
                last_byte_nl = buf.endswith(b"\n")
                has_quote = b'"' in buf
                start = 0
                while True:
                    nl = buf.find(b"\n", start)
                    if nl == -1:
                        if has_quote and (buf.count(b'"', start) & 1):
                            in_quotes = not in_quotes
                        break
                    if has_quote and (buf.count(b'"', start, nl) & 1):
                        in_quotes = not in_quotes
                    if not in_quotes:
                        self.total_rows += 1
                        if self.total_rows % self.stride == 0:
                            self._offsets.append(pos + nl + 1)
                    start = nl + 1
                pos += len(buf)
                if progress_cb is not None and (pos - last_emit >= 8 * 1024 * 1024 or pos >= total_bytes):
                    last_emit = pos
                    progress_cb(pos, total_bytes, self.total_rows)

            if not last_byte_nl and pos > data_start:
                self.total_rows += 1

        self.index_ready = True
        if progress_cb is not None:
            progress_cb(total_bytes, total_bytes, self.total_rows)
        return True

    def _normalize_row(self, row: list[str], ncols: int) -> list[str]:
        if len(row) < ncols:
            return row + [""] * (ncols - len(row))
        if len(row) > ncols:
            return row[:ncols]
        return row

    def read_slice(self, offset: int, limit: int) -> list[list[str]]:
        """Read `limit` rows starting at 0-based `offset` directly from disk."""
        if not self.index_ready:
            return self.read_head_slice(limit) if offset == 0 else []
        if not self.path or self.total_rows == 0 or offset >= self.total_rows or limit <= 0:
            return []
        block = min(offset // self.stride, len(self._offsets) - 1)
        skip = offset - block * self.stride
        start_byte = self._offsets[block]
        ncols = len(self.headers)
        rows: list[list[str]] = []
        with open(self.path, "rb") as f:
            f.seek(start_byte)
            wrapper = io.TextIOWrapper(f, encoding="utf-8-sig", errors="replace", newline="")
            reader = csv.reader(wrapper, delimiter=self.delimiter)
            for _ in range(skip):
                if next(reader, None) is None:
                    return []
            for _ in range(limit):
                r = next(reader, None)
                if r is None:
                    break
                rows.append(self._normalize_row(r, ncols))
        return rows

    def filter_rows(self, query: str, column: str = "All Columns", cancel_event=None) -> array.array | None:
        """Stream CSV from disk and return matching 0-based row indices (or None if cancelled)."""
        q = query.strip().lower()
        if not q or not self.path or not self._offsets:
            return None
        col_idx = self.headers.index(column) if column != "All Columns" and column in self.headers else None
        matched = array.array("Q")
        with open(self.path, "rb") as f:
            f.seek(self._offsets[0])
            wrapper = io.TextIOWrapper(f, encoding="utf-8-sig", errors="replace", newline="")
            reader = csv.reader(wrapper, delimiter=self.delimiter)
            for idx, row in enumerate(reader):
                if cancel_event is not None and (idx & 2047) == 0 and cancel_event.is_set():
                    return None
                if col_idx is not None:
                    val = row[col_idx] if col_idx < len(row) else ""
                    if q in val.lower():
                        matched.append(idx)
                elif any(q in cell.lower() for cell in row):
                    matched.append(idx)
        return matched

    def read_filtered_slice(
        self, matched_rows: array.array, offset: int, limit: int
    ) -> list[list[str]]:
        """Read `limit` rows from `matched_rows[offset:offset+limit]` via sparse seeks."""
        if not self.path or not matched_rows or offset >= len(matched_rows) or limit <= 0:
            return []
        targets = matched_rows[offset : offset + limit]
        ncols = len(self.headers)
        rows: list[list[str]] = []
        with open(self.path, "rb") as f:
            wrapper: io.TextIOWrapper | None = None
            reader = None
            cur_row = -1
            for target in targets:
                if reader is None or target < cur_row or target - cur_row >= self.stride:
                    if wrapper is not None:
                        wrapper.detach()
                    block = min(target // self.stride, len(self._offsets) - 1)
                    cur_row = block * self.stride
                    f.seek(self._offsets[block])
                    wrapper = io.TextIOWrapper(f, encoding="utf-8-sig", errors="replace", newline="")
                    reader = csv.reader(wrapper, delimiter=self.delimiter)
                while cur_row < target:
                    if next(reader, None) is None:
                        cur_row = target + 1
                        break
                    cur_row += 1
                r = next(reader, None)
                if r is None:
                    break
                cur_row += 1
                rows.append(self._normalize_row(r, ncols))
            if wrapper is not None:
                wrapper.detach()
        return rows

    def close(self):
        """Release index buffers and reset metadata."""
        self._offsets = array.array("Q")
        self.headers = []
        self.total_rows = 0
        self.index_ready = False
        if self.delete_on_close and self.path and os.path.exists(self.path):
            try:
                os.remove(self.path)
            except OSError:
                pass
            self.path = ""


class ExcelDiskSource:
    """Memory-efficient paginated Excel reader backed by fastexcel sheet slicing.

    Reads only worksheet metadata on open and loads only the active page slice
    (`skip_rows`, `n_rows`) on demand without materializing the full workbook in RAM.
    """

    def __init__(self, path: str, sheet_name: str | None = None):
        self.path = path
        reader = fastexcel.read_excel(self.path)
        sheets = reader.sheet_names
        if not sheets:
            raise ValueError("Excel workbook contains no sheets.")
        if sheet_name and sheet_name in sheets:
            self.sheet = sheet_name
        elif sheet_name:
            raise ValueError(f"Sheet '{sheet_name}' not found. Available: {', '.join(sheets)}")
        else:
            self.sheet = sheets[0]

        meta = reader.load_sheet(self.sheet, n_rows=0)
        self.headers: list[str] = [c.name for c in meta.available_columns()]
        self.total_rows: int = int(meta.total_height)
        self.index_ready: bool = True

    def _df_to_rows(self, df: pl.DataFrame) -> list[list[str]]:
        return [
            [str(v) if v is not None else "" for v in row]
            for row in df.iter_rows()
        ]

    def read_slice(self, offset: int, limit: int) -> list[list[str]]:
        if not self.path or self.total_rows == 0 or offset >= self.total_rows or limit <= 0:
            return []
        df = fastexcel.read_excel(self.path).load_sheet(
            self.sheet, header_row=0, skip_rows=offset, n_rows=limit
        ).to_polars()
        return self._df_to_rows(df)

    def filter_rows(self, query: str, column: str = "All Columns", cancel_event=None) -> array.array | None:
        q = query.strip().lower()
        if not q or not self.path or self.total_rows == 0:
            return None
        col_idx = self.headers.index(column) if column != "All Columns" and column in self.headers else None
        matched = array.array("Q")
        chunk_size = 5000
        reader = fastexcel.read_excel(self.path)
        for start in range(0, self.total_rows, chunk_size):
            if cancel_event is not None and cancel_event.is_set():
                return None
            df = reader.load_sheet(
                self.sheet, header_row=0, skip_rows=start, n_rows=chunk_size
            ).to_polars()
            for local_idx, row in enumerate(df.iter_rows()):
                if col_idx is not None:
                    val = str(row[col_idx]) if col_idx < len(row) and row[col_idx] is not None else ""
                    if q in val.lower():
                        matched.append(start + local_idx)
                elif any(v is not None and q in str(v).lower() for v in row):
                    matched.append(start + local_idx)
        return matched

    def read_filtered_slice(self, matched_rows: array.array, offset: int, limit: int) -> list[list[str]]:
        if not self.path or not matched_rows or offset >= len(matched_rows) or limit <= 0:
            return []
        targets = matched_rows[offset : offset + limit]
        reader = fastexcel.read_excel(self.path)
        rows: list[list[str]] = []
        i = 0
        n = len(targets)
        while i < n:
            base = targets[i]
            end = base
            j = i + 1
            while j < n and targets[j] - base < 250:
                end = targets[j]
                j += 1
            df = reader.load_sheet(
                self.sheet, header_row=0, skip_rows=base, n_rows=(end - base + 1)
            ).to_polars()
            chunk_rows = self._df_to_rows(df)
            for k in range(i, j):
                rel = targets[k] - base
                if 0 <= rel < len(chunk_rows):
                    rows.append(chunk_rows[rel])
            i = j
        return rows

    def close(self):
        self.headers = []
        self.total_rows = 0
        self.index_ready = False


class _SqlFilterToken:
    """Lightweight filter descriptor passed through PaginatedPolarsTableModel."""

    def __init__(self, query: str, column: str, total_matches: int):
        self.query = query
        self.column = column
        self.total_matches = total_matches

    def __len__(self) -> int:
        return self.total_matches


class SqlPaginatedSource:
    """Server-side SQL pagination source for PostgreSQL and MSSQL.

    Never pulls full multi-GB tables into client RAM: counts total rows on the
    server and fetches only the active page slice (`LIMIT/OFFSET` or `OFFSET/FETCH`)
    plus optional SQL-pushed `LIKE`/`ILIKE` filtering.
    """

    def __init__(self, dialect: str, conn_factory, query: str):
        self.dialect = dialect  # 'postgres' | 'mssql'
        self._conn_factory = conn_factory
        self.base_query = self._clean_query(query)
        is_ok, err = validate_readonly_query(self.base_query)
        if not is_ok:
            raise PermissionError(err)

        self.headers: list[str] = []
        self.total_rows: int = 0
        self.index_ready: bool = True
        self._init_metadata()

    @staticmethod
    def _clean_query(query: str) -> str:
        return query.strip().rstrip(";").strip()

    def _quote_col(self, col: str) -> str:
        if self.dialect == "postgres":
            return '"' + col.replace('"', '""') + '"'
        return "[" + col.replace("]", "]]") + "]"

    def _build_where(self, query_text: str, column: str) -> tuple[str, list]:
        q = query_text.strip()
        if not q or not self.headers:
            return "", []
        ph = "%s" if self.dialect == "postgres" else "?"
        cols = [column] if (column != "All Columns" and column in self.headers) else self.headers
        clauses = []
        params = []
        pat = f"%{q}%" if self.dialect == "postgres" else f"%{q.lower()}%"
        for c in cols:
            qc = self._quote_col(c)
            if self.dialect == "postgres":
                clauses.append(f"COALESCE(CAST({qc} AS TEXT), '') ILIKE {ph}")
            else:
                clauses.append(f"LOWER(COALESCE(CAST({qc} AS NVARCHAR(MAX)), '')) LIKE {ph}")
            params.append(pat)
        return " WHERE " + " OR ".join(clauses), params

    def _init_metadata(self):
        conn = self._conn_factory()
        cur = conn.cursor()
        try:
            # Fetch schema with 0 rows
            cur.execute(f"SELECT * FROM ({self.base_query}) AS _orbit_meta WHERE 1 = 0")
            self.headers = [desc[0] for desc in cur.description] if cur.description else []
            cur.execute(f"SELECT COUNT(*) FROM ({self.base_query}) AS _orbit_cnt")
            row = cur.fetchone()
            self.total_rows = int(row[0]) if row and row[0] is not None else 0
        finally:
            cur.close()
            conn.close()

    def _query_rows(self, where_sql: str, params: list, offset: int, limit: int) -> list[list[str]]:
        if not self.headers or limit <= 0:
            return []
        ph = "%s" if self.dialect == "postgres" else "?"
        if self.dialect == "postgres":
            sql = f"SELECT * FROM ({self.base_query}) AS _orbit_p{where_sql} LIMIT {ph} OFFSET {ph}"
            q_params = list(params) + [limit, offset]
        else:
            sql = (
                f"SELECT * FROM ({self.base_query}) AS _orbit_p{where_sql} "
                f"ORDER BY (SELECT NULL) OFFSET {ph} ROWS FETCH NEXT {ph} ROWS ONLY"
            )
            q_params = list(params) + [offset, limit]

        conn = self._conn_factory()
        cur = conn.cursor()
        try:
            cur.execute(sql, q_params)
            rows = cur.fetchall()
            return [[str(v) if v is not None else "" for v in r] for r in rows]
        finally:
            cur.close()
            conn.close()

    def read_slice(self, offset: int, limit: int) -> list[list[str]]:
        if self.total_rows == 0 or offset >= self.total_rows:
            return []
        return self._query_rows("", [], offset, limit)

    def filter_rows(self, query: str, column: str = "All Columns", cancel_event=None):
        q = query.strip()
        if not q:
            return None
        if cancel_event is not None and cancel_event.is_set():
            return None
        where_sql, params = self._build_where(q, column)
        conn = self._conn_factory()
        cur = conn.cursor()
        try:
            cur.execute(f"SELECT COUNT(*) FROM ({self.base_query}) AS _orbit_fcnt{where_sql}", params)
            row = cur.fetchone()
            cnt = int(row[0]) if row and row[0] is not None else 0
            return _SqlFilterToken(q, column, cnt)
        finally:
            cur.close()
            conn.close()

    def read_filtered_slice(self, token: _SqlFilterToken, offset: int, limit: int) -> list[list[str]]:
        if token is None or token.total_matches == 0 or offset >= token.total_matches:
            return []
        where_sql, params = self._build_where(token.query, token.column)
        return self._query_rows(where_sql, params, offset, limit)

    def close(self):
        self.headers = []
        self.total_rows = 0
        self.index_ready = False


class ExcelCsv:
    @staticmethod
    def user_input_csv(paginated: bool = False, defer_index: bool = False):
        path = page.var_file_path
        delimiter = getattr(page, "var_csv_delimiter", ",") or ","
        try:
            if paginated:
                return CsvDiskSource(path, delimiter=delimiter, build_index=not defer_index)
            user_csv_df = pl.read_csv(path, separator=delimiter)
        except Exception as e:
            print("CSV read error:", e)
            return e
        return user_csv_df

    @staticmethod
    def user_input_csv_paginated(defer_index: bool = False):
        """Open CSV via disk-backed sparse-offset pagination without loading into RAM."""
        return ExcelCsv.user_input_csv(paginated=True, defer_index=defer_index)

    @staticmethod
    def user_input_xl(paginated: bool = False):
        path = page.var_file_path
        sheet = getattr(page, "var_excel_sheet", "") or None
        try:
            if paginated:
                return ExcelDiskSource(path, sheet_name=sheet)
            user_xl_df = pl.read_excel(path, sheet_name=sheet)
        except Exception as e:
            print("Excel read error:", e)
            return e
        return user_xl_df

    @staticmethod
    def user_input_xl_paginated():
        """Open Excel via sheet-slice pagination without loading full sheet into RAM."""
        return ExcelCsv.user_input_xl(paginated=True)


# ════════════════════════════════════════════════════════════════════════════
#  2. MICROSOFT SQL SERVER CONNECTION & OPERATIONS
# ════════════════════════════════════════════════════════════════════════════
class MsSQL:
    @staticmethod
    def creds():
        SERVER = page.var_mssql_server
        PORT = page.var_mssql_port or "1433"
        DATABASE = page.var_mssql_database
        USERNAME = page.var_mssql_username
        PASSWORD = page.var_mssql_password
        DRIVER = "{ODBC Driver 18 for SQL Server}"
        return SERVER, PORT, DATABASE, USERNAME, PASSWORD, DRIVER

    @staticmethod
    def main_connection():
        SERVER, PORT, DATABASE, USERNAME, PASSWORD, DRIVER = MsSQL.creds()
        server_str = f"{SERVER},{PORT}" if PORT and PORT != "1433" else SERVER
        connection_string = (
            f"DRIVER={DRIVER};"
            f"SERVER={server_str};"
            f"DATABASE={DATABASE};"
            f"UID={USERNAME};"
            f"PWD={PASSWORD};"
            "TrustServerCertificate=yes;"
            "LoginTimeout=5;"
        )
        return pyodbc.connect(connection_string)

    @staticmethod
    def test_connections() -> tuple[bool, str]:
        """Tests MSSQL server connection. Returns (success: bool, message: str)."""
        try:
            conn = MsSQL.main_connection()
            cur = conn.cursor()
            cur.execute("SELECT 1;")
            cur.close()
            conn.close()
            print("SQL server connected successfully")
            return True, "SQL Server connected successfully."
        except Exception as e:
            err_msg = str(e).splitlines()[0] if str(e) else "Unknown error"
            print(f"connection failed: {e}")
            return False, err_msg

    @staticmethod
    def test_connection() -> tuple[bool, str]:
        """Alias for test_connections."""
        return MsSQL.test_connections()

    @staticmethod
    def fetch_tables() -> list[str]:
        """Fetches list of table names from MSSQL database."""
        conn = MsSQL.main_connection()
        cur = conn.cursor()
        query = (
            "SELECT TABLE_SCHEMA + '.' + TABLE_NAME AS full_name "
            "FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_TYPE = 'BASE TABLE' "
            "ORDER BY TABLE_SCHEMA, TABLE_NAME;"
        )
        cur.execute(query)
        rows = cur.fetchall()
        cur.close()
        conn.close()
        return [r[0] for r in rows]

    @staticmethod
    def fetch_table_data(table_name: str, limit: int = 1000) -> pl.DataFrame:
        """Fetches the first `limit` rows of a table as a Polars DataFrame."""
        query = f"SELECT TOP {limit} * FROM {table_name};"
        return MsSQL.execute_view_query(query)

    @staticmethod
    def fetch_table_paginated(table_name: str):
        """Returns a server-side paginated source over the full MSSQL table."""
        return MsSQL.execute_view_query_paginated(f"SELECT * FROM {table_name}")

    @staticmethod
    def execute_view_query_paginated(query: str):
        """Executes read-only SQL with server-side OFFSET/FETCH pagination when wrappable."""
        is_ok, err = validate_readonly_query(query)
        if not is_ok:
            raise PermissionError(err)
        try:
            return SqlPaginatedSource("mssql", MsSQL.main_connection, query)
        except Exception:
            return MsSQL.execute_view_query(query)

    @staticmethod
    def execute_view_query(query: str) -> pl.DataFrame:
        """Executes a strictly read-only query and returns a Polars DataFrame."""
        is_ok, err = validate_readonly_query(query)
        if not is_ok:
            raise PermissionError(err)

        conn = MsSQL.main_connection()
        cur = conn.cursor()
        cur.execute(query)
        columns = [desc[0] for desc in cur.description] if cur.description else []
        rows = [list(r) for r in cur.fetchall()] if cur.description else []
        cur.close()
        conn.close()
        return pl.DataFrame(rows, schema=columns, orient="row")


# ════════════════════════════════════════════════════════════════════════════
#  3. POSTGRESQL CONNECTION & OPERATIONS
# ════════════════════════════════════════════════════════════════════════════
class PostgreSQL:
    @staticmethod
    def creds():
        HOST = page.var_postgres_host
        DATABASE = page.var_postgres_database
        USERNAME = page.var_postgres_username
        PASSWORD = page.var_postgres_password
        PORT = page.var_postgres_port or "5432"
        return HOST, DATABASE, USERNAME, PASSWORD, PORT

    @staticmethod
    def main_connection():
        HOST, DATABASE, USERNAME, PASSWORD, PORT = PostgreSQL.creds()
        return psycopg2.connect(
            host=HOST,
            database=DATABASE,
            user=USERNAME,
            password=PASSWORD,
            port=PORT,
            connect_timeout=5,
        )

    @staticmethod
    def test_connection() -> tuple[bool, str]:
        """Tests PostgreSQL connection. Returns (success: bool, message: str)."""
        try:
            with PostgreSQL.main_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute("SELECT 1;")
                    result = cursor.fetchone()
                    print("PostgreSQL connected:", result[0])
                    return True, "PostgreSQL connected successfully."
        except Exception as e:
            err_msg = str(e).splitlines()[0] if str(e) else "Unknown error"
            print(f"Connection failed: {e}")
            return False, err_msg

    @staticmethod
    def fetch_tables() -> list[str]:
        """Fetches list of base table names from PostgreSQL database."""
        with PostgreSQL.main_connection() as conn:
            with conn.cursor() as cursor:
                query = (
                    "SELECT table_schema || '.' || table_name AS full_name "
                    "FROM information_schema.tables "
                    "WHERE table_type = 'BASE TABLE' AND table_schema NOT IN ('pg_catalog', 'information_schema') "
                    "ORDER BY table_schema, table_name;"
                )
                cursor.execute(query)
                rows = cursor.fetchall()
        return [r[0] for r in rows]

    @staticmethod
    def fetch_table_data(table_name: str, limit: int = 1000) -> pl.DataFrame:
        """Fetches the first `limit` rows of a table as a Polars DataFrame."""
        query = f"SELECT * FROM {table_name} LIMIT {limit};"
        return PostgreSQL.execute_view_query(query)

    @staticmethod
    def fetch_table_paginated(table_name: str):
        """Returns a server-side paginated source over the full PostgreSQL table."""
        return PostgreSQL.execute_view_query_paginated(f"SELECT * FROM {table_name}")

    @staticmethod
    def execute_view_query_paginated(query: str):
        """Executes read-only SQL with server-side LIMIT/OFFSET pagination when wrappable."""
        is_ok, err = validate_readonly_query(query)
        if not is_ok:
            raise PermissionError(err)
        try:
            return SqlPaginatedSource("postgres", PostgreSQL.main_connection, query)
        except Exception:
            return PostgreSQL.execute_view_query(query)

    @staticmethod
    def execute_view_query(query: str) -> pl.DataFrame:
        """Executes a strictly read-only query and returns a Polars DataFrame."""
        is_ok, err = validate_readonly_query(query)
        if not is_ok:
            raise PermissionError(err)

        with PostgreSQL.main_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(query)
                columns = [desc[0] for desc in cursor.description] if cursor.description else []
                rows = cursor.fetchall() if cursor.description else []
        return pl.DataFrame(rows, schema=columns, orient="row")


# ════════════════════════════════════════════════════════════════════════════
#  4. REST API CLIENT & OPERATIONS
# ════════════════════════════════════════════════════════════════════════════
class RestAPI:
    @staticmethod
    def params():
        URL = getattr(page, "var_api_url", "")
        METHOD = getattr(page, "var_api_method", "GET") or "GET"
        HEADERS_RAW = getattr(page, "var_api_headers", "") or ""
        PAYLOAD_RAW = getattr(page, "var_api_payload", "") or ""
        return URL, METHOD, HEADERS_RAW, PAYLOAD_RAW

    @staticmethod
    def parse_headers(raw: str) -> dict:
        if not raw or not raw.strip():
            return {}
        raw = raw.strip()
        if raw.startswith("{"):
            try:
                return json.loads(raw)
            except Exception:
                pass
        headers = {}
        for line in raw.splitlines():
            line = line.strip()
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip()] = v.strip()
        return headers

    @staticmethod
    def parse_payload(raw: str):
        if not raw or not raw.strip():
            return None
        raw = raw.strip()
        if raw.startswith(("{", "[")):
            try:
                return json.loads(raw)
            except Exception:
                pass
        return raw

    @staticmethod
    def json_to_dataframe(parsed) -> pl.DataFrame:
        """Converts arbitrary JSON data structure into a tabular Polars DataFrame."""
        if isinstance(parsed, list):
            if not parsed:
                return pl.DataFrame()
            if isinstance(parsed[0], dict):
                return pl.DataFrame(parsed)
            return pl.DataFrame({"value": parsed})
        elif isinstance(parsed, dict):
            common_keys = ["data", "items", "results", "records", "rows", "values", "products", "users", "posts"]
            for k in common_keys:
                if k in parsed and isinstance(parsed[k], list) and len(parsed[k]) > 0 and isinstance(parsed[k][0], dict):
                    return pl.DataFrame(parsed[k])
            for k, v in parsed.items():
                if isinstance(v, list) and len(v) > 0 and isinstance(v[0], dict):
                    return pl.DataFrame(v)
            return pl.DataFrame([parsed])
        return pl.DataFrame({"value": [parsed]})

    @staticmethod
    def _build_request() -> urllib.request.Request:
        url, method, headers_raw, payload_raw = RestAPI.params()
        if not url:
            raise ValueError("API URL cannot be empty. Please enter an endpoint URL.")

        headers = RestAPI.parse_headers(headers_raw)
        payload = RestAPI.parse_payload(payload_raw)

        if not any(k.lower() == "user-agent" for k in headers):
            headers["User-Agent"] = "orbit-Analytics/1.0"

        req_data = None
        if method.upper() == "POST" and payload is not None:
            if isinstance(payload, (dict, list)):
                req_data = json.dumps(payload).encode("utf-8")
                if not any(k.lower() == "content-type" for k in headers):
                    headers["Content-Type"] = "application/json"
            else:
                req_data = str(payload).encode("utf-8")

        return urllib.request.Request(url, data=req_data, headers=headers, method=method.upper())

    @staticmethod
    def fetch_data() -> pl.DataFrame:
        """Fetches data from configured REST API endpoint and returns a Polars DataFrame."""
        req = RestAPI._build_request()
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw_bytes = resp.read()
            text = raw_bytes.decode("utf-8", errors="replace")

        try:
            parsed = json.loads(text)
            return RestAPI.json_to_dataframe(parsed)
        except Exception:
            try:
                return pl.read_csv(io.StringIO(text))
            except Exception:
                return pl.DataFrame({"raw_response": [text]})

    @staticmethod
    def fetch_data_paginated(progress_cb=None, cancel_event=None):
        """Stream REST API responses off the GUI thread.

        CSV/TSV payloads stream directly to a temporary disk file in 1 MB chunks
        and open via CsvDiskSource (safe for multi-GB responses); JSON payloads
        download in chunks with progress callbacks and parse into a DataFrame.
        """
        req = RestAPI._build_request()
        with urllib.request.urlopen(req, timeout=30) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            try:
                total_bytes = int(resp.headers.get("Content-Length") or 0)
            except ValueError:
                total_bytes = 0

            first_chunk = resp.read(1024 * 1024)
            if not first_chunk:
                return pl.DataFrame()

            stripped = first_chunk.lstrip()
            looks_json = ("json" in ctype) or stripped.startswith((b"{", b"["))
            looks_csv = ("csv" in ctype) or ("tab-separated" in ctype) or (
                not looks_json and b"\n" in first_chunk and (b"," in first_chunk or b"\t" in first_chunk)
            )

            bytes_read = len(first_chunk)
            if progress_cb is not None:
                progress_cb(bytes_read, total_bytes, "Downloading")

            if looks_csv:
                fd, tmp_path = tempfile.mkstemp(prefix="orbit_api_", suffix=".csv")
                try:
                    with os.fdopen(fd, "wb") as tmp_f:
                        tmp_f.write(first_chunk)
                        while True:
                            if cancel_event is not None and cancel_event.is_set():
                                raise InterruptedError("cancelled")
                            chunk = resp.read(1024 * 1024)
                            if not chunk:
                                break
                            tmp_f.write(chunk)
                            bytes_read += len(chunk)
                            if progress_cb is not None:
                                progress_cb(bytes_read, total_bytes, "Downloading")
                    delim = "\t" if "tab-separated" in ctype else ","
                    src = CsvDiskSource(
                        tmp_path, delimiter=delim, build_index=False, delete_on_close=True
                    )
                    ok = src.build_index(
                        progress_cb=(
                            (lambda b, tot, r: progress_cb(b, tot, f"Indexing {r:,} rows"))
                            if progress_cb is not None
                            else None
                        ),
                        cancel_event=cancel_event,
                    )
                    if not ok:
                        src.close()
                        return None
                    return src
                except Exception:
                    if os.path.exists(tmp_path):
                        try:
                            os.remove(tmp_path)
                        except OSError:
                            pass
                    raise

            buf = bytearray(first_chunk)
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    return None
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                buf.extend(chunk)
                bytes_read += len(chunk)
                if progress_cb is not None:
                    progress_cb(bytes_read, total_bytes, "Downloading")

        text = bytes(buf).decode("utf-8", errors="replace")
        del buf
        try:
            parsed = json.loads(text)
            return RestAPI.json_to_dataframe(parsed)
        except Exception:
            try:
                return pl.read_csv(io.StringIO(text))
            except Exception:
                return pl.DataFrame({"raw_response": [text]})

