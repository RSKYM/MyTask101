variable "project_id" {
  description = "Google Cloud project ID for deploying NovaCart Order Ops Agent."
  type        = string
}

variable "region" {
  description = "Primary Google Cloud region (e.g., us-central1)."
  type        = string
  default     = "us-central1"
}

variable "environment" {
  description = "Deployment environment label (dev, staging, prod)."
  type        = string
  default     = "dev"
}

variable "service_name" {
  description = "Cloud Run service name for the ADK agent API."
  type        = string
  default     = "novacart-order-ops-agent"
}

variable "container_image" {
  description = "Artifact Registry container image URI built from the root Dockerfile."
  type        = string
  default     = "us-central1-docker.pkg.dev/example-project/novacart-agents/order-ops-agent:latest"
}

variable "model_fast" {
  description = "Gemini Flash model ID for fast triage, lookup, and compaction tasks."
  type        = string
  default     = "gemini-2.5-flash"
}

variable "model_reasoning" {
  description = "Gemini Pro model ID for policy reasoning, financial execution, and self-eval."
  type        = string
  default     = "gemini-2.5-pro"
}

variable "hitl_refund_threshold_usd" {
  description = "USD refund threshold triggering mandatory Human-in-the-Loop confirmation."
  type        = number
  default     = 100
}

variable "enable_cloud_sql" {
  description = "Whether to provision a managed Cloud SQL PostgreSQL instance for persistent sessions."
  type        = bool
  default     = true
}
