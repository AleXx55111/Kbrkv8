"""Built-in fallback guidance per category. Used when no LLM is configured or the runbook search is empty.
These are general SRE practices, not claims about the specific incident."""
from __future__ import annotations

# (min, max) minutes when there is no history for this category
BASELINE_ETA = {
    "resource_exhaustion": (8, 15), "availability": (10, 25), "auth_failure": (10, 30), "data_store": (15, 45),
    "network": (15, 40), "dependency_failure": (10, 30), "performance_degradation": (20, 60),
    "configuration": (10, 25), "unknown": (20, 60),
    # GitHub Actions failures
    "ci_test_failure": (15, 60), "ci_build_error": (10, 40), "ci_dependency": (10, 30), "ci_secret_permission": (10, 30),
    "ci_timeout_flaky": (5, 20), "ci_runner": (5, 30), "ci_workflow_config": (5, 20), "ci_failure": (15, 60),
    "ci_cancelled": (5, 15),
    # deploy (CD) failures
    "cd_approval": (5, 60), "cd_cloud_auth": (10, 40), "cd_artifact": (10, 30), "cd_health": (15, 60), "cd_infra": (20, 90),
    "cd_rollback": (20, 90), "cd_failure": (15, 60), "cd_cancelled": (5, 20), "cd_waiting": (5, 60),
}

