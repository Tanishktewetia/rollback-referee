# Checkout traffic as a log-based metric, the 5xx alert, and the path from the alert to
# the API: Monitoring -> Pub/Sub topic -> push subscription (OIDC) -> /internal/alerts/pubsub.

resource "google_logging_metric" "checkout_requests" {
  name   = "checkout_requests"
  filter = <<-EOT
    resource.type="cloud_run_revision"
    AND resource.labels.service_name="${google_cloud_run_v2_service.checkout.name}"
    AND jsonPayload.message="checkout_request"
  EOT
  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
    unit        = "1"
    labels {
      key        = "status_class"
      value_type = "STRING"
    }
    labels {
      key        = "revision"
      value_type = "STRING"
    }
  }
  label_extractors = {
    status_class = "EXTRACT(jsonPayload.status_class)"
    revision     = "EXTRACT(jsonPayload.revision)"
  }
}

resource "google_pubsub_topic" "alerts" {
  name       = "rr-alerts"
  depends_on = [google_project_service.apis]
}

resource "google_pubsub_topic" "alerts_dlq" {
  name = "rr-alerts-dlq"
}

resource "google_pubsub_subscription" "alerts_push" {
  name                       = "rr-alerts-push"
  topic                      = google_pubsub_topic.alerts.id
  ack_deadline_seconds       = 60
  message_retention_duration = "86400s"
  push_config {
    push_endpoint = "${local.url["rr-api"]}/internal/alerts/pubsub"
    oidc_token {
      service_account_email = google_service_account.invoker.email
      audience              = local.url["rr-api"]
    }
  }
  retry_policy {
    minimum_backoff = "5s"
    maximum_backoff = "300s"
  }
  dead_letter_policy {
    dead_letter_topic     = google_pubsub_topic.alerts_dlq.id
    max_delivery_attempts = 10
  }
}

resource "google_pubsub_subscription" "alerts_dlq_hold" {
  name                       = "rr-alerts-dlq-hold"
  topic                      = google_pubsub_topic.alerts_dlq.id
  message_retention_duration = "604800s"
}

resource "google_monitoring_notification_channel" "alerts" {
  display_name = "Rollback Referee"
  type         = "pubsub"
  labels = {
    topic = google_pubsub_topic.alerts.id
  }
}

resource "google_monitoring_alert_policy" "checkout_5xx" {
  display_name = "checkout 5xx ratio"
  combiner     = "OR"
  severity     = "CRITICAL"
  user_labels  = { symptom = "5xx_spike" }

  conditions {
    display_name = "checkout 5xx ratio above 2% for 2 minutes"
    condition_threshold {
      filter = join(" AND ", [
        "metric.type=\"logging.googleapis.com/user/${google_logging_metric.checkout_requests.name}\"",
        "resource.type=\"cloud_run_revision\"",
        "metric.labels.status_class=\"5xx\"",
      ])
      denominator_filter = join(" AND ", [
        "metric.type=\"logging.googleapis.com/user/${google_logging_metric.checkout_requests.name}\"",
        "resource.type=\"cloud_run_revision\"",
      ])
      aggregations {
        alignment_period     = "60s"
        per_series_aligner   = "ALIGN_DELTA"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.labels.service_name", "resource.labels.location"]
      }
      denominator_aggregations {
        alignment_period     = "60s"
        per_series_aligner   = "ALIGN_DELTA"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.labels.service_name", "resource.labels.location"]
      }
      comparison      = "COMPARISON_GT"
      threshold_value = 0.02
      duration        = "120s"
      trigger {
        count = 1
      }
    }
  }

  alert_strategy {
    auto_close           = "1800s"
    notification_prompts = ["OPENED", "CLOSED"]
  }
  notification_channels = [google_monitoring_notification_channel.alerts.id]
}

# Alerts about the referee itself go to a person. Routing them through the Pub/Sub channel
# above would hand them to the same intake that is failing.
resource "google_monitoring_notification_channel" "oncall" {
  count        = var.oncall_email == "" ? 0 : 1
  display_name = "Rollback Referee on-call"
  type         = "email"
  labels = {
    email_address = var.oncall_email
  }
}

# An alert that dead-letters is an incident nobody investigates. Replay: see infra/README.md.
resource "google_monitoring_alert_policy" "alerts_dead_lettered" {
  display_name = "rollback referee: alerts dead-lettered"
  combiner     = "OR"
  conditions {
    display_name = "messages held in rr-alerts-dlq-hold"
    condition_threshold {
      filter = join(" AND ", [
        "resource.type = \"pubsub_subscription\"",
        "resource.labels.subscription_id = \"${google_pubsub_subscription.alerts_dlq_hold.name}\"",
        "metric.type = \"pubsub.googleapis.com/subscription/num_undelivered_messages\"",
      ])
      comparison      = "COMPARISON_GT"
      threshold_value = 0
      duration        = "60s"
      aggregations {
        alignment_period   = "60s"
        per_series_aligner = "ALIGN_MAX"
      }
    }
  }
  notification_channels = google_monitoring_notification_channel.oncall[*].id
}
