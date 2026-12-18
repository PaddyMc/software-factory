variable "name" {
  description = "Name of the server, deploy key and firewall"
  type        = string
}

variable "server_type" {
  description = "Hetzner server type"
  type        = string
}

variable "location" {
  description = "Hetzner location"
  type        = string
}

variable "image" {
  description = "Server image"
  type        = string
}

variable "ssh_public_key" {
  description = "Public key authorized for the factory user"
  type        = string
}

variable "ssh_from" {
  description = "Networks allowed to connect to SSH"
  type        = list(string)
}
