# Phase 9 · AWS deployment foundations

**Current AWS spend for this work is $0.** Everything below the local validation section is a future design. No AWS account is necessary to develop, test or review this repository. Do not create an account, upgrade a plan, start hosted jobs, run Terraform plans or change infrastructure under the current budget.

## Run the complete application locally

Use an existing computer with Docker Engine and Compose v2 (tested with 2.40). Allow network access to download public packages and images. No AWS services, hosted runner or payment credentials are needed. Only use equipment and connectivity already available at no additional cost.

From the repository root, in Bash or Ubuntu WSL, create separate temporary operator credentials without putting token values in shell history. Disable shell tracing. Store the values in a local password manager if you need to enter them in the dashboard. Existing tokens of at least 32 characters can be supplied through your secret manager instead.

```bash
set +x
export VERITYGRID_DEMO_ADMIN_TOKEN="$(openssl rand -hex 32)"
export VERITYGRID_DEMO_REVIEWER_TOKEN="$(openssl rand -hex 32)"
docker compose config --quiet
docker compose up --build -d --wait
docker compose ps -a
curl -fsS http://127.0.0.1:8000/health
docker compose exec -T backend alembic check
```

Open [the dashboard](http://localhost:3000) with organization `demo-org` or [the playground](http://127.0.0.1:8000/playground). The Next.js server proxies the existing allowlisted routes to `http://backend:8000` at build time. No secret is sent to the frontend build. Never expose the demo stack to the Internet. Start with an unset `VERITYGRID_OPERATOR_IDENTITIES` for demo mode.

```mermaid
flowchart LR
  Browser -->|loopback 3000| Dashboard[Next.js]
  Browser -->|loopback 8000| API[FastAPI]
  Dashboard -->|allowed API routes| API
  subgraph Internal data network
    API --> PG[(PostgreSQL 17)]
    API --> Redis[(Redis 7 AOF)]
    Migrate[Alembic one shot] --> PG
  end
  PG --> DBVolume[(database volume)]
  Redis --> CacheVolume[(cache volume)]
```

The migration service runs after PostgreSQL starts accepting connections. Its successful exit and Redis health gate backend startup. The dashboard waits for the API. The database bootstrap script creates the non-superuser application role only on a fresh volume. Back up before upgrades. For an existing installation stop writes, back up, and run `docker compose run --rm migrate` before restarting. Test migrations against a restored copy first. Never assume a database downgrade restores discarded data.

`docker compose down` preserves named volumes. Use the same project name and credentials to restart. Removing volumes destroys data. Changing environment variables does not rotate an existing PostgreSQL password. Coordinate password rotation inside the database and runtime secret store. Never print resolved Compose configuration or inspect container environments into logs.

### Hardened local rehearsal

Stop the development stack first because the ports are shared. Use a **fresh project** with no project name override. Set three distinct random 64-hex-character secrets in a private shell or secret manager: `VG_BOOTSTRAP_PASSWORD` for the PostgreSQL administrator, `VG_DB_PASSWORD` for the application role, and `VG_REDIS_PASSWORD` for Redis. Never reuse the defaults. Supply `VERITYGRID_OPERATOR_IDENTITIES` using the [deployment identity format](../README.md#deployment-operator-identities) with an unexpired administrator and independent high-entropy operator tokens. Use only hashes in that array.

```bash
docker compose -f docker-compose.yml -f compose.production.yml config --quiet
docker compose -f docker-compose.yml -f compose.production.yml up --build -d --wait
docker compose -f docker-compose.yml -f compose.production.yml ps -a
docker compose -f docker-compose.yml -f compose.production.yml down
```

The override disables demo operator tokens and requires deployment identities. Startup skips fixture seeding and rejects active public demo agents. It does not register tools or publish policies for new tenants. A healthy process alone does not authorize refunds. The deployment configuration uses local container networking, not public TLS. Protect the Docker daemon, which can read process environments. Keep the Stripe sandbox checks and demo monitor separate. Live payments stay disabled.

### Gateway traffic checks

Keep the backend image health check on `/health`. After migrations and startup, check `curl --fail --max-time 3 http://127.0.0.1:8000/ready` on the host before sending traffic. Route away on timeout or any non-200 result. Retry at a controlled interval and restore traffic after fresh successes. A transient dependency outage should not trigger a process restart. Compose startup ordering alone does not drain traffic.

For a disposable local rehearsal, interrupt Redis and PostgreSQL one at a time after startup. Check for 503 on `/ready`, continued 200 on `/health` and recovery to 200 on `/ready` after each service returns. Never interrupt shared services for this test. Record the target environment separately before release.

## Safe local validation

Run from this directory with Terraform 1.14.6. The lockfile pins the AWS provider. Initialization downloads the provider from the public registry without configuring a backend. No AWS credentials are required. Stop after validation.

```bash
terraform fmt -check -recursive
terraform init -backend=false -input=false -lockfile=readonly
terraform validate
```

From the root, the existing backend and SDK tests and `cd dashboard && npm ci && npm test` exercise the application. With a running stack, scan each built image locally with `trivy image --scanners vuln --severity HIGH,CRITICAL IMAGE`. Find the image names with `docker compose images`. Keep vulnerability data current. The manual workflow blocks fixable high and critical findings and runs independently of existing GHCR publishing. GitHub minutes and registry storage can cost money. Do not dispatch it without checking available allowances.

## Proposed staging architecture · disabled

```mermaid
flowchart TD
  Review[Protected GitHub environment] -. OIDC after approval .-> Release[Scoped release role]
  Release -. Fixed release document .-> SSM[Systems Manager]
  subgraph Single AZ VPC
    EC2[EC2 T3 medium / IMDSv2 / no ingress] -->|outbound HTTPS| IGW[Internet gateway]
    EC2 --> Disk[Encrypted gp3 data volume]
    EC2 --> Stack[Same private Compose stack]
  end
  IGW --> SSM
  IGW --> Secrets[One runtime secret]
  IGW --> Images[GHCR or optional ECR]
  EC2 --> Alarm[CloudWatch status check]
```

The root variable `staging` defaults to null, so the entire module has zero instances. Supplying a configuration opts into billable resources. Both optional flags default to false. No NAT gateway, inbound security group rules, SSH key, load balancer, RDS, ECS or Kubernetes cluster is needed. A public IPv4 address enables outbound connections from the host through the Internet gateway. Use SSM port forwarding with a separate authorized operator role to reach loopback ports. The instance role reads one secret and uses SSM messaging. ECR image pull grants are conditional. The alarm monitors instance status only and has no notification target yet.

The template requires a vetted x86-64 AMI with Docker, Compose, a current SSM agent and reviewed host bootstrap. It attaches storage but does not format disks, install the app, provide a backup system or create a release document. The private demo VM is independent of this design.

## Cost review before authorization

AWS public documentation checked December 18, 2026. No account entitlements were inspected. According to [AWS eligibility guidance](https://docs.aws.amazon.com/hands-on/latest/control-your-costs-free-tier-budgets/control-your-costs-free-tier-budgets.html) and the [Free Tier FAQ](https://aws.amazon.com/free/free-tier-faqs/), accounts created before July 15, 2025 follow legacy rules. For eligible newer accounts the free plan ends after six months or when credits run out, whichever happens first. Available services depend on the plan. In an existing account check Billing and Cost Management → Free Tier, Credits, plan, account creation date, expiration, service usage across regions and any organization-wide sharing. Do not upgrade or rely on a credit, discount or budget alert to enforce zero spend.

Illustrative Linux on-demand pricing for US East (N. Virginia), 730 hours, before credits, tax or variable usage:

| Item | Calculation | Monthly USD |
|---|---|---:|
| [T3 medium](https://aws.amazon.com/ec2/instance-types/t3/) with standard CPU credits | 730 × $0.0416 | 30.37 |
| [Public IPv4](https://aws.amazon.com/vpc/pricing/) | 730 × $0.005 | 3.65 |
| [Encrypted gp3](https://aws.amazon.com/ebs/pricing/) | 20 GiB root + 20 GiB data at $0.08 | 3.20 |
| [Secrets Manager](https://aws.amazon.com/secrets-manager/pricing/) | One secret before API calls | 0.40 |
| [CloudWatch](https://aws.amazon.com/cloudwatch/pricing/) | One standard alarm metric | 0.10 |
| **Baseline** | | **37.72** |

Optional [ECR](https://aws.amazon.com/ecr/pricing/) private storage adds about $0.10 per GB-month. Also price transfer, snapshots, AMI backing storage, state storage, additional monitoring, secret calls, enhanced scanning, CI and backups. Recalculate using the [AWS Pricing Calculator](https://calculator.aws/) before approval. This estimate is not a ceiling.

## Future manual release · requires new explicit authorization

1. Obtain written approval for the account, region, spend and cleanup deadline. Review a separate encrypted, versioned, access-restricted state backend with locking. Use short-lived credentials and independently protected audit checkpoints. No secret values belong in Terraform variables, outputs, user data or version control.
2. Review the AMI and availability zone. Supply the approved account ID, AMI ID and zone via the staging object outside Git. Keep ECR and OIDC off until separately reviewed. Inspect a saved plan for unexpected resources, replacements, region, disk sizes and IAM rights. Only an authorized operator may execute that exact reviewed plan after another approval. Never run the template merely to check pricing.
3. Populate the generated Secrets Manager container outside Terraform. Identify the attached EBS disk by volume ID, initialize only a verified blank disk, mount it by UUID before Docker starts, and place Docker persistent data there. Fail closed if the mount is absent. Validate encrypted backups and restore in isolation.
4. For manual delivery, verify signed, scanned images pinned by digest for both services. The existing GHCR workflow publishes only the backend. Supply a reviewed dashboard image separately. Use the hardened Compose configuration with image overrides, fetch credentials into protected runtime storage, migrate once, start services and verify health, authorization, audit continuity and recovery. Retain the previous image digests and compatible database backup for rollback.
5. For optional automation, first create a reviewed account OIDC provider and the fixed `VerityGridStagingRelease` SSM document outside this module. Require a full commit SHA, verify provenance and digest mappings, reject shell input and keep secrets out of command output. Protect the GitHub `aws-staging` environment with required independent reviewers, no self-review and main-only access. Configure `STAGING_ACCOUNT_ID`, `STAGING_ROLE_ARN` and `STAGING_INSTANCE_ID`. The role trusts only this repository's protected environment. Enabling the job also requires reviewing and changing its literal false guard. Never grant it infrastructure permissions.
6. Test external monitoring and incident response. Keep live payments disabled. Record the deployment as complete only after a real authorized rollout and verification.

## Future teardown and billing verification

Under separate teardown approval, suspend releases and writes, inventory resources by account, region, state and project tag, and verify a restore before deleting data. Stop the application and unmount storage. The data volume has `prevent_destroy`. Review removal of that protection explicitly only after approving data disposal. Empty any optional repository only after approving artifact deletion. Review a destroy plan in the same state and account, then have the operator execute the reviewed destruction. Keep state until cleanup is reconciled. Merely stopping EC2 leaves chargeable storage.

Verify termination and release of addresses, volumes, snapshots, AMIs, repositories, alarms, logs, scheduled secret deletion, retained backups and any separately created resources. Do not delete shared IAM providers or shared state. Check Billing → Bills and Cost Explorer by service and region after usage reporting catches up and again on the next statement. Investigate any new usage. Historical charges can remain after deletion.
