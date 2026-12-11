import json
import os
import subprocess
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from scripts.package import package

DEPLOY_TIMEOUT = 35 * 60
READY_TIMEOUT = 20 * 60
POLL_INTERVAL = 15


class DeploymentError(RuntimeError):
    pass


def aws(service: str, operation: str, *args: str) -> dict:
    result = subprocess.run(
        ["aws", service, operation, *args, "--output", "json", "--no-cli-pager"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode:
        raise DeploymentError(f"{service} {operation}: {result.stderr.strip()}")
    return json.loads(result.stdout or "{}")


def describe_environment(application: str, environment: str) -> dict:
    result = aws(
        "elasticbeanstalk",
        "describe-environments",
        "--application-name",
        application,
        "--environment-names",
        environment,
    )
    if not result["Environments"]:
        raise DeploymentError(f"Environment {environment} was not found in {application}")
    return result["Environments"][0]


def release_is_healthy(state: dict, version: str) -> bool:
    if (
        state.get("Status") != "Ready"
        or state.get("Health") != "Green"
        or state.get("HealthStatus") != "Ok"
        or state.get("VersionLabel") != version
    ):
        return False

    result = aws(
        "elasticbeanstalk",
        "describe-instances-health",
        "--environment-id",
        state["EnvironmentId"],
        "--attribute-names",
        "Deployment",
        "HealthStatus",
    )
    instances = result.get("InstanceHealthList", [])
    if not instances or any(
        instance.get("HealthStatus") != "Ok"
        or (instance.get("Deployment") or {}).get("VersionLabel") != version
        or (instance.get("Deployment") or {}).get("Status") != "Deployed"
        for instance in instances
    ):
        return False

    try:
        with urlopen(f"http://{state['CNAME']}/health", timeout=10) as response:
            payload = json.load(response)
            return (
                response.status == 200
                and payload.get("status") == "ok"
                and (payload.get("version") == version)
            )
    except (URLError, OSError, ValueError, AttributeError):
        return False


def update_environment(environment: str, version: str) -> None:
    print(f"Requesting version {version}", flush=True)
    aws(
        "elasticbeanstalk",
        "update-environment",
        "--environment-name",
        environment,
        "--version-label",
        version,
    )


def wait_for_environment(
    application: str,
    environment: str,
    *,
    version: str | None = None,
    timeout: int = DEPLOY_TIMEOUT,
) -> dict:
    deadline = time.monotonic() + timeout
    last_status = None
    while time.monotonic() < deadline:
        state = describe_environment(application, environment)
        status = (state["Status"], state.get("HealthStatus"), state.get("VersionLabel"))
        if status != last_status:
            print(
                f"{environment}: status={status[0]} health={status[1]} version={status[2]}",
                flush=True,
            )
            last_status = status
        if status[0] in {"Terminating", "Terminated"}:
            raise DeploymentError(f"Environment is {status[0]}")
        if version is None and status[0] == "Ready":
            return state
        if version is not None and release_is_healthy(state, version):
            return state
        time.sleep(POLL_INTERVAL)
    target = version or "a ready environment"
    raise DeploymentError(f"Timed out waiting for {target}: {last_status}")


def activate(application: str, environment: str, version: str, previous: str) -> None:
    try:
        update_environment(environment, version)
        wait_for_environment(application, environment, version=version)
    except (DeploymentError, subprocess.TimeoutExpired) as deployment_error:
        print(f"Deployment failed: {deployment_error}", flush=True)
        try:
            state = wait_for_environment(application, environment, timeout=READY_TIMEOUT)
            if state["VersionLabel"] not in {version, previous}:
                raise DeploymentError(f"Unexpected active release: {state['VersionLabel']}")
            if not release_is_healthy(state, previous):
                update_environment(environment, previous)
                wait_for_environment(application, environment, version=previous)
        except (DeploymentError, subprocess.TimeoutExpired) as rollback_error:
            raise DeploymentError(
                f"Could not verify recovery to {previous}: {rollback_error}"
            ) from deployment_error
        raise DeploymentError(f"Deployment failed. Verified healthy release {previous}.") from None


def deploy(application: str, environment: str, bucket: str, version: str, commit: str) -> None:
    state = wait_for_environment(application, environment, timeout=300)
    previous = state["VersionLabel"]
    wait_for_environment(application, environment, version=previous, timeout=300)

    archive = Path("dist") / f"{version}.zip"
    package(archive, version, commit)
    key = f"releases/{archive.name}"
    aws(
        "s3api",
        "put-object",
        "--bucket",
        bucket,
        "--key",
        key,
        "--body",
        str(archive),
        "--if-none-match",
        "*",
    )
    aws(
        "elasticbeanstalk",
        "create-application-version",
        "--application-name",
        application,
        "--version-label",
        version,
        "--description",
        f"Git commit {commit}",
        "--source-bundle",
        f"S3Bucket={bucket},S3Key={key}",
    )
    activate(application, environment, version, previous)
    print(f"Verified {version} at http://{state['CNAME']}/health", flush=True)


if __name__ == "__main__":
    sha = os.environ["GITHUB_SHA"]
    label = f"git-{sha[:12]}-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    try:
        deploy(
            os.environ["EB_APPLICATION"],
            os.environ["EB_ENVIRONMENT"],
            os.environ["ARTIFACT_BUCKET"],
            label,
            sha,
        )
    except (DeploymentError, subprocess.TimeoutExpired) as error:
        raise SystemExit(str(error)) from None
