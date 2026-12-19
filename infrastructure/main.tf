terraform {
  required_version = ">= 1.10, < 2.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

variable "staging" {
  description = "Leave null for zero resources. Requires separate cost approval and a reviewed, prebuilt host image."
  type = object({
    account_id         = string
    ami_id             = string
    availability_zone  = string
    enable_ecr         = optional(bool, false)
    enable_github_oidc = optional(bool, false)
  })
  default = null
  validation {
    condition = var.staging == null ? true : (
      can(regex("^[0-9]{12}$", var.staging.account_id)) &&
      can(regex("^ami-[0-9a-f]{17}$", var.staging.ami_id)) &&
      can(regex("^us-east-1[a-z]$", var.staging.availability_zone))
    )
    error_message = "Supply a reviewed AMI, target account ID and us-east-1 availability zone."
  }
}

provider "aws" {
  region              = "us-east-1"
  allowed_account_ids = var.staging == null ? null : [var.staging.account_id]
  default_tags {
    tags = { Project = "VerityGrid", Environment = "staging" }
  }
}

module "staging" {
  source = "./staging"
  count  = var.staging == null ? 0 : 1
  config = var.staging
}
