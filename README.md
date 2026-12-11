# Automated Cloud CI/CD Pipeline

A Python 3.13 Flask service deployed to AWS Elastic Beanstalk Standard by GitHub Actions. The `/health` endpoint returns the running release label and Git commit, so you can trace a response back to the build that produced it.

```mermaid
flowchart LR
    Git[Push to main] --> CI[GitHub Actions lint and tests]
    CI --> CD[Deployment job]
    IAM[AWS IAM OIDC role] -->|Temporary credentials| CD
    CD --> S3[Versioned ZIP in private S3 bucket]
    S3 --> EB[Elastic Beanstalk application version]
    EB --> ALB[Rolling deployment behind an ALB]
    ALB --> Health[Instance health and public release probe]
    Health -->|Verification fails| Restore[Redeploy previous healthy version]
    Restore --> EB
```

Pull requests targeting `main` run the lint and test job. A push to `main` runs the same checks and deploys when AWS deployment is enabled. The pip download cache is keyed using both requirements files. Only the deployment job requests a GitHub OIDC token. AWS checks the token's audience and exact repository and branch subject before issuing temporary credentials. [GitHub OIDC reference](https://docs.github.com/en/actions/reference/security/oidc)

## Run locally

Run these commands from PowerShell with Python 3.13 installed.

```powershell
py -3.13 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
& .\.venv\Scripts\python.exe -m ruff check .
& .\.venv\Scripts\python.exe -m pytest -q
& .\.venv\Scripts\python.exe -m flask --app application run
```

In another terminal, run `Invoke-RestMethod http://127.0.0.1:5000/health`. The response reports status `ok` and shows `local` for both the version and commit.

## Deploy to AWS

The CloudFormation template creates a private versioned S3 bucket, IAM roles, and a load-balanced environment with at least two `t3.micro` instances. Use an AWS region with a default VPC and at least two default subnets in different Availability Zones. The environment's public HTTP endpoint serves demo data. The EC2 instances, load balancer, networking, and storage can incur AWS charges. [AWS Elastic Beanstalk pricing](https://aws.amazon.com/elasticbeanstalk/pricing/)

### 1. Push the project to GitHub

Create an empty GitHub repository. From this folder, commit the project and push the `main` branch.

```powershell
git add .
git commit -m "Build automated AWS deployment pipeline"
git branch -M main
git remote add origin https://github.com/OWNER/REPO.git
git push -u origin main
```

Confirm that **Cloud CI/CD** runs in the repository's **Actions** tab. Configure branch protection or a ruleset for `main` to require the **Lint and test** check before merging when your GitHub plan supports it.

### 2. Create the deployment resources

Use AWS CLI v2 with an authenticated AWS profile that can create IAM, S3, CloudFormation, and Elastic Beanstalk resources. For an IAM Identity Center profile, run `aws sso login --profile PROFILE`. Set `$env:AWS_PROFILE` to the chosen profile for these commands. Check the selected account with `aws sts get-caller-identity`.

