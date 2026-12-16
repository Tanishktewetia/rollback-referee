variable "project_id" {
  type        = string
  description = "The staging project. Everything lives in this one project."
}

variable "region" {
  type    = string
  default = "us-central1"
}

variable "image_tag" {
  type        = string
  description = "Image tag for api, worker, executor (CI passes the commit SHA)."
  default     = "latest"
}

variable "github_repository" {
  type        = string
  description = "owner/name allowed to deploy through Workload Identity Federation."
  default     = "Tanishktewetia/rollback-referee"
}

variable "billing_account" {
  type        = string
  description = "Billing account ID for the budget alert; empty to skip the budget."
  default     = ""
}

variable "monthly_budget" {
  type        = number
  description = "Monthly budget alert amount, in budget_currency."
  default     = 25
}

variable "budget_currency" {
  type        = string
  description = "The billing account's currency (gcloud billing accounts describe <id> --format='value(currencyCode)'); Google rejects any other."
  default     = "USD"
  validation {
    condition     = can(regex("^[A-Z]{3}$", var.budget_currency))
    error_message = "budget_currency is an ISO 4217 code such as USD or INR."
  }
}

variable "model" {
  type        = string
  description = "Investigator backend: azure_openai (key in Secret Manager) or gemini (Vertex)."
  default     = "azure_openai"
}

variable "azure_openai_base_url" {
  type    = string
  default = ""
}

variable "supabase_jwks_url" {
  type        = string
  description = "https://<ref>.supabase.co/auth/v1/.well-known/jwks.json"
  validation {
    condition     = can(regex("^https://[^/ ]+/.+", var.supabase_jwks_url))
    error_message = "Set the HTTPS JWKS URL for the staging Supabase project."
  }
}

variable "db_connection_budget" {
  type        = number
  description = "Most connections the referee may hold at once: the database limit minus headroom for migrations and admin"
  default     = 50
}

variable "dashboard_origin" {
  type        = string
  description = "An extra origin allowed by CORS, e.g. a custom domain. The rr-dashboard URL is always allowed."
  default     = ""
}

variable "probe_schedule" {
  type        = string
  description = "How often the business probe runs (it is what verification waits for)."
  default     = "* * * * *"
}

variable "oncall_email" {
  type        = string
  description = "Email for alerts about the referee itself (dead-lettered alerts); empty to skip the channel."
  default     = ""
}
