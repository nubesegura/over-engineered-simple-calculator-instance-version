output "function_name" {
  description = "Name of the NAT switch function (invoked with on before anything that needs egress)."
  value       = module.function.function_name
}

output "dead_letter_queue_name" {
  description = "Name of the switch dead-letter queue (alarm dimension)."
  value       = module.dead_letter_queue.queue_name
}