Enter your region, GitHub repository identifier, and a current Python 3.13 AL2023 platform ARN from the output below. A newly created GitHub repository uses `OWNER@OWNER_ID/REPO@REPO_ID`. Retrieve both IDs with `gh api repos/OWNER/REPO --jq '{owner_id: .owner.id, repo_id: .id}'` if you have GitHub CLI installed and signed in. An older repository that still uses the legacy subject takes `OWNER/REPO`. Use the exact repository spelling and the default GitHub OIDC subject format. [Immutable GitHub OIDC subjects](https://docs.github.com/en/actions/reference/security/oidc#immutable-subject-claims)

```powershell
$Region = 'ap-south-1'
$Stack = 'cloud-cicd-demo'
aws elasticbeanstalk list-platform-versions --region $Region `
  --query "PlatformSummaryList[?PlatformStatus=='Ready' && contains(PlatformArn, 'Python 3.13')].[PlatformArn,PlatformLifecycleState]" `
  --output table
```

In IAM **Identity providers**, check for `token.actions.githubusercontent.com`. If it exists, copy its ARN and set `$OidcProviderArn` to that value. Confirm that `sts.amazonaws.com` appears as an audience. Leave the variable blank to create the provider with this stack.

```powershell
$Repo = 'OWNER@OWNER_ID/REPO@REPO_ID'
$PlatformArn = 'PASTE_PLATFORM_ARN_HERE'
$OidcProviderArn = ''
$StackArgs = @('--region', $Region, '--stack-name', $Stack,
  '--template-file', 'infra/pipeline.yml', '--capabilities', 'CAPABILITY_IAM')
$Parameters = @("GitHubRepository=$Repo", "PlatformArn=$PlatformArn")
if ($OidcProviderArn) { $Parameters += "ExistingOidcProviderArn=$OidcProviderArn" }

aws cloudformation deploy @StackArgs --parameter-overrides @Parameters LaunchEnvironment=false
```

### 3. Seed the first healthy release

Wait for the first stack deployment to succeed. Then upload the bootstrap bundle and register it before launching the environment. Keep the bootstrap bundle available for the first workflow run to roll back to.

```powershell
$Outputs = (aws cloudformation describe-stacks --stack-name $Stack --region $Region |
  ConvertFrom-Json).Stacks[0].Outputs
$Bucket = ($Outputs | Where-Object OutputKey -eq 'ArtifactBucketName').OutputValue
$App = ($Outputs | Where-Object OutputKey -eq 'EBApplication').OutputValue
$Environment = ($Outputs | Where-Object OutputKey -eq 'EBEnvironment').OutputValue
$Commit = git rev-parse HEAD

py -3.13 -m scripts.package --output dist/bootstrap.zip --version bootstrap --commit $Commit
aws s3api put-object --region $Region --bucket $Bucket --key releases/bootstrap.zip `
  --body dist/bootstrap.zip --if-none-match '*'
aws elasticbeanstalk create-application-version --region $Region --application-name $App `
  --version-label bootstrap --source-bundle "S3Bucket=$Bucket,S3Key=releases/bootstrap.zip"

aws cloudformation deploy @StackArgs --parameter-overrides @Parameters LaunchEnvironment=true
```

Run the first `LaunchEnvironment=false` deployment and the `bootstrap` registration once per new stack. CloudFormation uses `bootstrap` for environment creation. GitHub Actions manages application versions after launch. Use the same launch parameter when updating the infrastructure of a running demo.

### 4. Enable deployment in GitHub

Open **Settings → Secrets and variables → Actions → Variables**. Create these repository variables using the stack's **Outputs** tab and set `ENABLE_AWS_DEPLOY` after the Beanstalk console shows a healthy environment.

| GitHub variable | Value |
| --- | --- |
| `AWS_REGION` | `AWSRegion` stack output |
| `AWS_ROLE_ARN` | `AWSRoleArn` stack output |
| `ARTIFACT_BUCKET` | `ArtifactBucketName` stack output |
| `EB_APPLICATION` | `EBApplication` stack output |
| `EB_ENVIRONMENT` | `EBEnvironment` stack output |
| `ENABLE_AWS_DEPLOY` | `true` |

From **Actions → Cloud CI/CD**, select **Run workflow** on `main` or push a new commit to `main`. The deployment job logs a verified URL on success. Check that `/health` reports the expected commit and the corresponding ZIP exists under `releases/` in the private bucket.

## Health and rollback

- Elastic Beanstalk uses enhanced health reporting, and the ALB probes `/health`. Rolling deployments launch an extra batch before updating instances one at a time to maintain serving capacity. [AWS deployment policies](https://docs.aws.amazon.com/elasticbeanstalk/latest/dg/using-features.rolling-version-deploy.html)
- The deployment script verifies the previous release before changing the environment. It then uploads a ZIP keyed by commit, run ID, and attempt and registers the same label with Beanstalk. Deploy jobs run one at a time and skip queued releases when a newer commit is already on `main`.
- The script checks the Beanstalk environment and each reported instance for the expected version, then checks the public endpoint. If verification fails, it waits for Beanstalk to accept updates, restores the previous release if needed, verifies recovery, and marks the run failed. In the AWS console, use the environment's **Events** and **Health** views to investigate a failed batch. [AWS enhanced health reporting](https://docs.aws.amazon.com/elasticbeanstalk/latest/dg/health-enhanced.html)
- If automatic recovery fails, check the GitHub job log for the previous version label. Once the environment is ready, open the application's **Application versions** page, select the known-good version, and deploy it to the environment. Wait for healthy instances and confirm the version with `/health`.

### Capture evidence for your resume

Record a passing Actions run, the matching S3 artifact and Beanstalk version, and the `/health` response showing the commit. Sample `/health` continuously during a subsequent deployment and record any failed requests before describing the rollout as zero downtime. The unit tests exercise rollback with simulated AWS responses. A live rollback demonstration requires a disposable AWS environment and a deliberately unhealthy release.

## Clean up

Set `ENABLE_AWS_DEPLOY` to `false` and wait for any active deployment to finish. Delete the CloudFormation stack and wait for the environment and load balancer to terminate. The template retains the S3 bucket and any OIDC provider it created. When the release archives are no longer needed, use the S3 console to empty the bucket, including object versions, then delete it. An account-wide OIDC provider can be reused by other stacks or roles.
