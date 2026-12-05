"""Every physical name: ``team-assistant-<env>-<component>``, adapted to each service's rules.

An environment name has at most 15 characters: the Runtime and Memory names (limit 48) stay valid.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

PROJECT = "team-assistant"

CDK_QUALIFIER = "teamasst"
TOOLKIT_STACK = "TeamAssistantToolkit"
POLICIES_STACK = "team-assistant-cdk-policies"
EXECUTION_POLICIES = (
    "TeamAssistantCdkExecution",
    "TeamAssistantCdkExecutionRoles",
    "TeamAssistantCdkExecutionGateway",
    "TeamAssistantCdkExecutionWeb",
    "TeamAssistantCdkExecutionGuardrail",
    "TeamAssistantCdkExecutionMemoryGateway",
)
BOUNDARY_POLICY_PREFIX = "TeamAssistantCdkPermissionsBoundary-"
BOOTSTRAP_PARAMETER = f"/cdk-bootstrap/{CDK_QUALIFIER}/version"
ROLE_PATH = "/team-assistant/"
# The gateway's one target, the Runtime. The name is unique only inside a gateway, so it needs
# no environment; it is a part of the address clients call (<gateway>/<target>/invocations).
GATEWAY_TARGET = "agent"

_ENV = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")
_ENV_MAX = 15
_ACCOUNT = re.compile(r"[0-9]{12}")
# Keeps the login domain and the bucket name unique without the account id, which the browser
# would otherwise show in the login address.
_LOGIN_SUFFIX = re.compile(r"[0-9a-f]{8}")


def validate_env(env: str) -> str:
    """Return ``env`` when it is a valid environment name; raise ValueError otherwise."""
    if not _ENV.fullmatch(env) or len(env) > _ENV_MAX:
        raise ValueError(
            f"invalid ENV '{env}': lowercase letters and digits with single inner hyphens, "
            f"starting with a letter, at most {_ENV_MAX} characters (e.g. dev, qa-2)"
        )
    # Permissions name the gateways as team-assistant-<env>-gateway-* and -memory-*: a gateway
    # of an environment "<env>-gateway-x" would match the pattern of environment "<env>".
    for part in ("gateway", "memory"):
        if part in env.split("-"):
            raise ValueError(
                f"invalid ENV '{env}': no part of the name may be '{part}' (the name would "
                "match another environment's gateway permissions)"
            )
    return env


@dataclass(frozen=True)
class Names:
    env: str
    account: str
    region: str
    stack: str
    runtime: str
    memory: str
    user_pool: str
    domain_prefix: str
    boundary_policy: str
    boundary_stack: str
    github_provider: str
    github_secret: str
    exchange_provider: str
    exchange_secret: str
    audience: str
    gateway: str
    memory_gateway: str
    policy_engine: str
    token_claims: str
    memory_guard: str
    web_bucket: str
    guardrail: str


def names(env: str, account: str, region: str, login_suffix: str) -> Names:
    validate_env(env)
    if not _ACCOUNT.fullmatch(account):
        raise ValueError("invalid account: expected 12 digits")
    if not _LOGIN_SUFFIX.fullmatch(login_suffix):
        raise ValueError(
            "invalid login suffix: expected 8 lowercase hexadecimal characters "
            "(LOGIN_SUFFIX_<env> in local.mk; make one with: openssl rand -hex 4)"
        )
    snake = env.replace("-", "_")
    return Names(
        env=env,
        account=account,
        region=region,
        stack=f"TeamAssistant-{env}",
        runtime=f"team_assistant_{snake}_runtime",
        memory=f"team_assistant_{snake}_memory",
        user_pool=f"{PROJECT}-{env}-users",
        domain_prefix=f"ta-{env}-{login_suffix}",
        boundary_policy=f"{BOUNDARY_POLICY_PREFIX}{env}",
        boundary_stack=f"{PROJECT}-{env}-boundary",
        github_provider=f"{PROJECT}-{env}-github",
        github_secret=f"{PROJECT}/{env}/github",
        exchange_provider=f"{PROJECT}-{env}-exchange",
        exchange_secret=f"{PROJECT}/{env}/exchange",
        audience=f"https://{PROJECT}-{env}.agent",
        gateway=f"{PROJECT}-{env}-gateway",
        memory_gateway=f"{PROJECT}-{env}-memory",
        policy_engine=f"team_assistant_{snake}_memory",
        token_claims=f"{PROJECT}-{env}-token-claims",
        memory_guard=f"{PROJECT}-{env}-memory-guard",
        web_bucket=f"ta-{env}-web-{login_suffix}",
        guardrail=f"{PROJECT}-{env}-guardrail",
    )
