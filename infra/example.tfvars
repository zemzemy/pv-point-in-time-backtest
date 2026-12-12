# Copy to terraform.tfvars (ignored by git) and fill in.
project_id = "your-gcp-project-id"

# No billing account on the project (BigQuery sandbox)? Then true. See variables.tf.
sandbox             = true
enable_budget_alert = false
enable_github_oidc  = false
