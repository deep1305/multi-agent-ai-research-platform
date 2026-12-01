output "alb_dns" {
  description = "DNS name of the Application Load Balancer"
  value       = aws_lb.main.dns_name
}

output "app_ecr_url" {
  description = "ECR repository URL for the app"
  value       = aws_ecr_repository.app.repository_url
}

output "pyrit_ecr_url" {
  description = "ECR repository URL for PyRIT"
  value       = aws_ecr_repository.pyrit.repository_url
}

output "tensorzero_ecr_url" {
  description = "ECR repository URL for TensorZero"
  value       = aws_ecr_repository.tensorzero.repository_url
}

output "redis_endpoint" {
  description = "Redis endpoint address"
  value       = aws_elasticache_cluster.redis.cache_nodes[0].address
}

output "db_endpoint" {
  description = "PostgreSQL database endpoint"
  value       = aws_db_instance.postgres.endpoint
  sensitive   = true
}