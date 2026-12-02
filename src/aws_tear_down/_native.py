"""Read-only inventory of account resources through service APIs."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import Any
from urllib.parse import urlsplit

from botocore.client import BaseClient
from botocore.exceptions import ClientError, PaginationError

from ._scan import AWS_ERRORS, ClientSession, Job, aws_issue, client, pages
from .models import Resource, ScanIssue, _format_creation_time


@dataclass(frozen=True)
class _List:
    service: str
    operation: str
    result: str
    resource_type: str
    id_field: str | None = None
    arn_field: str | None = None
    name_field: str | None = None
    arn_format: str | None = None
    id_prefix: str = ""
    options: Mapping[str, Any] = field(default_factory=dict)
    excluded_states: tuple[str, frozenset[str]] | None = None
    page_token: str | None = None
    more_results: str | None = None
    created_at_field: str | None = None


_GLOBAL_LISTS = (
    _List(
        "iam",
        "list_users",
        "Users",
        "AWS::IAM::User",
        "UserName",
        "Arn",
        created_at_field="CreateDate",
    ),
    _List(
        "iam",
        "list_groups",
        "Groups",
        "AWS::IAM::Group",
        "GroupName",
        "Arn",
        created_at_field="CreateDate",
    ),
    _List(
        "iam",
        "list_roles",
        "Roles",
        "AWS::IAM::Role",
        "RoleName",
        "Arn",
        created_at_field="CreateDate",
    ),
    _List(
        "iam",
        "list_policies",
        "Policies",
        "AWS::IAM::ManagedPolicy",
        "PolicyName",
        "Arn",
        options={"Scope": "Local"},
        created_at_field="CreateDate",
    ),
    _List(
        "iam",
        "list_instance_profiles",
        "InstanceProfiles",
        "AWS::IAM::InstanceProfile",
        "InstanceProfileName",
        "Arn",
        created_at_field="CreateDate",
    ),
    _List(
        "iam",
        "list_server_certificates",
        "ServerCertificateMetadataList",
        "AWS::IAM::ServerCertificate",
        "ServerCertificateName",
        "Arn",
        created_at_field="UploadDate",
    ),
    _List(
        "iam",
        "list_open_id_connect_providers",
        "OpenIDConnectProviderList",
        "AWS::IAM::OIDCProvider",
        arn_field="Arn",
        id_prefix="oidc-provider/",
    ),
    _List(
        "iam",
        "list_saml_providers",
        "SAMLProviderList",
        "AWS::IAM::SAMLProvider",
        arn_field="Arn",
        id_prefix="saml-provider/",
        created_at_field="CreateDate",
    ),
    _List(
        "cloudfront",
        "list_distributions",
        "DistributionList.Items",
        "AWS::CloudFront::Distribution",
        "Id",
        "ARN",
        "DomainName",
        "cloudfront::{account}:distribution/{id}",
    ),
    _List(
        "cloudfront",
        "list_origin_access_controls",
        "OriginAccessControlList.Items",
        "AWS::CloudFront::OriginAccessControl",
        "Id",
        name_field="Name",
        arn_format="cloudfront::{account}:origin-access-control/{id}",
    ),
    _List(
        "cloudfront",
        "list_cloud_front_origin_access_identities",
        "CloudFrontOriginAccessIdentityList.Items",
        "AWS::CloudFront::CloudFrontOriginAccessIdentity",
        "Id",
        arn_format="cloudfront::{account}:origin-access-identity/{id}",
    ),
    _List(
        "route53",
        "list_hosted_zones",
        "HostedZones",
        "AWS::Route53::HostedZone",
        "Id",
        name_field="Name",
        arn_format="route53:::hostedzone/{id}",
        id_prefix="/hostedzone/",
    ),
    _List(
        "route53",
        "list_health_checks",
        "HealthChecks",
        "AWS::Route53::HealthCheck",
        "Id",
        arn_format="route53:::healthcheck/{id}",
    ),
)


# Each entry ends with the EC2 ARN resource component and optional creation field.
_EC2_LISTS = (
    ("describe_vpcs", "Vpcs", "VPC", "VpcId", "vpc"),
    ("describe_subnets", "Subnets", "Subnet", "SubnetId", "subnet"),
    (
        "describe_security_groups",
        "SecurityGroups",
        "SecurityGroup",
        "GroupId",
        "security-group",
    ),
    (
        "describe_network_acls",
        "NetworkAcls",
        "NetworkAcl",
        "NetworkAclId",
        "network-acl",
    ),
    (
        "describe_route_tables",
        "RouteTables",
        "RouteTable",
        "RouteTableId",
        "route-table",
    ),
    (
        "describe_internet_gateways",
        "InternetGateways",
        "InternetGateway",
        "InternetGatewayId",
        "internet-gateway",
    ),
    (
        "describe_egress_only_internet_gateways",
        "EgressOnlyInternetGateways",
        "EgressOnlyInternetGateway",
        "EgressOnlyInternetGatewayId",
        "egress-only-internet-gateway",
    ),
    (
        "describe_network_interfaces",
        "NetworkInterfaces",
        "NetworkInterface",
        "NetworkInterfaceId",
        "network-interface",
    ),
    ("describe_addresses", "Addresses", "EIP", "AllocationId", "elastic-ip"),
    ("describe_volumes", "Volumes", "Volume", "VolumeId", "volume", "CreateTime"),
    (
        "describe_vpn_gateways",
        "VpnGateways",
        "VPNGateway",
        "VpnGatewayId",
        "vpn-gateway",
    ),
    (
        "describe_vpn_connections",
        "VpnConnections",
        "VPNConnection",
        "VpnConnectionId",
        "vpn-connection",
    ),
    (
        "describe_customer_gateways",
        "CustomerGateways",
        "CustomerGateway",
        "CustomerGatewayId",
        "customer-gateway",
    ),
    ("describe_key_pairs", "KeyPairs", "KeyPair", "KeyName", "key-pair", "CreateTime"),
    (
        "describe_launch_templates",
        "LaunchTemplates",
        "LaunchTemplate",
        "LaunchTemplateId",
        "launch-template",
        "CreateTime",
    ),
    ("describe_hosts", "Hosts", "Host", "HostId", "dedicated-host", "AllocationTime"),
)


_EC2_WITHOUT_PAGE_SIZE = {
    "describe_addresses",
    "describe_customer_gateways",
    "describe_key_pairs",
    "describe_vpn_connections",
    "describe_vpn_gateways",
}


def _ec2_list(
    operation: str,
    result: str,
    resource_type: str,
    id_field: str,
    arn_kind: str,
    created_at_field: str | None = None,
    **options: Any,
) -> _List:
    arn_account = "" if arn_kind in {"image", "snapshot"} else "{account}"
    # EC2 can throttle unpaginated describe calls and may reject them in large accounts.
    if operation not in _EC2_WITHOUT_PAGE_SIZE:
        options["options"] = {"MaxResults": 100, **options.get("options", {})}
    return _List(
        "ec2",
        operation,
        result,
        f"AWS::EC2::{resource_type}",
        id_field,
        arn_format=f"ec2:{{region}}:{arn_account}:{arn_kind}/{{id}}",
        created_at_field=created_at_field,
        **options,
    )


_DELETED = frozenset({"deleted"})
_EVENT_BUSES = _List(
    "events",
    "list_event_buses",
    "EventBuses",
    "AWS::Events::EventBus",
    "Name",
    "Arn",
    page_token="NextToken",
    created_at_field="CreationTime",
)
_ECS_CLUSTERS = _List(
    "ecs", "list_clusters", "clusterArns", "AWS::ECS::Cluster", id_prefix="cluster/"
)
_EKS_CLUSTERS = _List(
    "eks",
    "list_clusters",
    "clusters",
    "AWS::EKS::Cluster",
    arn_format="eks:{region}:{account}:cluster/{id}",
)


_REGIONAL_LISTS = (
    *(_ec2_list(*entry) for entry in _EC2_LISTS),
    _ec2_list(
        "describe_instances",
        "Reservations.Instances",
        "Instance",
        "InstanceId",
        "instance",
        options={
            "Filters": [
                {
                    "Name": "instance-state-name",
                    "Values": [
                        "pending",
                        "running",
                        "shutting-down",
                        "stopping",
                        "stopped",
                    ],
                }
            ]
        },
    ),
    _ec2_list(
        "describe_snapshots",
        "Snapshots",
        "Snapshot",
        "SnapshotId",
        "snapshot",
        options={"OwnerIds": ["self"]},
        created_at_field="StartTime",
    ),
    _ec2_list(
        "describe_images",
        "Images",
        "Image",
        "ImageId",
        "image",
        name_field="Name",
        options={
            "Owners": ["self"],
            "IncludeDeprecated": True,
            "IncludeDisabled": True,
        },
        created_at_field="CreationDate",
    ),
    _ec2_list(
        "describe_nat_gateways",
        "NatGateways",
        "NatGateway",
        "NatGatewayId",
        "natgateway",
        excluded_states=("State", _DELETED),
        created_at_field="CreateTime",
    ),
    _ec2_list(
        "describe_vpc_endpoints",
        "VpcEndpoints",
        "VPCEndpoint",
        "VpcEndpointId",
        "vpc-endpoint",
        excluded_states=("State", _DELETED),
        created_at_field="CreationTimestamp",
    ),
    _ec2_list(
        "describe_transit_gateways",
        "TransitGateways",
        "TransitGateway",
        "TransitGatewayId",
        "transit-gateway",
        arn_field="TransitGatewayArn",
        excluded_states=("State", _DELETED),
        created_at_field="CreationTime",
    ),
    _List(
        "autoscaling",
        "describe_auto_scaling_groups",
        "AutoScalingGroups",
        "AWS::AutoScaling::AutoScalingGroup",
        "AutoScalingGroupName",
        "AutoScalingGroupARN",
        created_at_field="CreatedTime",
    ),
    _List(
        "elasticbeanstalk",
        "describe_applications",
        "Applications",
        "AWS::ElasticBeanstalk::Application",
        "ApplicationName",
        "ApplicationArn",
        created_at_field="DateCreated",
    ),
    _List(
        "elasticbeanstalk",
        "describe_environments",
        "Environments",
        "AWS::ElasticBeanstalk::Environment",
        "EnvironmentId",
        "EnvironmentArn",
        "EnvironmentName",
        created_at_field="DateCreated",
    ),
    _List(
        "elb",
        "describe_load_balancers",
        "LoadBalancerDescriptions",
        "AWS::ElasticLoadBalancing::LoadBalancer",
        "LoadBalancerName",
        arn_format="elasticloadbalancing:{region}:{account}:loadbalancer/{id}",
        created_at_field="CreatedTime",
    ),
    _List(
        "elbv2",
        "describe_load_balancers",
        "LoadBalancers",
        "AWS::ElasticLoadBalancingV2::LoadBalancer",
        "LoadBalancerName",
        "LoadBalancerArn",
        created_at_field="CreatedTime",
    ),
    _List(
        "elbv2",
        "describe_target_groups",
        "TargetGroups",
        "AWS::ElasticLoadBalancingV2::TargetGroup",
        "TargetGroupName",
        "TargetGroupArn",
    ),
    _List(
        "s3",
        "list_directory_buckets",
        "Buckets",
        "AWS::S3Express::DirectoryBucket",
        "Name",
        "BucketArn",
        arn_format="s3express:{region}:{account}:bucket/{id}",
        options={"MaxDirectoryBuckets": 1000},
        created_at_field="CreationDate",
    ),
    _List(
        "lambda",
        "list_functions",
        "Functions",
        "AWS::Lambda::Function",
        "FunctionName",
        "FunctionArn",
    ),
    _List(
        "dynamodb",
        "list_tables",
        "TableNames",
        "AWS::DynamoDB::Table",
        arn_format="dynamodb:{region}:{account}:table/{id}",
    ),
    _List(
        "apigateway",
        "get_rest_apis",
        "items",
        "AWS::ApiGateway::RestApi",
        "id",
        name_field="name",
        arn_format="apigateway:{region}::/restapis/{id}",
        created_at_field="createdDate",
    ),
    _List(
        "apigatewayv2",
        "get_apis",
        "Items",
        "AWS::ApiGatewayV2::Api",
        "ApiId",
        name_field="Name",
        arn_format="apigateway:{region}::/apis/{id}",
        created_at_field="CreatedDate",
    ),
    _EVENT_BUSES,
    _List(
        "scheduler",
        "list_schedule_groups",
        "ScheduleGroups",
        "AWS::Scheduler::ScheduleGroup",
        "Name",
        "Arn",
        created_at_field="CreationDate",
    ),
    _List(
        "scheduler",
        "list_schedules",
        "Schedules",
        "AWS::Scheduler::Schedule",
        arn_field="Arn",
        name_field="Name",
        id_prefix="schedule/",
        created_at_field="CreationDate",
    ),
    _List(
        "pipes",
        "list_pipes",
        "Pipes",
        "AWS::Pipes::Pipe",
        "Name",
        "Arn",
        created_at_field="CreationTime",
    ),
    _List(
        "stepfunctions",
        "list_state_machines",
        "stateMachines",
        "AWS::StepFunctions::StateMachine",
        "name",
        "stateMachineArn",
        created_at_field="creationDate",
    ),
    _List(
        "acm",
        "list_certificates",
        "CertificateSummaryList",
        "AWS::CertificateManager::Certificate",
        arn_field="CertificateArn",
        name_field="DomainName",
        id_prefix="certificate/",
        options={
            "Includes": {
                "keyTypes": [
                    "RSA_1024",
                    "RSA_2048",
                    "RSA_3072",
                    "RSA_4096",
                    "EC_prime256v1",
                    "EC_secp384r1",
                    "EC_secp521r1",
                ]
            }
        },
        created_at_field="CreatedAt",
    ),
    _List("kms", "list_keys", "Keys", "AWS::KMS::Key", "KeyId", "KeyArn"),
    _List(
        "kms",
        "list_aliases",
        "Aliases",
        "AWS::KMS::Alias",
        "AliasName",
        "AliasArn",
        created_at_field="CreationDate",
    ),
    _List(
        "cloudformation",
        "list_stacks",
        "StackSummaries",
        "AWS::CloudFormation::Stack",
        "StackId",
        "StackId",
        "StackName",
        excluded_states=("StackStatus", frozenset({"DELETE_COMPLETE"})),
        created_at_field="CreationTime",
    ),
    _List(
        "rds",
        "describe_db_instances",
        "DBInstances",
        "AWS::RDS::DBInstance",
        "DBInstanceIdentifier",
        "DBInstanceArn",
        created_at_field="InstanceCreateTime",
    ),
    _List(
        "rds",
        "describe_db_clusters",
        "DBClusters",
        "AWS::RDS::DBCluster",
        "DBClusterIdentifier",
        "DBClusterArn",
        created_at_field="ClusterCreateTime",
    ),
    _List(
        "rds",
        "describe_db_snapshots",
        "DBSnapshots",
        "AWS::RDS::DBSnapshot",
        "DBSnapshotIdentifier",
        "DBSnapshotArn",
        created_at_field="SnapshotCreateTime",
    ),
    _List(
        "rds",
        "describe_db_cluster_snapshots",
        "DBClusterSnapshots",
        "AWS::RDS::DBClusterSnapshot",
        "DBClusterSnapshotIdentifier",
        "DBClusterSnapshotArn",
        created_at_field="SnapshotCreateTime",
    ),
    _List(
        "rds",
        "describe_db_subnet_groups",
        "DBSubnetGroups",
        "AWS::RDS::DBSubnetGroup",
        "DBSubnetGroupName",
        "DBSubnetGroupArn",
    ),
    _List(
        "rds",
        "describe_db_parameter_groups",
        "DBParameterGroups",
        "AWS::RDS::DBParameterGroup",
        "DBParameterGroupName",
        "DBParameterGroupArn",
    ),
    _List(
        "rds",
        "describe_db_cluster_parameter_groups",
        "DBClusterParameterGroups",
        "AWS::RDS::DBClusterParameterGroup",
        "DBClusterParameterGroupName",
        "DBClusterParameterGroupArn",
    ),
    _List("sns", "list_topics", "Topics", "AWS::SNS::Topic", arn_field="TopicArn"),
    _List(
        "sns",
        "list_subscriptions",
        "Subscriptions",
        "AWS::SNS::Subscription",
        arn_field="SubscriptionArn",
    ),
    _List(
        "logs",
        "describe_log_groups",
        "logGroups",
        "AWS::Logs::LogGroup",
        "logGroupName",
        "logGroupArn",
        arn_format="logs:{region}:{account}:log-group:{id}",
        created_at_field="creationTime",
    ),
    _List(
        "secretsmanager",
        "list_secrets",
        "SecretList",
        "AWS::SecretsManager::Secret",
        "Name",
        "ARN",
        options={"IncludePlannedDeletion": True},
        created_at_field="CreatedDate",
    ),
    _List(
        "ecr",
        "describe_repositories",
        "repositories",
        "AWS::ECR::Repository",
        "repositoryName",
        "repositoryArn",
        created_at_field="createdAt",
    ),
    _ECS_CLUSTERS,
    _List(
        "ecs",
        "list_task_definitions",
        "taskDefinitionArns",
        "AWS::ECS::TaskDefinition",
        id_prefix="task-definition/",
    ),
    _EKS_CLUSTERS,
    _List(
        "efs",
        "describe_file_systems",
        "FileSystems",
        "AWS::EFS::FileSystem",
        "FileSystemId",
        "FileSystemArn",
        "Name",
        created_at_field="CreationTime",
    ),
    _List(
        "fsx",
        "describe_file_systems",
        "FileSystems",
        "AWS::FSx::FileSystem",
        "FileSystemId",
        "ResourceARN",
        created_at_field="CreationTime",
    ),
    _List(
        "backup",
        "list_backup_vaults",
        "BackupVaultList",
        "AWS::Backup::BackupVault",
        "BackupVaultName",
        "BackupVaultArn",
        created_at_field="CreationDate",
    ),
    _List(
        "backup",
        "list_backup_plans",
        "BackupPlansList",
        "AWS::Backup::BackupPlan",
        "BackupPlanId",
        "BackupPlanArn",
        "BackupPlanName",
        created_at_field="CreationDate",
    ),
    _List(
        "opensearch",
        "list_domain_names",
        "DomainNames",
        "AWS::OpenSearchService::Domain",
        "DomainName",
        arn_format="es:{region}:{account}:domain/{id}",
    ),
    _List(
        "redshift",
        "describe_clusters",
        "Clusters",
        "AWS::Redshift::Cluster",
        "ClusterIdentifier",
        arn_format="redshift:{region}:{account}:cluster:{id}",
        created_at_field="ClusterCreateTime",
    ),
    _List(
        "elasticache",
        "describe_replication_groups",
        "ReplicationGroups",
        "AWS::ElastiCache::ReplicationGroup",
        "ReplicationGroupId",
        "ARN",
        created_at_field="ReplicationGroupCreateTime",
    ),
    _List(
        "elasticache",
        "describe_cache_clusters",
        "CacheClusters",
        "AWS::ElastiCache::CacheCluster",
        "CacheClusterId",
        "ARN",
        created_at_field="CacheClusterCreateTime",
    ),
    _List(
        "firehose",
        "list_delivery_streams",
        "DeliveryStreamNames",
        "AWS::KinesisFirehose::DeliveryStream",
        arn_format="firehose:{region}:{account}:deliverystream/{id}",
        page_token="ExclusiveStartDeliveryStreamName",
        more_results="HasMoreDeliveryStreams",
    ),
    _List(
        "stepfunctions",
        "list_activities",
        "activities",
        "AWS::StepFunctions::Activity",
        "name",
        "activityArn",
        created_at_field="creationDate",
    ),
    _List(
        "ssm",
        "describe_parameters",
        "Parameters",
        "AWS::SSM::Parameter",
        "Name",
        arn_format="ssm:{region}:{account}:parameter/{path_id}",
    ),
    _List(
        "cloudwatch",
        "describe_alarms",
        "MetricAlarms",
        "AWS::CloudWatch::Alarm",
        "AlarmName",
        "AlarmArn",
        options={"AlarmTypes": ["MetricAlarm"]},
    ),
    _List(
        "cloudwatch",
        "describe_alarms",
        "CompositeAlarms",
        "AWS::CloudWatch::CompositeAlarm",
        "AlarmName",
        "AlarmArn",
        options={"AlarmTypes": ["CompositeAlarm"]},
    ),
    _List(
        "cloudtrail",
        "list_trails",
        "Trails",
        "AWS::CloudTrail::Trail",
        "Name",
        "TrailARN",
    ),
    _List(
        "config",
        "describe_config_rules",
        "ConfigRules",
        "AWS::Config::ConfigRule",
        "ConfigRuleName",
        "ConfigRuleArn",
    ),
    _List(
        "glue",
        "get_databases",
        "DatabaseList",
        "AWS::Glue::Database",
        "Name",
        arn_format="glue:{region}:{account}:database/{id}",
        created_at_field="CreateTime",
    ),
    _List(
        "glue",
        "list_jobs",
        "JobNames",
        "AWS::Glue::Job",
        arn_format="glue:{region}:{account}:job/{id}",
    ),
    _List(
        "athena",
        "list_work_groups",
        "WorkGroups",
        "AWS::Athena::WorkGroup",
        "Name",
        arn_format="athena:{region}:{account}:workgroup/{id}",
        page_token="NextToken",
        created_at_field="CreationTime",
    ),
    _List(
        "network-firewall",
        "list_firewalls",
        "Firewalls",
        "AWS::NetworkFirewall::Firewall",
        "FirewallName",
        "FirewallArn",
    ),
)


@dataclass(frozen=True)
class _Scope:
    account: str
    partition: str
    region: str | None
    endpoint: str

    def resource(
        self,
        resource_type: str,
        resource_id: str,
        arn: str | None = None,
        name: str | None = None,
        *,
        created_at: str | None = None,
    ) -> Resource:
        arn_parts = arn.split(":", 5) if arn else []
        region = arn_parts[3] if len(arn_parts) == 6 and arn_parts[3] else self.region
        return Resource(
            account_id=self.account,
            resource_type=resource_type,
            resource_id=resource_id,
            region=region,
            arn=arn,
            name=name,
            sources=("native",),
            created_at=created_at,
        )


def _rows(value: Any, path: tuple[str, ...]) -> Iterator[Any]:
    if isinstance(value, list):
        for item in value:
            yield from _rows(item, path)
    elif not path:
        yield value
    elif isinstance(value, dict) and path[0] in value:
        yield from _rows(value[path[0]], path[1:])


def _items(aws: BaseClient, spec: _List, **filters: Any) -> Iterator[Any]:
    options = {**spec.options, **filters}
    path = tuple(spec.result.split("."))
    if spec.page_token and not aws.can_paginate(spec.operation):
        operation = getattr(aws, spec.operation)
        seen_tokens = set()
        while True:
            response = operation(**options)
            rows = list(_rows(response, path))
            yield from rows
            if spec.more_results and response.get(spec.more_results):
                if not rows:
                    raise PaginationError(
                        message=f"{spec.operation} returned an empty page with more results"
                    )
                token = rows[-1]
            else:
                token = response.get(spec.page_token)
            if not token:
                return
            if token in seen_tokens:
                raise PaginationError(message=f"The {spec.operation} cursor repeated")
            seen_tokens.add(token)
            options[spec.page_token] = token
    else:
        for response in pages(aws, spec.operation, **options):
            yield from _rows(response, path)


_RDS_ENGINE_TYPES = {"docdb": "DocDB", "neptune": "Neptune"}


def _instance_creation_time(instance: dict) -> str | None:
    # The primary network interface is attached at the initial launch.
    for interface in instance.get("NetworkInterfaces", ()):
        attachment = interface.get("Attachment", {})
        if (
            attachment.get("DeviceIndex") == 0
            and attachment.get("NetworkCardIndex", 0) == 0
        ):
            return _format_creation_time(attachment.get("AttachTime"))
    return None


def _resource(
    scope: _Scope, spec: _List, row: Any, *, parent_id: str | None = None
) -> Resource | None:
    fields = row if isinstance(row, dict) else {}
    owner = fields.get("OwnerId") or fields.get("Owner") or fields.get("CatalogId")
    if (
        isinstance(owner, str)
        and owner.isdigit()
        and len(owner) == 12
        and owner != scope.account
    ):
        return None
    if spec.excluded_states:
        field, excluded = spec.excluded_states
        if fields.get(field) in excluded:
            return None

    arn = fields.get(spec.arn_field) if spec.arn_field else None
    if arn and not arn.startswith("arn:"):
        return None
    identifier = fields.get(spec.id_field) if spec.id_field else row
    if spec.id_field is None:
        if isinstance(row, str) and row.startswith("arn:"):
            arn = row
        if arn:
            identifier = arn.split(":", 5)[-1]
    if not isinstance(identifier, str) or not identifier:
        return None
    identifier = identifier.removeprefix(spec.id_prefix)

    if not arn and spec.arn_format:
        suffix = spec.arn_format.format(
            region=scope.region,
            account=scope.account,
            id=identifier,
            path_id=identifier.lstrip("/"),
        )
        arn = f"arn:{scope.partition}:{suffix}"
    if arn:
        arn_parts = arn.split(":", 5)
        if len(arn_parts) != 6 or arn_parts[4] not in {"", scope.account}:
            return None

    name = fields.get(spec.name_field) if spec.name_field else None
    if not name:
        tags = fields.get("Tags", ())
        if isinstance(tags, dict):
            name = tags.get("Name")
        else:
            name = next(
                (tag.get("Value") for tag in tags if tag.get("Key") == "Name"), None
            )
    if not name and (
        not fields or (spec.id_field and spec.id_field.lower().endswith("name"))
    ):
        name = identifier.rsplit("/", 1)[-1] if not fields and arn else identifier

    resource_type = spec.resource_type
    engine_service = _RDS_ENGINE_TYPES.get(fields.get("Engine"))
    if spec.service == "rds" and engine_service:
        resource_type = resource_type.replace("AWS::RDS::", f"AWS::{engine_service}::")
    if parent_id and not arn:
        identifier = f"{parent_id}/{identifier}"

    created_at = None
    if spec.created_at_field:
        created_at = _format_creation_time(
            fields.get(spec.created_at_field), milliseconds=spec.service == "logs"
        )
    elif spec.operation == "describe_instances":
        created_at = _instance_creation_time(fields)
    return scope.resource(resource_type, identifier, arn, name, created_at=created_at)


def _collect(spec: _List, scope: _Scope, session: ClientSession) -> Iterator[Resource]:
    aws = client(session, spec.service, scope.endpoint)
    for row in _items(aws, spec):
        resource = _resource(scope, spec, row)
        if resource is not None:
            yield resource


_NESTED_LISTS = (
    (
        _EVENT_BUSES,
        _List(
            "events",
            "list_rules",
            "Rules",
            "AWS::Events::Rule",
            arn_field="Arn",
            name_field="Name",
            id_prefix="rule/",
        ),
        "EventBusName",
    ),
    (
        _ECS_CLUSTERS,
        _List(
            "ecs",
            "list_services",
            "serviceArns",
            "AWS::ECS::Service",
            id_prefix="service/",
        ),
        "cluster",
    ),
    (
        _EKS_CLUSTERS,
        _List("eks", "list_nodegroups", "nodegroups", "AWS::EKS::Nodegroup"),
        "clusterName",
    ),
    (
        _EKS_CLUSTERS,
        _List("eks", "list_addons", "addons", "AWS::EKS::Addon"),
        "clusterName",
    ),
    (
        _EKS_CLUSTERS,
        _List(
            "eks",
            "list_fargate_profiles",
            "fargateProfileNames",
            "AWS::EKS::FargateProfile",
        ),
        "clusterName",
    ),
    (
        _List(
            "lambda",
            "list_layers",
            "Layers",
            "AWS::Lambda::Layer",
            "LayerName",
            "LayerArn",
        ),
        _List(
            "lambda",
            "list_layer_versions",
            "LayerVersions",
            "AWS::Lambda::LayerVersion",
            arn_field="LayerVersionArn",
            id_prefix="layer:",
            created_at_field="CreatedDate",
        ),
        "LayerName",
    ),
)


def _collect_nested(
    parent: _List, child: _List, parameter: str, scope: _Scope, session: ClientSession
) -> Iterator[Resource | ScanIssue]:
    aws = client(session, child.service, scope.endpoint)
    for row in _items(aws, parent):
        root = _resource(scope, parent, row)
        if root is None:
            continue
        try:
            for item in _items(aws, child, **{parameter: root.resource_id}):
                resource = _resource(scope, child, item, parent_id=root.resource_id)
                if resource is not None:
                    yield resource
        except AWS_ERRORS as exc:
            operation = (
                f"{child.service}.{child.operation}({parameter}={root.resource_id})"
            )
            yield aws_issue("native", scope.region, operation, exc)


def _collect_queues(scope: _Scope, session: ClientSession) -> Iterator[Resource]:
    aws = client(session, "sqs", scope.endpoint)
    for response in pages(aws, "list_queues", MaxResults=1000):
        for url in response.get("QueueUrls", ()):
            pieces = urlsplit(url).path.strip("/").split("/")
            if len(pieces) == 2 and pieces[0] == scope.account:
                name = pieces[1]
                arn = f"arn:{scope.partition}:sqs:{scope.region}:{scope.account}:{name}"
                yield scope.resource("AWS::SQS::Queue", url, arn, name)


def _collect_streams(scope: _Scope, session: ClientSession) -> Iterator[Resource]:
    aws = client(session, "kinesis", scope.endpoint)
    for response in pages(aws, "list_streams"):
        creation_times = {
            stream["StreamName"]: _format_creation_time(
                stream.get("StreamCreationTimestamp")
            )
            for stream in response.get("StreamSummaries", ())
        }
        for name in dict.fromkeys((*response.get("StreamNames", ()), *creation_times)):
            arn = f"arn:{scope.partition}:kinesis:{scope.region}:{scope.account}:stream/{name}"
            yield scope.resource(
                "AWS::Kinesis::Stream",
                name,
                arn,
                name,
                created_at=creation_times.get(name),
            )


def _bucket_region(aws: BaseClient, bucket: str, account: str) -> str:
    try:
        response = aws.head_bucket(Bucket=bucket, ExpectedBucketOwner=account)
    except ClientError as exc:
        # AWS includes the bucket region in HeadBucket error responses as well.
        headers = exc.response.get("ResponseMetadata", {}).get("HTTPHeaders", {})
        region = headers.get("x-amz-bucket-region")
        if not region:
            raise
        return region
    headers = response.get("ResponseMetadata", {}).get("HTTPHeaders", {})
    return response.get("BucketRegion") or headers.get("x-amz-bucket-region") or ""


def _collect_buckets(
    scope: _Scope, selected_regions: frozenset[str], session: ClientSession
) -> Iterator[Resource | ScanIssue]:
    aws = client(session, "s3", scope.endpoint)
    for response in pages(aws, "list_buckets", MaxBuckets=1000):
        for bucket in response.get("Buckets", ()):
            name = bucket["Name"]
            region = bucket.get("BucketRegion")
            if not region:
                operation = f"s3.head_bucket({name})"
                try:
                    region = _bucket_region(aws, name, scope.account)
                    if not region:
                        yield ScanIssue(
                            "native",
                            None,
                            operation,
                            "UnknownBucketRegion",
                            "S3 did not return the bucket's region",
                        )
                except AWS_ERRORS as exc:
                    yield aws_issue("native", None, operation, exc)
            if not region or region in selected_regions:
                yield Resource(
                    account_id=scope.account,
                    resource_type="AWS::S3::Bucket",
                    resource_id=name,
                    region=region or None,
                    arn=f"arn:{scope.partition}:s3:::{name}",
                    name=name,
                    sources=("native",),
                    created_at=_format_creation_time(bucket.get("CreationDate")),
                )


def jobs(
    regions: tuple[str, ...], home_region: str, account_id: str, partition: str
) -> Iterator[Job]:
    global_scope = _Scope(account_id, partition, None, home_region)
    yield Job(
        "native",
        None,
        "s3.list_buckets",
        partial(_collect_buckets, global_scope, frozenset(regions)),
    )
    for spec in _GLOBAL_LISTS:
        yield Job(
            "native",
            None,
            f"{spec.service}.{spec.operation}",
            partial(_collect, spec, global_scope),
        )
    for region in regions:
        scope = _Scope(account_id, partition, region, region)
        for spec in _REGIONAL_LISTS:
            operation = f"{spec.service}.{spec.operation}"
            if alarm_types := spec.options.get("AlarmTypes"):
                operation = f"{operation}({alarm_types[0]})"
            yield Job("native", region, operation, partial(_collect, spec, scope))
        yield Job(
            "native", region, "kinesis.list_streams", partial(_collect_streams, scope)
        )
        for parent, child, parameter in _NESTED_LISTS:
            yield Job(
                "native",
                region,
                f"{child.service}.{child.operation}",
                partial(_collect_nested, parent, child, parameter, scope),
            )
        yield Job("native", region, "sqs.list_queues", partial(_collect_queues, scope))
