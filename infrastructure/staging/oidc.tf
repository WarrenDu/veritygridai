# Requires an independently reviewed GitHub OIDC provider, protected environment
# and a fixed SSM document that accepts only a reviewed immutable revision.
resource "aws_iam_role" "release" {
  count = var.config.enable_github_oidc ? 1 : 0
  name  = "veritygrid-staging-release"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = "sts:AssumeRoleWithWebIdentity"
      Principal = {
        Federated = "arn:aws:iam::${var.config.account_id}:oidc-provider/token.actions.githubusercontent.com"
      }
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:sub" = "repo:WarrenDu/veritygridai:environment:aws-staging"
        }
      }
    }]
  })
}

resource "aws_iam_role_policy" "release" {
  count = var.config.enable_github_oidc ? 1 : 0
  role  = aws_iam_role.release[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = "ssm:SendCommand"
        Resource = [
          "arn:aws:ssm:us-east-1:${var.config.account_id}:document/VerityGridStagingRelease",
          aws_instance.host.arn
        ]
      },
      { Effect = "Allow", Action = "ssm:GetCommandInvocation", Resource = "*" }
    ]
  })
}
