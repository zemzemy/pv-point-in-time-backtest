"""Two SQL engines behind one small interface.

The SQL in `sql/` is written once, in BigQuery dialect. BigQuery runs it as written. DuckDB runs
the sqlglot transpilation of the same text, which is what CI and `make demo` use so that the
project needs no cloud account to reproduce.

Neither engine exposes UPDATE or DELETE on raw tables. Raw tables only ever receive appends,
which is also all the BigQuery sandbox allows (it has no DML).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Mapping
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

import duckdb
import pandas as pd
import sqlglot
from sqlglot import exp

from pvpit.config import data_dir, repo_root

Param = str | int | float | date | datetime
Params = Mapping[str, Param]

DATASETS: tuple[str, ...] = ("raw", "staging", "ref", "core", "serving")
# Hard ceiling on what any single query may scan. The whole project is a few hundred MB, so a
# job that wants more than this is a bug, and it should fail rather than bill.
MAX_BYTES_BILLED = 2 * 10**9

# Plain WRITE_TRUNCATE replaces the table definition with the query's result schema, which drops
# column descriptions and REQUIRED modes and leaves Terraform with permanent drift (seen on the
# first BigQuery run of this project). WRITE_TRUNCATE_DATA replaces the rows and nothing else.
TRUNCATE_KEEPING_SCHEMA = "WRITE_TRUNCATE_DATA"

_DUCKDB_TYPES = {
    "STRING": "VARCHAR",
    "TIMESTAMP": "TIMESTAMPTZ",
    "FLOAT64": "DOUBLE",
    "INT64": "BIGINT",
    "DATE": "DATE",
    "BOOL": "BOOLEAN",
}


def sql_text(relative_path: str) -> str:
    return (repo_root() / relative_path).read_text(encoding="utf-8")


def table_schemas() -> dict[str, list[dict[str, str]]]:
    out: dict[str, list[dict[str, str]]] = {}
    for path in sorted((repo_root() / "schemas").glob("*.json")):
        out[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    return out


def routines() -> list[dict[str, Any]]:
    loaded: list[dict[str, Any]] = json.loads(sql_text("sql/tvf/routines.json"))
    return loaded


class Engine(Protocol):
    name: str

    def bootstrap(self) -> None: ...

    def query(self, sql: str, params: Params | None = None) -> pd.DataFrame: ...

    def append_rows(self, table: str, frame: pd.DataFrame) -> int: ...

    def replace_rows(self, table: str, frame: pd.DataFrame) -> int: ...

    def append_select(self, table: str, sql: str, params: Params | None = None) -> int: ...

    def replace_select(self, table: str, sql: str, params: Params | None = None) -> int: ...


@lru_cache(maxsize=256)
def to_duckdb(sql: str) -> str:
    statements = sqlglot.transpile(sql, read="bigquery", write="duckdb")
    if len(statements) != 1:
        raise ValueError(f"expected one statement, got {len(statements)}")
    return statements[0]


class DuckDBEngine:
    name = "duckdb"

    def __init__(self, path: str = ":memory:") -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.con = duckdb.connect(path)
        # BigQuery TIMESTAMP is a UTC instant. Pinning the session zone makes DuckDB's
        # TIMESTAMPTZ arithmetic and casts behave the same way.
        self.con.execute("SET TimeZone = 'UTC'")

    def bootstrap(self) -> None:
        for dataset in DATASETS:
            self.con.execute(f"CREATE SCHEMA IF NOT EXISTS {dataset}")
        for table, columns in table_schemas().items():
            ddl = ", ".join(
                f"{c['name']} {_DUCKDB_TYPES[c['type']]}{' NOT NULL' if c['mode'] == 'REQUIRED' else ''}"
                for c in columns
            )
            self.con.execute(f"CREATE TABLE IF NOT EXISTS {table} ({ddl})")
        for routine in routines():
            args = ", ".join(a["name"] for a in routine["arguments"])
            body = to_duckdb(sql_text(routine["file"]))
            self.con.execute(
                f"CREATE OR REPLACE MACRO {routine['dataset']}.{routine['name']}({args}) AS TABLE ({body})"
            )

    def _run(self, sql: str, params: Params | None) -> duckdb.DuckDBPyConnection:
        translated = to_duckdb(sql)
        used = set(re.findall(r"\$(\w+)", translated))
        bound = {k: v for k, v in (params or {}).items() if k in used}
        return self.con.execute(translated, bound) if bound else self.con.execute(translated)

    def query(self, sql: str, params: Params | None = None) -> pd.DataFrame:
        return self._run(sql, params).df()

    def _count(self, table: str) -> int:
        row = self.con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        return int(row[0]) if row else 0

    def append_rows(self, table: str, frame: pd.DataFrame) -> int:
        if frame.empty:
            return 0
        self.con.register("_frame", frame)
        try:
            self.con.execute(f"INSERT INTO {table} BY NAME SELECT * FROM _frame")
        finally:
            self.con.unregister("_frame")
        return len(frame)

    def replace_rows(self, table: str, frame: pd.DataFrame) -> int:
        self.con.execute(f"DELETE FROM {table}")
        return self.append_rows(table, frame)

    def append_select(self, table: str, sql: str, params: Params | None = None) -> int:
        before = self._count(table)
        translated = to_duckdb(sql)
        used = set(re.findall(r"\$(\w+)", translated))
        bound = {k: v for k, v in (params or {}).items() if k in used}
        statement = f"INSERT INTO {table} BY NAME {translated}"
        if bound:
            self.con.execute(statement, bound)
        else:
            self.con.execute(statement)
        return self._count(table) - before

    def replace_select(self, table: str, sql: str, params: Params | None = None) -> int:
        self.con.execute("BEGIN")
        try:
            self.con.execute(f"DELETE FROM {table}")
            written = self.append_select(table, sql, params)
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise
        return written


def _bq_param_type(value: Param) -> str:
    if isinstance(value, datetime):
        return "TIMESTAMP"
    if isinstance(value, date):
        return "DATE"
    if isinstance(value, bool):
        return "BOOL"
    if isinstance(value, int):
        return "INT64"
    if isinstance(value, float):
        return "FLOAT64"
    return "STRING"


class BigQueryEngine:
    """Runs the SQL files as written. Every job carries maximum_bytes_billed.

    `dataset_prefix` exists for integration tests only: it lets a test build throwaway copies
    of the datasets (t1234_raw, ...) in the same project without touching the real ones.
    """

    name = "bigquery"

    def __init__(self, project: str, location: str = "asia-northeast1", dataset_prefix: str = "") -> None:
        from google.cloud import bigquery

        # Any: the google client is an optional extra, absent where only DuckDB runs (CI).
        self._bq: Any = bigquery
        self.project = project
        self.location = location
        self.prefix = dataset_prefix
        self.client = bigquery.Client(project=project, location=location, credentials=_credentials())
        self.query_jobs = 0
        self.bytes_processed = 0
        self.bytes_billed = 0

    def _dataset(self, dataset: str) -> str:
        return f"{self.prefix}{dataset}"

    def _table_id(self, table: str) -> str:
        dataset, name = table.split(".")
        return f"{self.project}.{self._dataset(dataset)}.{name}"

    def _rewrite(self, sql: str) -> str:
        if not self.prefix:
            return sql
        tree = sqlglot.parse_one(sql, read="bigquery")
        for node in tree.find_all(exp.Table):
            if node.db in DATASETS:
                node.set("db", exp.to_identifier(self._dataset(node.db)))
        for call in tree.find_all(exp.Dot):
            # Table function calls parse as <dataset>.<function>(...), not as exp.Table.
            if isinstance(call.this, exp.Identifier) and call.this.name in DATASETS:
                call.set("this", exp.to_identifier(self._dataset(call.this.name)))
        return tree.sql(dialect="bigquery")

    def _job_config(self, params: Params | None, **kwargs: Any) -> Any:
        query_parameters = [
            self._bq.ScalarQueryParameter(name, _bq_param_type(value), value) for name, value in (params or {}).items()
        ]
        return self._bq.QueryJobConfig(
            maximum_bytes_billed=MAX_BYTES_BILLED, query_parameters=query_parameters, **kwargs
        )

    def _schema(self, table: str) -> list[Any]:
        return [
            self._bq.SchemaField(c["name"], c["type"], mode=c["mode"], description=c.get("description"))
            for c in table_schemas()[table]
        ]

    def bootstrap(self) -> None:
        """Throwaway test datasets are created here. The real ones belong to Terraform, which
        builds them from the same schema and SQL files; for those this only checks they exist."""
        if not self.prefix:
            missing = [d for d in DATASETS if not self._dataset_exists(d)]
            if missing:
                raise RuntimeError(f"datasets {missing} not found in {self.project}: run `terraform apply` in infra/")
            return
        for dataset in DATASETS:
            ref = self._bq.Dataset(f"{self.project}.{self._dataset(dataset)}")
            ref.location = self.location
            self.client.create_dataset(ref, exists_ok=True)
        for table in table_schemas():
            self.client.create_table(self._bq.Table(self._table_id(table), schema=self._schema(table)), exists_ok=True)
        for routine in routines():
            args = ", ".join(f"{a['name']} {a['type']}" for a in routine["arguments"])
            body = self._rewrite(sql_text(routine["file"]))
            name = f"`{self.project}.{self._dataset(routine['dataset'])}.{routine['name']}`"
            ddl = f"CREATE OR REPLACE TABLE FUNCTION {name}({args}) AS (\n{body}\n)"
            self.client.query(ddl, job_config=self._job_config(None)).result()

    def _dataset_exists(self, dataset: str) -> bool:
        from google.api_core.exceptions import NotFound

        try:
            self.client.get_dataset(f"{self.project}.{self._dataset(dataset)}")
        except NotFound:
            return False
        return True

    def drop_prefixed_datasets(self) -> None:
        if not self.prefix:
            raise RuntimeError("refusing to drop datasets without a test prefix")
        for dataset in DATASETS:
            self.client.delete_dataset(
                f"{self.project}.{self._dataset(dataset)}", delete_contents=True, not_found_ok=True
            )

    def _account(self, job: Any) -> None:
        self.query_jobs += 1
        self.bytes_processed += int(job.total_bytes_processed or 0)
        self.bytes_billed += int(job.total_bytes_billed or 0)

    def usage(self) -> dict[str, int]:
        """What this process has asked BigQuery to scan so far: the basis of the cost claim."""
        return {
            "query_jobs": self.query_jobs,
            "bytes_processed": self.bytes_processed,
            "bytes_billed": self.bytes_billed,
            "max_bytes_billed_per_job": MAX_BYTES_BILLED,
        }

    def query(self, sql: str, params: Params | None = None) -> pd.DataFrame:
        job = self.client.query(self._rewrite(sql), job_config=self._job_config(params))
        frame: pd.DataFrame = job.result().to_dataframe(create_bqstorage_client=False)
        self._account(job)
        return frame

    def _load(self, table: str, frame: pd.DataFrame, disposition: str) -> int:
        config = self._bq.LoadJobConfig(schema=self._schema(table), write_disposition=disposition)
        columns = [c["name"] for c in table_schemas()[table]]
        present = frame.reindex(columns=columns)
        self.client.load_table_from_dataframe(present, self._table_id(table), job_config=config).result()
        return len(frame)

    def append_rows(self, table: str, frame: pd.DataFrame) -> int:
        return 0 if frame.empty else self._load(table, frame, "WRITE_APPEND")

    def replace_rows(self, table: str, frame: pd.DataFrame) -> int:
        return self._load(table, frame, TRUNCATE_KEEPING_SCHEMA)

    def _write_select(self, table: str, sql: str, params: Params | None, disposition: str) -> int:
        # A destination table with a write disposition instead of INSERT ... SELECT: it works in
        # the sandbox, and an append job cannot touch existing rows even by mistake.
        config = self._job_config(params, destination=self._table_id(table), write_disposition=disposition)
        job = self.client.query(self._rewrite(sql), job_config=config)
        job.result()
        self._account(job)
        destination = self.client.get_table(self._table_id(table))
        return int(destination.num_rows or 0)

    def append_select(self, table: str, sql: str, params: Params | None = None) -> int:
        before = int(self.client.get_table(self._table_id(table)).num_rows or 0)
        return self._write_select(table, sql, params, "WRITE_APPEND") - before

    def replace_select(self, table: str, sql: str, params: Params | None = None) -> int:
        return self._write_select(table, sql, params, TRUNCATE_KEEPING_SCHEMA)


def _credentials() -> Any:
    """Application Default Credentials in CI and production (keyless OIDC). On a laptop that
    also holds other Google logins, a named gcloud configuration keeps this project's identity
    separate without touching the machine-wide default credentials."""
    configuration = os.environ.get("PVPIT_GCLOUD_CONFIGURATION")
    if not configuration:
        return None
    from google.oauth2 import credentials as google_credentials

    credentials_module: Any = google_credentials

    executable = "gcloud.cmd" if os.name == "nt" else "gcloud"
    token = subprocess.run(
        [executable, "auth", "print-access-token", f"--configuration={configuration}"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return credentials_module.Credentials(token=token)


def load_dotenv() -> None:
    path = repo_root() / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())


def duckdb_path() -> str:
    return os.environ.get("PVPIT_DUCKDB_PATH", str(data_dir() / "pvpit.duckdb"))


def make_engine(kind: str | None = None) -> Engine:
    load_dotenv()
    kind = kind or os.environ.get("PVPIT_ENGINE", "duckdb")
    if kind == "duckdb":
        return DuckDBEngine(duckdb_path())
    if kind == "bigquery":
        return BigQueryEngine(os.environ["PVPIT_BQ_PROJECT"])
    raise ValueError(f"unknown engine {kind!r}")
