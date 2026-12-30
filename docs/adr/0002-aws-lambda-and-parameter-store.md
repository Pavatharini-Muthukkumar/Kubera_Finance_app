# 2. Pipeline on AWS Lambda, secrets in AWS Parameter Store

Date: 2026-12-29
Status: accepted

## Context

The pipeline runs once a day and after each statement upload: fetch statement emails and open banking data,
parse, categorise, save. It needs about 10 secrets: two Enable Banking keys and their bank sessions, a Gmail
token, AI keys, PDF passwords and a database key. Target running cost is 0 EUR a month, and no laptop should
need to stay on. Data should stay in the EU.

## Decision

- Run the pipeline as an AWS Lambda function in eu-central-1 (Frankfurt), started by a daily schedule and by
  new uploads.
- The same Lambda serves the small bank sign-in page (the redirect address Enable Banking requires) and the
  one-page privacy note, through a Lambda function URL.
- Keep every secret in AWS Systems Manager Parameter Store as a SecureString (encrypted with AWS KMS), under
  `/kubera/`. Only the pipeline's IAM role may read that path.
- Define all AWS resources as code (AWS CDK in Python), so the setup can be rebuilt with one command.

## Alternatives considered

- **A `.env` file on a laptop:** plain text, copied into backups, no usage log, and the laptop must stay on.
- **AWS Secrets Manager:** same protection, but it charges per secret per month; standard Parameter Store
  parameters are free.
- **An always-on small server:** costs money or needs a free tier that can end; the job runs a few minutes a day.

## Consequences

- Within the free limits (1 million Lambda requests a month, standard parameters free, 20,000 free KMS requests
  a month) the expected use costs nothing. A 1 USD budget alert warns if anything ever does.
- Every read of a secret is recorded in CloudTrail.
- The weak point moves to the AWS login itself: two-factor login on the AWS account, root account used for
  setup only.
- Secrets never appear in the repository; CI runs a secret scan on every push.
