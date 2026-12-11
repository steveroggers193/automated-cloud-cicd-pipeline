from unittest.mock import call, patch

import pytest

from scripts import deploy


@pytest.fixture
def environment():
    return {
        "EnvironmentId": "e-example",
        "CNAME": "example.elasticbeanstalk.com",
        "Status": "Ready",
        "Health": "Green",
        "HealthStatus": "Ok",
        "VersionLabel": "candidate",
    }


def test_health_rejects_mixed_instance_versions(environment):
    instances = [
        {"HealthStatus": "Ok", "Deployment": {"VersionLabel": version, "Status": "Deployed"}}
        for version in ["candidate", "previous"]
    ]
    with (
        patch.object(deploy, "aws", return_value={"InstanceHealthList": instances}),
        patch.object(deploy, "urlopen") as probe,
    ):
        assert not deploy.release_is_healthy(environment, "candidate")
        probe.assert_not_called()


def test_health_rejects_stale_public_response(environment):
    instance = {
        "HealthStatus": "Ok",
        "Deployment": {"VersionLabel": "candidate", "Status": "Deployed"},
    }
    with (
        patch.object(deploy, "aws", return_value={"InstanceHealthList": [instance]}),
        patch.object(deploy, "urlopen") as probe,
    ):
        response = probe.return_value.__enter__.return_value
        response.read.return_value = b'{"status": "ok", "version": "previous"}'
        response.status = 200
        assert not deploy.release_is_healthy(environment, "candidate")
        response.read.return_value = b'{"status": "ok", "version": "candidate"}'
        assert deploy.release_is_healthy(environment, "candidate")


def test_successful_deploy_uses_candidate(environment):
    with (
        patch.object(deploy, "update_environment") as update,
        patch.object(deploy, "wait_for_environment", return_value=environment) as wait,
    ):
        deploy.activate("app", "web", "candidate", "previous")
    update.assert_called_once_with("web", "candidate")
    wait.assert_called_once_with("app", "web", version="candidate")


def test_failed_deploy_reapplies_previous_version_after_partial_rollout(environment):
    previous = dict(environment, VersionLabel="previous")
    with (
        patch.object(deploy, "update_environment") as update,
        patch.object(deploy, "release_is_healthy", return_value=False),
        patch.object(
            deploy,
            "wait_for_environment",
            side_effect=[deploy.DeploymentError("unhealthy"), previous, previous],
        ) as wait,
        pytest.raises(deploy.DeploymentError, match="Verified healthy release previous"),
    ):
        deploy.activate("app", "web", "candidate", "previous")
    assert update.call_args_list == [call("web", "candidate"), call("web", "previous")]
    assert wait.call_args_list[-1] == call("app", "web", version="previous")


def test_failed_rollback_surfaces_recovery_error(environment):
    with (
        patch.object(deploy, "update_environment"),
        patch.object(deploy, "release_is_healthy", return_value=False),
        patch.object(
            deploy,
            "wait_for_environment",
            side_effect=[
                deploy.DeploymentError("unhealthy"),
                environment,
                deploy.DeploymentError("still unhealthy"),
            ],
        ),
        pytest.raises(deploy.DeploymentError, match="Could not verify recovery to previous"),
    ):
        deploy.activate("app", "web", "candidate", "previous")