PLAYBOOKS: dict[str, dict] = {
    "resource_exhaustion": {
        "immediate": [
            ("Confirm the exhausted resource", "Check pool size, memory or disk usage on the affected service against its limit.", "low"),
            ("Find what is holding the resource", "Look for leaked connections, long-running queries, large allocations or runaway processes.", "low"),
            ("Relieve the pressure", "Restart or recycle the unhealthy instances one at a time, or scale out to add capacity.", "medium"),
            ("Throttle the source of load", "Rate-limit or temporarily disable the heaviest caller or batch job.", "medium"),
        ],
        "auto": [("Scale out the affected service by one or two instances", ["Increase replica/instance count by 1-2", "Wait for health checks to pass", "Watch error rate for 5 minutes"], "Scale back to the previous count")],
        "verify": ["Error rate for this pattern returns to baseline", "Resource usage is below 80% of its limit", "No new events for 10 minutes"],
        "rollback": ["Return to the previous instance count or config if errors increase"],
    },
    "availability": {
        "immediate": [
            ("Check health of the failing service", "Look at instance health, restarts and recent crashes.", "low"),
            ("Check the last deployment", "If the failure began right after a release, prepare to roll back.", "low"),
            ("Restart unhealthy instances", "Recycle failing instances one at a time to restore service.", "medium"),
            ("Fail over or route around", "Shift traffic to healthy instances or a standby if available.", "medium"),
        ],
        "auto": [("Restart unhealthy instances", ["Identify instances failing health checks", "Restart them one at a time", "Confirm each passes health checks before the next"], "Stop restarting and fail over to standby")],
        "verify": ["Health checks pass on all instances", "5xx rate returns to baseline"],
        "rollback": ["Redeploy the previous known-good version"],
    },
    "auth_failure": {
        "immediate": [
            ("Check credential and token expiry", "Verify the failing credential, key or certificate has not expired or been rotated.", "low"),
            ("Check recent permission changes", "Review IAM/role/policy changes made shortly before the first error.", "low"),
            ("Restore access", "Rotate or re-issue the credential, or revert the permission change.", "medium"),
        ],
        "auto": [("Re-issue the expired credential", ["Create a new credential in the secret manager", "Roll it out to the service", "Confirm authentication succeeds"], "Restore the previous credential if still valid")],
        "verify": ["401/403 errors stop", "Dependent calls succeed"],
        "rollback": ["Revert the permission or credential change"],
    },
    "data_store": {
        "immediate": [
            ("Check database health", "Look at connections, locks, replication lag and disk space.", "low"),
            ("Find blocking queries", "Identify long-running transactions or deadlocks and the code path that causes them.", "low"),
            ("Relieve locks safely", "Terminate the blocking session only after confirming it is safe to do so.", "high"),
            ("Protect the data", "Confirm recent backups exist before any corrective write.", "low"),
        ],
        "auto": [],
        "verify": ["Write errors stop", "Replication lag is back to normal"],
        "rollback": ["Restore from backup only as a last resort and with approval"],
    },
    "network": {
        "immediate": [
            ("Check DNS and TLS", "Verify DNS resolution and certificate validity for the failing endpoint.", "low"),
            ("Check network rules", "Review security groups, firewall rules and routes changed recently.", "low"),
            ("Retry through an alternate path", "Use another zone, endpoint or region if available.", "medium"),
        ],
        "auto": [],
        "verify": ["Connections succeed", "Handshake errors stop"],
        "rollback": ["Revert the last network or certificate change"],
    },
    "dependency_failure": {
        "immediate": [
            ("Check the upstream dependency", "Look at the status of the service this one calls and its error rate.", "low"),
            ("Enable fallbacks", "Turn on circuit breakers, cached responses or degraded mode if available.", "medium"),
            ("Tune timeouts and retries", "Make sure retries have back-off so they do not amplify the outage.", "medium"),
            ("Contact the owning team", "Page the owner of the upstream dependency with the evidence.", "low"),
        ],
        "auto": [("Open the circuit breaker for the failing dependency", ["Enable the breaker or fallback flag", "Confirm requests return the degraded response", "Close it once the dependency recovers"], "Disable the flag")],
        "verify": ["Timeouts stop", "Success rate on the dependency call recovers"],
        "rollback": ["Disable the fallback flag"],
    },
    "performance_degradation": {
        "immediate": [
            ("Find the slow component", "Compare latency per service and per endpoint to find where the time goes.", "low"),
            ("Check for resource pressure", "Look at CPU, memory, GC and connection pool metrics.", "low"),
            ("Reduce load", "Scale out or shed non-critical traffic while you investigate.", "medium"),
        ],
        "auto": [],
        "verify": ["p95 latency returns to baseline"],
        "rollback": ["Revert the last deployment or config change if latency started after it"],
    },
    "configuration": {
        "immediate": [
            ("Identify the bad setting", "Compare current configuration against the last known-good version.", "low"),
            ("Revert the change", "Restore the previous configuration and redeploy.", "medium"),
        ],
        "auto": [],
        "verify": ["Service starts and passes health checks"],
        "rollback": ["Reapply the previous configuration"],
    },
    "unknown": {
        "immediate": [
            ("Gather more evidence", "Read the sample logs and check what changed shortly before the first error.", "low"),
            ("Check recent deployments", "A release near the start time is the most common cause.", "low"),
            ("Escalate to the service owner", "Share the incident link and evidence with the owning team.", "low"),
        ],
        "auto": [],
        "verify": ["Error pattern stops appearing"],
        "rollback": ["Roll back the most recent change to the affected service"],
    },
}

_CI_VERIFY = ["Re-run the workflow and confirm the job passes", "The next push to the branch passes CI"]
_CI_ROLLBACK = ["Revert the commit that introduced the failure and re-run CI"]

