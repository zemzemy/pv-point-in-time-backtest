# Airflow orchestrates; the pipeline lives in its own virtualenv so its dependencies
# (pandas, LightGBM, DuckDB) are never resolved against Airflow's.
FROM ghcr.io/astral-sh/uv:0.13.14 AS uv

FROM apache/airflow:3.4.1-python3.12

USER root
# libgomp1: LightGBM's OpenMP runtime, absent from the slim base image.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /opt/pvpit/app /opt/pvpit/data \
    && chown -R airflow:0 /opt/pvpit
COPY --from=uv /uv /usr/local/bin/uv

USER airflow
WORKDIR /opt/pvpit/app
COPY --chown=airflow:0 pyproject.toml uv.lock README.md ./
COPY --chown=airflow:0 src ./src
COPY --chown=airflow:0 sql ./sql
COPY --chown=airflow:0 schemas ./schemas
# --frozen: install exactly what uv.lock says, or fail. --no-dev: no linters in the image.
# The mlflow extra is the client only; the tracking server is its own container.
RUN UV_PROJECT_ENVIRONMENT=/opt/pvpit/venv uv sync --frozen --no-dev --no-editable --extra mlflow --python "$(command -v python)"

ENV PVPIT_BIN=/opt/pvpit/venv/bin/pvpit \
    PVPIT_HOME=/opt/pvpit/app \
    PVPIT_DATA_DIR=/opt/pvpit/data \
    PVPIT_ENGINE=duckdb
COPY --chown=airflow:0 dags /opt/airflow/dags
COPY --chown=airflow:0 docker/dag_smoke_test.sh docker/shadow_smoke_test.sh /opt/pvpit/
WORKDIR /opt/airflow
