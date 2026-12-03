# AWS account inventory

`aws-tear-down` is a Python library for listing the infrastructure resources visible to AWS credentials in one account. It discovers enabled regions, scans regional and global APIs, and combines duplicate records by ARN when available. Inventory scans return resource identity metadata through read-only requests.

## Install

Install from a checkout using uv and Python 3.10 or later.

```bash
uv sync --locked
```

## Run from the terminal

```bash
uv run --locked aws-inventory
uv run --locked aws-inventory --profile development --region us-east-1 > inventory.json
uv run --locked aws-inventory --help
```

The command writes JSON to stdout. It exits with code `0` when collectors report no issues and `3` when it produces a partial report. A scan that cannot start exits with code `1`. Invalid command syntax exits with code `2`. Diagnostics go to stderr.

## View an inventory in your browser

```bash
uv run --locked aws-inventory --profile development --html inventory.html > inventory.json
```

Open `inventory.html` in a browser. Switch between the **Table** and **Grid** views, search by name, ID, ARN, or type, and sort by creation date, type, name, or region. The **Regions** and **Resource types** panels show counts from the loaded inventory and let you select several entries in each. Use **Dates** to filter by UTC creation date and **Coverage** to see gaps in the scan.

Use **Previous** and **Next** above the results to change pages. Open **Settings** to choose how many resources to show per page. The browser remembers this setting for the dashboard address. Use **Ascending** or **Descending** next to **Sort by** to change the order.

Drag the handle at the bottom of either filter panel to adjust its height. With the handle focused, use **Up** or **Down** to resize it, or **Home** and **End** to reach its minimum and maximum heights.

The generated page includes the inventory and works offline. Choose **Info** on any resource to view its identifiers and sources. Use **Open JSON** to switch to another report in the current tab. The dashboard reads the file in the browser without uploading it. The HTML file contains the same resource identifiers as the JSON report.

`created_at` is a UTC timestamp when a supported AWS API provides creation information, or `null` when it is unavailable. The date filter excludes unknown dates, and date sorts put them last. AWS reports an S3 bucket creation date that can change after some edits. For EC2 instances, the inventory uses the initial primary network interface attachment time when available.

### Delete resources in the local dashboard

Start the dashboard on macOS or Linux with the shell launcher.

```bash
./run-server.sh
```

In Windows PowerShell, use the batch launcher.

```powershell
.\run-server.bat
```

Both scripts launch the dashboard with uv. Pass `--profile` to preselect a profile, `--no-open` to print the browser URL, or `--port` to choose its local port. In the dashboard, choose an AWS profile or the default credential chain and select **Scan**.

If Scan reports an expired or unavailable IAM Identity Center session, select **Sign in with AWS SSO**. The dashboard uses AWS CLI v2 on the machine running the server and retries the scan after you complete sign-in. You can also run `aws sso login --profile development` in a terminal with your SSO profile, then select **Scan**. If sign-in or scanning fails, share the diagnostic shown in the dashboard.

Choose **Check delete permissions** to simulate the delete actions available for the active scan. This read-only check uses `iam:SimulatePrincipalPolicy` and, for an assumed role such as an SSO profile, `iam:GetRole` to resolve its full IAM ARN. Choose **Sort → Delete availability** to put policy-allowed resources first, followed by unchecked or unverified resources, policy denials, and resources without a delete action. A policy denial disables selection. An unverified resource with a supported delete action remains selectable. AWS evaluates the actual session permissions and resource dependencies when you confirm deletion.

The **Not deletable** card shows how many resources in the current profile's scan were denied by the simulation or have no supported delete action. Unverified resources are listed separately from the count.

Choose **Info** on an eligible resource, then choose **Delete resource**. The dialog shows the account, region, identifier, and deletion effect. Type the identifier shown to confirm.

Select resources with table checkboxes or by clicking cards in the grid. The table checkbox in the header selects or deselects eligible resources on the current page. Selections persist across views, filters, and pages. Choose **Delete selected** or press **Delete** to review the full selection. Enter the displayed phrase, such as `DELETE 3`, to confirm the batch. The results show the outcome of each request. AWS may complete accepted requests asynchronously. Scan again to check the resources' current state.

Delete actions are available for the following native inventory records. AWS enforces the selected profile's permissions, dependency checks, and service deletion protections.

| AWS resources | Actions used for deletion |
| --- | --- |
| Empty S3 bucket | `s3:DeleteBucket` |
| Lambda function | `lambda:DeleteFunction` |
| Single-Region DynamoDB table | `dynamodb:DescribeTable`, `dynamodb:DescribeGlobalTable`, `dynamodb:DeleteTable` |
| EC2 volume, snapshot, security group | `ec2:DeleteVolume`, `ec2:DeleteSnapshot`, `ec2:DeleteSecurityGroup` |
| SQS queue and SNS topic | `sqs:DeleteQueue`, `sns:DeleteTopic` |
| Empty private ECR repository | `ecr:DeleteRepository` |
| CloudWatch Logs log group | `logs:DeleteLogGroup` |
| EventBridge rule or non-default event bus | `events:DeleteRule`, `events:DeleteEventBus` |
| ACM certificate | `acm:DeleteCertificate` |
| IAM role without policy attachments or instance profile associations | `iam:DeleteRole` |