PLAYBOOKS.update({
    "ci_test_failure": {
        "immediate": [
            ("Read the failing test and its assertion", "Open the job log; note which test failed and what value it expected.", "low"),
            ("Compare with the last passing run", "Look at the files changed since the last green run; the cause is usually there.", "low"),
            ("Reproduce locally", "Run the same test command on the failing commit.", "low"),
            ("Fix the code or the test", "Change whichever is wrong and push; do not skip or delete the test to make CI green.", "medium"),
        ],
        "auto": [], "verify": _CI_VERIFY, "rollback": _CI_ROLLBACK,
    },
    "ci_build_error": {
        "immediate": [
            ("Read the first compiler error", "Later errors are often caused by the first one.", "low"),
            ("Check the changed files", "Compare with the last passing run to find the change that broke the build.", "low"),
            ("Fix and rebuild locally", "Run the same build command before pushing.", "medium"),
        ],
        "auto": [], "verify": _CI_VERIFY, "rollback": _CI_ROLLBACK,
    },
    "ci_dependency": {
        "immediate": [
            ("Find the package that failed", "The log names the package and version that could not be installed or resolved.", "low"),
            ("Check for a new or changed version", "A dependency update or a missing lock file is the usual cause.", "low"),
            ("Pin or fix the version", "Pin the last working version or update the lock file, then re-run.", "medium"),
        ],
        "auto": [], "verify": _CI_VERIFY, "rollback": ["Restore the previous lock file / dependency versions"],
    },
    "ci_secret_permission": {
        "immediate": [
            ("Check the secret or token used by the step", "It may be missing, expired or not available to this branch or fork.", "low"),
            ("Check the workflow permissions", "The 'permissions:' block or the repository settings may not allow this action.", "low"),
            ("Ask a repository admin to fix the secret or permission", "Do not paste secrets into the workflow file or the logs.", "medium"),
        ],
        "auto": [], "verify": _CI_VERIFY, "rollback": ["Restore the previous permissions block"],
    },
    "ci_timeout_flaky": {
        "immediate": [
            ("Check whether it fails every time", "Look at earlier runs of the same job; random failures point to a flaky test or a slow external service.", "low"),
            ("Re-run the failed job once", "A person can re-run it from the GitHub Actions page. LogFix does not re-run jobs.", "low"),
            ("Fix the flaky part", "Add a proper wait, a mock for the external service, or a realistic timeout.", "medium"),
        ],
        "auto": [], "verify": ["The job passes on several runs in a row"], "rollback": _CI_ROLLBACK,
    },
    "ci_runner": {
        "immediate": [
            ("Check the runner", "Disk full, out of memory or a lost runner are infrastructure problems, not code problems.", "low"),
            ("Re-run on a fresh runner", "A person can re-run the job from the GitHub Actions page.", "low"),
            ("Reduce the job's resource use", "Clean caches and build output, or use a larger runner.", "medium"),
        ],
        "auto": [], "verify": _CI_VERIFY, "rollback": ["Return to the previous runner type"],
    },
    "ci_workflow_config": {
        "immediate": [
            ("Open the workflow file", "The error names the line or key that GitHub could not read.", "low"),
            ("Validate the YAML", "Check indentation, action names and versions, and expression syntax.", "low"),
            ("Fix and push the workflow file", "Review the change in a pull request first.", "medium"),
        ],
        "auto": [], "verify": _CI_VERIFY, "rollback": ["Revert the workflow file to the last passing version"],
    },
    "ci_failure": {
        "immediate": [
            ("Read the failing step's log", "Start at the first error line in the failing step.", "low"),
            ("Compare with the last passing run", "Check the files and commits changed since the last green run.", "low"),
            ("Ask the commit author", "They know what the change was meant to do.", "low"),
        ],
        "auto": [], "verify": _CI_VERIFY, "rollback": _CI_ROLLBACK,
    },
})


_CD_VERIFY = ["The deploy job passes", "The service's health check and error rate are normal after the deploy",
              "The version now running is the one you meant to release"]
_CD_ROLLBACK = ["Redeploy the last version that worked (re-run its pipeline or swap the slot back)"]

