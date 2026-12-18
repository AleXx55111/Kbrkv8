"""Deploy (CD) rules shared by the GitHub Actions and Azure DevOps sources.

A failed job is a *deploy* when its pipeline, job or steps look like a release to an environment: names such as
deploy, release or rollout, or steps such as azure/webapps-deploy, kubectl rollout, helm upgrade or terraform apply.
An admin can also list the deploy workflows or pipelines by name, which then replaces the guess.
Deploy failures get their own categories, so the advice is about environments, cloud sign-in and health checks
instead of tests and compilers."""
from __future__ import annotations

import re

CD_LABELS = {
    "cd_approval": "CD: Approval or protection rule",
    "cd_cloud_auth": "CD: Cloud sign-in or permission",
    "cd_artifact": "CD: Image or package missing",
    "cd_health": "CD: Health check failed after deploy",
    "cd_infra": "CD: Infrastructure change failed",
    "cd_rollback": "CD: Rollback failed",
    "cd_failure": "CD: Other deploy failure",
    "cd_cancelled": "CD: Deploy cancelled",
    "cd_waiting": "CD: Waiting for approval",
    "ci_cancelled": "CI: Run cancelled",
}

# Order matters: on a tie the earlier (more specific) rule wins.
CD_RULES: list[tuple[str, re.Pattern]] = [
    ("cd_approval", re.compile(
        r"environment protection|protection rules? (were )?not (met|satisfied)|required reviewers?|waiting for (approval|review)|"
        r"deployment (was )?rejected|approval (was )?rejected|approval timed out|not allowed to deploy|"
        r"branch .{0,60} is not allowed|checks? (failed|timed out) (for|on) (the )?environment|exclusive lock", re.I)),
    ("cd_rollback", re.compile(
        r"rollback (failed|did not complete)|failed to roll ?back|could not roll ?back|UPDATE_ROLLBACK_FAILED|rollback_failed", re.I)),
    ("cd_cloud_auth", re.compile(
        r"AADSTS\d+|login failed|az(ure)? login (failed|error)|no subscriptions? (were )?found|could not assume role|"
        r"AssumeRoleWithWebIdentity|not authorized to perform|AuthorizationFailed|does not have authorization|"
        r"AccessDenied|access denied|credentials? (could not|were not) (be )?(found|loaded)|invalid_grant|"
        r"unable to (get|acquire) (an )?(access )?token|permission .{0,40} denied on resource|failed to authenticate|"
        r"federated (identity|credential)|service connection .{0,60}(could not|not) (be )?(found|authori[sz]ed)", re.I)),
    ("cd_artifact", re.compile(
        r"ImagePullBackOff|ErrImagePull|manifest unknown|not found: manifest|repository does not exist|pull access denied|"
        r"requested access to the resource is denied|artifact .{0,40}not found|unable to find (the )?artifact|no such image|"
        r"failed to pull image|could not find (the )?package|no package found|package .{0,40} not found", re.I)),
    ("cd_health", re.compile(
        r"health ?check|readiness probe|liveness probe|smoke tests? (failed|did not pass)|exceeded its progress deadline|"
        r"rollout status|timed out waiting for the condition|CrashLoopBackOff|did not respond to HTTP pings|site failed to start|"
        r"container .{0,40}(failed to start|exited)|application error|502 bad gateway|503 service unavailable|"
        r"warm ?up .{0,20}(failed|timed out)|(did not become|is not) (healthy|ready)", re.I)),
    ("cd_infra", re.compile(
        r"terraform|bicep|arm template|InvalidTemplate|DeploymentFailed|cloudformation|stack .{0,40}(failed|rollback)|"
        r"QuotaExceeded|quota .{0,30}exceeded|ResourceNotFound|resource group .{0,40} could not be found|"
        r"error acquiring the state lock|already exists|\bconflict\b|helm .{0,30}(failed|error)|error: (creating|updating|deleting)|"
        r"insufficient (capacity|quota)", re.I)),
]

DEPLOY_NAME = re.compile(r"(?<![a-z])(deploy\w*|release|rollout|publish|promote|cd|delivery|ship|prod|production|staging)(?![a-z])", re.I)
BUILD_NAME = re.compile(r"(?<![a-z])(build|test|tests|lint|unit|check|checks|compile|ci|verify|scan|e2e)(?![a-z])", re.I)
DEPLOY_STEP = re.compile(
    r"azure/(webapps|functions|container-apps|aks|k8s)[-\w]*deploy|azure/arm-deploy|azure/login|AzureWebApp|AzureFunctionApp|"
    r"AzureRmWebAppDeployment|AzureContainerApps|KubernetesManifest|HelmDeploy|AzureResourceManagerTemplateDeployment|"
    r"aws-actions/(amazon-ecs-deploy|configure-aws-credentials)|google-github-actions/(deploy|auth)|"
    r"kubectl (apply|rollout|set image)|helm (upgrade|install)|terraform apply|az (webapp|containerapp|functionapp|deployment)|"
    r"serverless deploy|cdk deploy|flyctl deploy|netlify deploy|vercel (deploy|--prod)", re.I)


def detect_cd_category(text: str) -> str:
    best, best_n = "cd_failure", 0
    for cat, rx in CD_RULES:
        n = len(rx.findall(text or ""))
        if n > best_n:
            best, best_n = cat, n
    return best


def names_list(v) -> list[str]:
    if isinstance(v, list):
        return [str(x).strip().lower() for x in v if str(x).strip()]
    return [x.strip().lower() for x in str(v or "").replace("\n", ",").split(",") if x.strip()]


def is_deploy(pipeline: str, job: str, steps: list[str], deploy_names: list[str]) -> bool:
    """deploy_names (lower case) set by an admin replaces the guess: only those pipelines or workflows count."""
    p = (pipeline or "").lower()
    if deploy_names:
        short = p.rsplit("/", 1)[-1]
        return any(n == p or n == short or n == (job or "").lower() for n in deploy_names)
    if DEPLOY_NAME.search(job or ""):
        return True
    if any(DEPLOY_STEP.search(s or "") for s in steps or []):
        return True
    if BUILD_NAME.search(job or ""):      # a "test" job inside a "CI/CD" workflow is still a build job
        return False
    return bool(DEPLOY_NAME.search(pipeline or ""))
