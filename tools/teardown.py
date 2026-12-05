"""Complete removal of the project's AWS footprint: `./project infra destroy-all`.

Terraform removes everything it created (`infra down` per environment, `release-down` for
the account-level stack). A few things are created outside Terraform and would otherwise
keep costing money or block a destroy, so they are removed here:

- ECR images pushed by releases (repositories are not force-deleted);
- the evidence bucket's objects, only when asked (`--delete-evidence`);
- each environment's release pointer (/cmpe273-optimizer/<env>/release);
- task definition revisions registered by `./project release deploy`;
- manual database snapshots taken by `./project ops snapshot`;
- log groups that AWS services create on their own (Container Insights, Lambda);
- the Terraform state bucket and lock table, only when asked (`--delete-state`).

`leftovers` lists anything still carrying the project's tag or name afterwards, so the
operator can confirm the account is clean.
"""

PROJECT = "cmpe273-optimizer"
REPOSITORIES = tuple(f"{PROJECT}/{name}" for name in ("app", "compiler", "prometheus", "grafana"))


def _chunks(items, size):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def empty_bucket(s3, bucket, log=print):
    """Delete every object version and delete marker; returns how many were removed."""
    removed = 0
    paginator = s3.get_paginator("list_object_versions")
    try:
        pages = list(paginator.paginate(Bucket=bucket))
    except s3.exceptions.NoSuchBucket:
        return 0
    keys = []
    for page in pages:
        for entry in page.get("Versions", []) + page.get("DeleteMarkers", []):
            keys.append({"Key": entry["Key"], "VersionId": entry["VersionId"]})
    for chunk in _chunks(keys, 1000):
        s3.delete_objects(Bucket=bucket, Delete={"Objects": chunk, "Quiet": True})
        removed += len(chunk)
    log(f"S3 {bucket}: {removed} object versions removed")
    return removed


def empty_repositories(ecr, repositories=REPOSITORIES, log=print):
    removed = 0
    for repository in repositories:
        try:
            images = []
            for page in ecr.get_paginator("list_images").paginate(repositoryName=repository):
                images += page["imageIds"]
        except ecr.exceptions.RepositoryNotFoundException:
            continue
        # Multi-arch indexes reference platform images; delete by digest, deduplicated.
        digests = sorted({image["imageDigest"] for image in images})
        for chunk in _chunks(digests, 100):
            ecr.batch_delete_image(
                repositoryName=repository, imageIds=[{"imageDigest": d} for d in chunk]
            )
        removed += len(digests)
        log(f"ECR {repository}: {len(digests)} images removed")
    return removed


def delete_parameters(ssm, names, log=print):
    removed = []
    for name in names:
        try:
            ssm.delete_parameter(Name=name)
        except ssm.exceptions.ParameterNotFound:
            continue
        removed.append(name)
        log(f"SSM {name}: removed")
    return removed


def remove_task_definitions(ecs, family_prefix, log=print):
    """Deregister and delete every revision whose family starts with ``family_prefix``."""
    arns = []
    for status in ("ACTIVE", "INACTIVE"):
        paginator = ecs.get_paginator("list_task_definitions")
        for page in paginator.paginate(familyPrefix=family_prefix, status=status):
            arns += [(arn, status) for arn in page["taskDefinitionArns"]]
    for arn, status in arns:
        if status == "ACTIVE":
            ecs.deregister_task_definition(taskDefinition=arn)
    every = [arn for arn, _ in arns]
    for chunk in _chunks(every, 10):
        ecs.delete_task_definitions(taskDefinitions=chunk)
    if every:
        log(f"ECS task definitions {family_prefix}*: {len(every)} revisions removed")
    return len(every)


def delete_manual_snapshots(rds, instance_prefix, log=print):
    removed = []
    paginator = rds.get_paginator("describe_db_snapshots")
    for page in paginator.paginate(SnapshotType="manual"):
        for snapshot in page["DBSnapshots"]:
            identifier = snapshot["DBSnapshotIdentifier"]
            if snapshot.get("DBInstanceIdentifier", "").startswith(
                instance_prefix
            ) or identifier.startswith(instance_prefix):
                rds.delete_db_snapshot(DBSnapshotIdentifier=identifier)
                removed.append(identifier)
                log(f"RDS snapshot {identifier}: removed")
    return removed


