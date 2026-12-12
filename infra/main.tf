# One source of truth, shared with the local engine:
#   schemas/*.json         -> tables (the same files create the DuckDB tables)
#   sql/tvf/routines.json  -> table functions (the same SQL text becomes DuckDB macros)

locals {
  datasets = {
    raw     = "Append-only archive of forecasts and actuals, with availability timestamps."
    staging = "Scratch tables for one load. Truncated on every run."
    ref     = "Reference data generated from code: locations, bounds, clocks, capacity."
    core    = "Validated rows and the as-of table functions. The only layer features read."
    serving = "Predictions, append-only, keyed by run."
  }

  schema_dir = "${path.module}/../schemas"
  tables = {
    for file in fileset(local.schema_dir, "*.json") :
    trimsuffix(file, ".json") => {
      dataset = split(".", trimsuffix(file, ".json"))[0]
      name    = split(".", trimsuffix(file, ".json"))[1]
      schema  = file("${local.schema_dir}/${file}")
    }
  }

  # Clustering matches how the as-of join looks rows up: by the time a row is valid for.
  clustering = {
    "raw.nwp_forecast"   = ["issue_time", "location_id", "variable"]
    "raw.area_actual"    = ["slot_start"]
    "raw.rejects"        = ["batch_id"]
    "core.nwp_forecast"  = ["valid_time", "location_id", "variable"]
    "core.area_actual"   = ["slot_start"]
    "serving.prediction" = ["run_id", "slot_start"]
  }

  partitioning = {
    "raw.nwp_forecast"   = { field = "issue_time", type = "DAY" }
    "raw.area_actual"    = { field = "slot_start", type = "MONTH" }
    "core.nwp_forecast"  = { field = "valid_time", type = "DAY" }
    "core.area_actual"   = { field = "slot_start", type = "MONTH" }
    "serving.prediction" = { field = "slot_start", type = "DAY" }
  }

  staging_ttl_ms = 7 * 24 * 60 * 60 * 1000
  sandbox_ttl_ms = 60 * 24 * 60 * 60 * 1000

  # The SQL files name tables as dataset.table, which is what a query job resolves against its
  # own project. A function created through the API has no "own project", so BigQuery demands
  # project-qualified names there. They are qualified here, at deploy time, so the SQL text
  # stays identical for BigQuery jobs, for DuckDB and for tests.
  dataset_reference = "/\\b(${join("|", keys(local.datasets))})\\.([a-z_]+)\\b/"

  routines = { for r in jsondecode(file("${path.module}/../sql/tvf/routines.json")) : "${r.dataset}.${r.name}" => r }
}

resource "google_bigquery_dataset" "this" {
  for_each = local.datasets

  dataset_id  = each.key
  description = each.value
  location    = var.region

  # Staging is disposable by definition; nothing else may expire on its own, except in the
  # sandbox, where Google sets 60 days whatever is asked for.
  default_table_expiration_ms     = each.key == "staging" ? local.staging_ttl_ms : (var.sandbox ? local.sandbox_ttl_ms : null)
  default_partition_expiration_ms = var.sandbox ? local.sandbox_ttl_ms : null

  labels = {
    project = "pv-point-in-time-backtest"
    layer   = each.key
  }
}

resource "google_bigquery_table" "this" {
  for_each = local.tables

  dataset_id          = google_bigquery_dataset.this[each.value.dataset].dataset_id
  table_id            = each.value.name
  schema              = each.value.schema
  clustering          = lookup(local.clustering, each.key, null)
  deletion_protection = each.value.dataset == "raw" ? var.protect_raw_tables : false

  dynamic "time_partitioning" {
    for_each = !var.sandbox && contains(keys(local.partitioning), each.key) ? [local.partitioning[each.key]] : []
    content {
      field = time_partitioning.value.field
      type  = time_partitioning.value.type
    }
  }
}

resource "google_bigquery_routine" "table_function" {
  for_each = local.routines

  dataset_id   = google_bigquery_dataset.this[each.value.dataset].dataset_id
  routine_id   = each.value.name
  routine_type = "TABLE_VALUED_FUNCTION"
  language     = "SQL"
  description  = each.value.description
  definition_body = replace(
    file("${path.module}/../${each.value.file}"),
    local.dataset_reference,
    "`${var.project_id}.$1.$2`"
  )

  dynamic "arguments" {
    for_each = each.value.arguments
    content {
      name      = arguments.value.name
      data_type = jsonencode({ typeKind = arguments.value.type })
    }
  }

  # BigQuery resolves the tables a function reads when the function is created.
  depends_on = [google_bigquery_table.this]
}

# The identity the pipeline runs as: it can run jobs and write these five datasets, and
# nothing else in the project.
resource "google_service_account" "pipeline" {
  account_id   = "pv-pit-pipeline"
  display_name = "PV point-in-time pipeline"
}

resource "google_project_iam_member" "pipeline_job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = google_service_account.pipeline.member
}

resource "google_bigquery_dataset_iam_member" "pipeline_editor" {
  for_each = local.datasets

  dataset_id = google_bigquery_dataset.this[each.key].dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = google_service_account.pipeline.member
}
