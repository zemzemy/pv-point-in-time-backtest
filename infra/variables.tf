variable "project_id" {
  description = "Google Cloud project that holds the warehouse."
  type        = string
}

variable "region" {
  description = "BigQuery location. Tokyo keeps the data next to the market it describes."
  type        = string
  default     = "asia-northeast1"
}

variable "sandbox" {
  description = <<-EOT
    True when the project has no billing account (BigQuery sandbox). The sandbox forces every
    table and partition to expire after 60 days, so in that mode the datasets declare the same
    60 days (otherwise every plan shows drift) and time partitioning is switched off: a
    partition expires 60 days after its own date, which would delete the history a backtest
    needs on the day it is loaded. With billing enabled set this to false: nothing expires
    except staging, and the large tables are partitioned.
  EOT
  type        = bool
  default     = false
}

variable "protect_raw_tables" {
  description = "Block `terraform destroy` on the append-only raw tables."
  type        = bool
  default     = true
}

variable "enable_budget_alert" {
  description = "Create a billing budget. Needs billing-account permissions, so it is off by default and `terraform plan` works without them."
  type        = bool
  default     = false
}

variable "billing_account_id" {
  description = "Billing account for the budget. Only read when enable_budget_alert is true."
  type        = string
  default     = ""
}

variable "monthly_budget_usd" {
  description = "Monthly budget that triggers alerts at 50%, 90% and 100%."
  type        = number
  default     = 5
}

variable "enable_github_oidc" {
  description = "Create a workload identity pool so GitHub Actions can run the pipeline with no stored key."
  type        = bool
  default     = false
}

variable "github_repository" {
  description = "owner/name of the only repository allowed to impersonate the pipeline service account."
  type        = string
  default     = ""
}