def delete_log_groups(logs, prefixes, log=print):
    removed = []
    for prefix in prefixes:
        paginator = logs.get_paginator("describe_log_groups")
        for page in paginator.paginate(logGroupNamePrefix=prefix):
            for group in page["logGroups"]:
                logs.delete_log_group(logGroupName=group["logGroupName"])
                removed.append(group["logGroupName"])
                log(f"CloudWatch Logs {group['logGroupName']}: removed")
    return removed


def environment_cleanup(session, environment, log=print):
    """What an environment leaves behind outside Terraform, after `infra down`."""
    name = f"{PROJECT}-{environment}"
    return {
        "parameters": delete_parameters(
            session.client("ssm"), [f"/{PROJECT}/{environment}/release"], log
        ),
        "task_definitions": remove_task_definitions(session.client("ecs"), name, log),
        "snapshots": delete_manual_snapshots(session.client("rds"), name, log),
        "log_groups": delete_log_groups(
            session.client("logs"),
            [
                f"/aws/ecs/containerinsights/{name}/",
                f"/aws/lambda/{name}-",
                f"/{PROJECT}/{environment}/",
            ],
            log,
        ),
    }


def delete_state_storage(s3, dynamodb, backend, log=print):
    """Remove the Terraform state bucket (every version) and the lock table."""
    empty_bucket(s3, backend["bucket"], log)
    try:
        s3.delete_bucket(Bucket=backend["bucket"])
        log(f"S3 {backend['bucket']}: bucket removed")
    except s3.exceptions.NoSuchBucket:
        pass
    try:
        dynamodb.delete_table(TableName=backend["dynamodb_table"])
        log(f"DynamoDB {backend['dynamodb_table']}: table removed")
    except dynamodb.exceptions.ResourceNotFoundException:
        pass


def leftovers(session, backend=None):
    """Everything in the region that still carries the project's tag or name.

    ``backend`` (the kept Terraform state bucket and lock table) is not reported.
    """
    kept = []
    if backend:
        kept = [f":::{backend['bucket']}", f":table/{backend['dynamodb_table']}"]
    found = {}
    tagging = session.client("resourcegroupstaggingapi")
    arns = []
    for page in tagging.get_paginator("get_resources").paginate(
        TagFilters=[{"Key": "Project", "Values": [PROJECT]}]
    ):
        arns += [item["ResourceARN"] for item in page["ResourceTagMappingList"]]
    # Pending-deletion KMS keys keep their tags but cost nothing and cannot be removed.
    kms = session.client("kms")
    live = []
    for arn in arns:
        if ":kms:" in arn and ":key/" in arn:
            state = kms.describe_key(KeyId=arn)["KeyMetadata"]["KeyState"]
            if state == "PendingDeletion":
                continue
        if any(arn.endswith(suffix) for suffix in kept):
            continue
        live.append(arn)
    if live:
        found["tagged"] = sorted(live)

    ecr = session.client("ecr")
    repositories = [
        repository["repositoryName"]
        for page in ecr.get_paginator("describe_repositories").paginate()
        for repository in page["repositories"]
        if repository["repositoryName"].startswith(f"{PROJECT}/")
    ]
    if repositories:
        found["ecr_repositories"] = repositories

    ssm = session.client("ssm")
    parameters = [
        parameter["Name"]
        for page in ssm.get_paginator("get_parameters_by_path").paginate(
            Path=f"/{PROJECT}/", Recursive=True
        )
        for parameter in page["Parameters"]
    ]
    if parameters:
        found["ssm_parameters"] = sorted(parameters)

    logs = session.client("logs")
    groups = []
    for prefix in (
        f"/{PROJECT}/",
        f"/aws/ecs/containerinsights/{PROJECT}-",
        f"/aws/lambda/{PROJECT}-",
    ):
        for page in logs.get_paginator("describe_log_groups").paginate(logGroupNamePrefix=prefix):
            groups += [group["logGroupName"] for group in page["logGroups"]]
    if groups:
        found["log_groups"] = sorted(groups)

    rds = session.client("rds")
    snapshots = [
        snapshot["DBSnapshotIdentifier"]
        for page in rds.get_paginator("describe_db_snapshots").paginate(SnapshotType="manual")
        for snapshot in page["DBSnapshots"]
        if snapshot["DBSnapshotIdentifier"].startswith(PROJECT)
        or snapshot.get("DBInstanceIdentifier", "").startswith(PROJECT)
    ]
    if snapshots:
        found["db_snapshots"] = sorted(snapshots)
    return found
