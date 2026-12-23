output "kms_key_arn" {
  description = "Data key of the workload."
  value       = module.key.key_arn
}

output "history_table_name" {
  description = "History table name."
  value       = module.history_table.table_name
}

output "history_table_arn" {
  description = "History table ARN."
  value       = module.history_table.table_arn
}

output "event_bus_name" {
  description = "Event bus name."
  value       = module.bus.bus_name
}

output "event_bus_arn" {
  description = "Event bus ARN."
  value       = module.bus.bus_arn
}

output "history_queue_url" {
  description = "History queue URL."
  value       = module.history_queue.queue_url
}

output "history_queue_arn" {
  description = "History queue ARN."
  value       = module.history_queue.queue_arn
}

output "history_queue_name" {
  description = "History queue name (alarm dimension)."
  value       = module.history_queue.queue_name
}

output "history_dlq_name" {
  description = "History dead-letter queue name (alarm dimension)."
  value       = module.history_dlq.queue_name
}

output "events_dlq_name" {
  description = "Events dead-letter queue name (alarm dimension)."
  value       = module.events_dlq.queue_name
}

output "events_dlq_arn" {
  description = "Events dead-letter queue ARN (targets of the compute rules)."
  value       = module.events_dlq.queue_arn
}

output "alerts_topic_arn" {
  description = "Alerts topic ARN."
  value       = module.alerts.topic_arn
}
