output "cloud_run_service_url" {
  description = "HTTPS endpoint of the deployed NovaCart Order Ops ADK Agent on Cloud Run."
  value       = google_cloud_run_v2_service.order_ops_agent.uri
}

output "runtime_service_account_email" {
  description = "Least-privilege runtime Service Account email."
  value       = google_service_account.agent_runtime.email
}

output "artifact_registry_repo" {
  description = "Artifact Registry Docker repository ID."
  value       = google_artifact_registry_repository.agent_images.id
}

output "secret_manager_secret_ids" {
  description = "Secret Manager resource identifiers managed by Terraform."
  value = {
    gemini_api_key = google_secret_manager_secret.gemini_api_key.id
    session_db_url = google_secret_manager_secret.session_db_url.id
  }
}

output "cloud_sql_connection_name" {
  description = "Cloud SQL PostgreSQL connection name for ADK DatabaseSessionService."
  value       = var.enable_cloud_sql ? google_sql_database_instance.session_store[0].connection_name : null
}
