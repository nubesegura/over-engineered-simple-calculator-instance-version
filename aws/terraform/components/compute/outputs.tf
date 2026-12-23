output "group_name" {
  description = "Auto Scaling group (pipeline refresh step and alarms)."
  value       = module.group.group_name
}

output "launch_template_id" {
  description = "Launch template of the desired configuration of a refresh."
  value       = module.group.launch_template_id
}

output "launch_template_latest_version" {
  description = "Version that the pipeline moves the group to."
  value       = module.group.launch_template_latest_version
}

output "session_document_name" {
  description = "Session Manager preferences document."
  value       = aws_ssm_document.session.name
}

output "api_log_group_name" {
  description = "API log group (alarms)."
  value       = aws_cloudwatch_log_group.this["api"].name
}