IAM deletion covers ordinary roles. The confirmation lists the role and explains which associations to remove before retrying if AWS reports a dependency conflict. Service-linked roles and IAM Identity Center reserved roles are browse-only.

Close the server with Ctrl+C. JSON imports and HTML exports are available for offline browsing.

## Use from Python

```python
import json

from aws_tear_down import list_resources

inventory = list_resources(profile_name="development")

for resource in inventory.resources:
    print(resource.region, resource.resource_type, resource.arn or resource.resource_id)

for issue in inventory.issues:
    print(issue.region, issue.source, issue.operation, issue.code, issue.message)

with open("inventory.json", "w", encoding="utf-8") as report:
    json.dump(inventory.to_dict(), report, indent=2)
```

Omit `profile_name` to use the standard boto3 credential chain. Pass `session=` to use an existing boto3 session, such as one configured for an assumed role. STS identifies the AWS account and partition before any collectors run. Use `expected_account_id=` to require a specific account. To limit regional discovery, pass `regions=("us-east-1", "us-west-2")`. Global resources remain in scope. If S3 confirms bucket ownership but cannot report a region, the bucket is returned with a coverage issue. `home_region=` overrides the session's default region for STS, region discovery, and applicable global calls.

```python
inventory = list_resources(
    expected_account_id="123456789012",
    sources=("native", "resource-explorer", "tagging", "config"),
    cloud_control_types=("AWS::DataSync::Agent",),
)
```

## Discovery and permissions

| Source | Scope and permissions |
| --- | --- |
| `native` | Default. Direct service APIs inventory common resources, including VPCs and EC2 instances, volumes and snapshots, S3 buckets, IAM, Route 53, CloudFront, Lambda, DynamoDB, API Gateway, ECS, EKS, RDS, queues, secrets, and keys. Grant the service-specific read permissions for the resources you need. |
| `resource-explorer` | Default. Uses `ListResources` with existing active user-owned indexes and existing views. Pass `explorer_view_arn=` for a particular view, such as an aggregator view. Grant `resource-explorer-2:Search`, `ListIndexes`, `GetIndex`, `GetDefaultView`, and `GetView` in the regions you scan. A filtered view, missing index, indexing delay, or unsupported resource type can leave gaps. See [Resource Explorer permissions](https://docs.aws.amazon.com/resource-explorer/latest/userguide/security_iam_id-based-policy-examples.html) and [supported types](https://docs.aws.amazon.com/resource-explorer/latest/userguide/supported-resource-types.html). |
| `tagging` | Default. Uses `tag:GetResources` to find tagged or previously tagged resources. See [Resource Groups Tagging API](https://docs.aws.amazon.com/resourcegroupstagging/latest/APIReference/API_GetResources.html). |
| `config` | Opt in through `sources`. Requires `config:SelectResourceConfig`, `config:DescribeConfigurationRecorderStatus`, and `config:DescribeConfigurationRecorders`. Queries existing recorders, whose configured resource types and recording frequency determine coverage. An all-supported recorder can exclude global IAM resources. See [AWS Config advanced queries](https://docs.aws.amazon.com/config/latest/developerguide/querying-AWS-resources.html). |
| `cloud-control` | Pass `cloud_control_types=` to add this source. Requires `cloudformation:ListResources` and the resource type's underlying read permissions. Use types with a list handler that can run without a parent resource model. See [Cloud Control discovery](https://docs.aws.amazon.com/cloudcontrolapi/latest/userguide/resource-operations-list.html). |

Automatic region discovery uses `ec2:DescribeRegions` with `account:ListRegions` as a fallback. If both fail, supply an explicit list of regions. Provide region lists and source settings that match the scope of the report.

AWS has no single inventory API with complete coverage of every resource type. Coverage depends on the APIs, the caller's permissions, and source configuration. This is an infrastructure inventory. It excludes data-plane enumeration such as S3 objects and DynamoDB items. Resource IDs and type names may differ between AWS sources, so records without a common ARN can appear separately.

`coverage` records each collector's outcome, including collectors that succeeded and found zero resources. `issues` identifies observed gaps and errors, and `partial` indicates that at least one issue was observed. An issue-free scan means the selected operations completed without a reported issue. AWS resources outside their coverage can still exist.

## Test and build

```bash
uv run --locked --extra test pytest
uv build
```

The tests stub AWS responses and run without AWS credentials. Commit changes to `uv.lock` when updating dependencies.
