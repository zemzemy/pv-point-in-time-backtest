output "datasets" {
  value = sort([for d in google_bigquery_dataset.this : d.dataset_id])
}

output "table_count" {
  value = length(google_bigquery_table.this)
}

output "table_functions" {
  value = sort([for r in google_bigquery_routine.table_function : "${r.dataset_id}.${r.routine_id}"])
}

output "pipeline_service_account" {
  value = google_service_account.pipeline.email
}