PLAYBOOKS.update({
    "cd_approval": {
        "immediate": [
            ("Check who must approve", "The environment's protection rules or checks name the approvers; ask one of them.", "low"),
            ("Check the branch and checks rules", "Some environments only accept deploys from certain branches or after other checks pass.", "low"),
            ("Re-run the deploy after approval", "A person re-runs it from GitHub or Azure DevOps. LogFix never approves or re-runs.", "low"),
        ],
        "auto": [], "verify": _CD_VERIFY, "rollback": ["Nothing to roll back: the deploy did not start"],
    },
    "cd_cloud_auth": {
        "immediate": [
            ("Check the cloud sign-in used by the deploy", "An expired secret, a removed federated credential (OIDC) or a wrong service connection is the usual cause.", "low"),
            ("Check the role on the target", "The identity needs a role on the resource it deploys to (for example Website Contributor or AcrPush).", "low"),
            ("Renew or fix the credential", "Ask a cloud admin; never paste keys into the pipeline file or the logs.", "medium"),
        ],
        "auto": [], "verify": _CD_VERIFY, "rollback": ["Restore the previous service connection or role assignment"],
    },
    "cd_artifact": {
        "immediate": [
            ("Find the image or package the deploy wanted", "The log names the tag or file that could not be found or pulled.", "low"),
            ("Check the build that should have made it", "The build stage may have failed, pushed a different tag, or pushed to another registry.", "low"),
            ("Check the pull permission", "The target (App Service, AKS, ECS) needs permission to pull from the registry.", "medium"),
        ],
        "auto": [], "verify": _CD_VERIFY, "rollback": _CD_ROLLBACK,
    },
    "cd_health": {
        "immediate": [
            ("Check whether the old version is still serving", "Slot swaps and rolling updates usually keep it; a straight replace may not.", "low"),
            ("Read the new version's start-up logs", "Crashes at start-up, a missing setting or a bad connection string are the usual cause. Your cloud logs source shows them.", "low"),
            ("Roll back if users are affected", "Redeploy the last good version, then fix forward calmly.", "medium"),
        ],
        "auto": [], "verify": _CD_VERIFY, "rollback": _CD_ROLLBACK,
    },
    "cd_infra": {
        "immediate": [
            ("Read the first infrastructure error", "Terraform, Bicep and CloudFormation name the resource and the reason (quota, conflict, missing resource).", "low"),
            ("Check for a stuck state lock or a manual change", "Someone may have changed the resource by hand, or an earlier run left a lock.", "low"),
            ("Plan before applying again", "Run a plan or what-if and review it before re-applying.", "medium"),
        ],
        "auto": [], "verify": _CD_VERIFY, "rollback": ["Apply the previous infrastructure version"],
    },
    "cd_rollback": {
        "immediate": [
            ("Find out what is running now", "A failed rollback can leave a mix of old and new versions.", "low"),
            ("Stabilise first", "Redeploy one known-good version by hand if needed.", "high"),
            ("Fix the rollback step afterwards", "Test the rollback path in staging so it works next time.", "medium"),
        ],
        "auto": [], "verify": _CD_VERIFY, "rollback": ["Deploy the last known-good version manually"],
    },
    "cd_failure": {
        "immediate": [
            ("Read the failing deploy step's log", "Start at the first error line.", "low"),
            ("Check what is running now", "Confirm whether users still get the previous version.", "low"),
            ("Compare with the last successful deploy", "Look at what changed in the pipeline, the settings and the code since then.", "low"),
        ],
        "auto": [], "verify": _CD_VERIFY, "rollback": _CD_ROLLBACK,
    },
    "cd_cancelled": {
        "immediate": [
            ("Check why it was cancelled", "A newer run, a concurrency rule, an approval timeout or a person stopped it.", "low"),
            ("Check what is running now", "A deploy stopped halfway can leave some servers on the new version.", "low"),
            ("Re-run the deploy if it is still needed", "A person re-runs it; LogFix does not.", "low"),
        ],
        "auto": [], "verify": _CD_VERIFY, "rollback": _CD_ROLLBACK,
    },
    "cd_waiting": {
        "immediate": [
            ("Tell the approvers", "The deploy is held at an environment approval; the reviewers are listed on the incident.", "low"),
            ("Decide: approve or reject", "Leaving it waiting blocks the next releases on that environment.", "low"),
        ],
        "auto": [], "verify": ["The deploy was approved and finished, or was rejected on purpose"], "rollback": ["Nothing to roll back"],
    },
    "ci_cancelled": {
        "immediate": [
            ("Check why the run was cancelled", "A newer push usually cancels the older run; that is normal.", "low"),
            ("Re-run it if the result is still needed", "A person re-runs it from the pipeline page.", "low"),
        ],
        "auto": [], "verify": _CI_VERIFY, "rollback": ["Nothing to roll back"],
    },
})
