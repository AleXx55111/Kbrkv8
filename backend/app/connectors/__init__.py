"""Connector factory: (source row, decrypted secrets) -> Connector."""
from __future__ import annotations

import json

from .base import Connector, ConnectorError

# Sources whose records are failed pipeline jobs (CI/CD), not application logs.
CI_CLOUDS = ("github", "azure_devops")


def build_connector(source: dict, secrets: dict) -> Connector:
    cfg = source.get("config") or {}
    if isinstance(cfg, str):
        cfg = json.loads(cfg or "{}")
    cloud = source["cloud"]
    if cloud == "aws":
        from .aws import AwsConnector
        return AwsConnector(cfg, secrets)
    if cloud == "azure":
        from .azure import AzureConnector
        return AzureConnector(cfg, secrets)
    if cloud == "gcp":
        from .gcp import GcpConnector
        return GcpConnector(cfg, secrets)
    if cloud == "demo":
        from .demo import DemoConnector
        return DemoConnector(cfg, secrets)
    if cloud == "github":
        from .github_actions import GithubActionsConnector
        return GithubActionsConnector(cfg, secrets)
    if cloud == "azure_devops":
        from .azure_devops import AzureDevOpsConnector
        return AzureDevOpsConnector(cfg, secrets)
    if cloud == "grafana":
        raise ConnectorError("config", "This source only receives Grafana alerts. There is nothing to collect or test.")
    raise ConnectorError("config", f"Unknown cloud: {cloud}")
