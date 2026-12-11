terraform {
  required_version = ">= 1.10.0"

  backend "s3" {}

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = merge(
      {
        Project   = "trip-animator"
        Component = "remote-render-worker"
        ManagedBy = "terraform"
      },
      var.tags,
    )
  }
}
