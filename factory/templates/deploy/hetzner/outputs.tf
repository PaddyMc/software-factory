output "ipv4" {
  value = hcloud_server.deploy.ipv4_address
}

output "ipv6" {
  value = hcloud_server.deploy.ipv6_address
}
