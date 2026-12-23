variable "state_bucket" {
  description = "Bucket holding the 2-cluster state (the bucket in ../backend.hcl). The Makefile and CI pass it as TF_VAR_state_bucket."
  type        = string
}

variable "cluster_state_prefix" {
  description = "State prefix of the cluster's 2-cluster root module, gke-platform/<cluster key>/2-cluster. The Makefile passes it as TF_VAR_cluster_state_prefix."
  type        = string
}
