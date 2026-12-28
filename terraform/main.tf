# =============================================================================
# NovaCart Order & Refund Operations Agent - Google Cloud Infrastructure as Code
# =============================================================================
# Provisions:
# 1. Required GCP APIs (Vertex AI, Cloud Run, Secret Manager, Cloud DLP, Cloud Trace, Cloud SQL)
# 2. Least-privilege runtime Service Account & IAM role bindings
# 3. Artifact Registry repository for container images
# 4. Secret Manager secrets for API keys & DB connection strings (zero hardcoded secrets)
# 5. Optional Cloud SQL PostgreSQL database for ADK DatabaseSessionService persistence
# 6. Cloud Run v2 service with Secret Manager env injection and OpenTelemetry Cloud Trace

locals {
  required_apis = toset([
    "aiplatform.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudtrace.googleapis.com",
    "dlp.googleapis.com",
    "logging.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "sqladmin.googleapis.com",
  ])

  runtime_sa_roles = toset([
    "roles/aiplatform.user",
    "roles/cloudtrace.agent",
    "roles/dlp.user",
    "roles/logging.logWriter",
    "roles/secretmanager.secretAccessor",
    "roles/cloudsql.client",
  ])
}

resource "google_project_service" "enabled_apis" {
  for_each           = local.required_apis
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

resource "google_service_account" "agent_runtime" {
  account_id   = "${var.service_name}-sa"
  display_name = "NovaCart Order Ops Agent Runtime (${var.environment})"
  description  = "Least-privilege runtime identity for the NovaCart ADK multi-agent service."
}

resource "google_project_iam_member" "agent_runtime_roles" {
  for_each = local.runtime_sa_roles
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.agent_runtime.email}"
}

resource "google_artifact_registry_repository" "agent_images" {
  location      = var.region
  repository_id = "novacart-agents"
  description   = "Container images for NovaCart Order & Refund Operations ADK Agent."
  format        = "DOCKER"

  depends_on = [google_project_service.enabled_apis]
}

resource "google_secret_manager_secret" "gemini_api_key" {
  secret_id = "novacart-gemini-api-key"

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_secret_manager_secret" "session_db_url" {
  secret_id = "novacart-session-db-url"

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_sql_database_instance" "session_store" {
  count            = var.enable_cloud_sql ? 1 : 0
  name             = "${var.service_name}-sessions-${var.environment}"
  database_version = "POSTGRES_16"
  region           = var.region

  settings {
    tier              = "db-f1-micro"
    availability_type = "ZONAL"

    backup_configuration {
      enabled = true
    }

    ip_configuration {
      ipv4_enabled = true
    }
  }

  deletion_protection = false
  depends_on          = [google_project_service.enabled_apis]
}

resource "google_sql_database" "adk_sessions" {
  count    = var.enable_cloud_sql ? 1 : 0
  name     = "adk_sessions"
  instance = google_sql_database_instance.session_store[0].name
}

resource "google_cloud_run_v2_service" "order_ops_agent" {
  name     = var.service_name
  location = var.region
  ingress  = "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER"

  template {
    service_account = google_service_account.agent_runtime.email

    scaling {
      min_instance_count = 0
      max_instance_count = 5
    }

    containers {
      image = var.container_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "2"
          memory = "2Gi"
        }
      }

      env {
        name  = "APP_ENV"
        value = var.environment
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GOOGLE_CLOUD_LOCATION"
        value = var.region
      }
      env {
        name  = "GOOGLE_GENAI_USE_VERTEXAI"
        value = "TRUE"
      }
      env {
        name  = "MODEL_FAST"
        value = var.model_fast
      }
      env {
        name  = "MODEL_REASONING"
        value = var.model_reasoning
      }
      env {
        name  = "HITL_REFUND_THRESHOLD_USD"
        value = tostring(var.hitl_refund_threshold_usd)
      }
      env {
        name  = "SECRET_MANAGER_ENABLED"
        value = "true"
      }
      env {
        name  = "OTEL_EXPORTER"
        value = "cloud_trace"
      }
      env {
        name  = "ENABLE_CLOUD_DLP"
        value = "true"
      }
      env {
        name  = "SESSION_BACKEND"
        value = var.enable_cloud_sql ? "postgres" : "sqlite"
      }

      # Secure Secret Manager injection (no plaintext credentials in TF state or env)
      env {
        name = "SESSION_DB_URL"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.session_db_url.secret_id
            version = "latest"
          }
        }
      }
    }
  }

  depends_on = [
    google_project_service.enabled_apis,
    google_project_iam_member.agent_runtime_roles,
  ]
}
