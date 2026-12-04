"""Agent settings from config/agent.toml."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "agent.toml"
# Limits of AgentCore Memory for event expiry (aws-cdk-lib 2.275.0, memory/memory.js).
EXPIRY_DAYS_MIN, EXPIRY_DAYS_MAX = 7, 365
_TOP_LEVEL = {"model_id", "max_output_tokens", "memory", "tracing"}
_TRACING = {"enabled"}
_MEMORY = {"event_expiry_days", "max_preferences", "facts_top_k", "summaries_top_k"}
MAX_PREFERENCES = 100
# The largest topK that RetrieveMemoryRecords accepts.
TOP_K_LIMIT = 100
TOP_K_DEFAULT = 5
# Strands ``limits``: a turn is one model call and the tool calls it asks for.
MAX_TURNS = 6
# The guardrail reads the whole message and counts it in units of 1,000 characters.
MAX_PROMPT_CHARS = 10_000

# The listener of make chat (scripts/chat.py); make deploy registers it on the agent's
# workload identity.
GITHUB_RETURN_URL = "http://localhost:8977/github/callback"
# The request names its client; the address always comes from here, so a request cannot send
# a consent elsewhere.
WEB_LOCAL_RETURN_URL = "http://localhost:5173/callback.html"
CLIENTS = ("cli", "web", "web-local")


def return_url(client: object, web_url: str) -> str:
    """The GitHub return URL for the request's client; ValueError for an unknown one."""
    if client is None or client == "cli":
        return GITHUB_RETURN_URL
    if client == "web-local":
        return WEB_LOCAL_RETURN_URL
    if client == "web":
        return f"{web_url.rstrip('/')}/callback.html"
    raise ValueError(f"unknown client; expected one of {', '.join(CLIENTS)}")


# Here, not in memory.py: the CDK app imports this module and has no bedrock-agentcore package.
# The leading and trailing slash keep one actor's prefix from matching another's.
NAMESPACES = {
    "preferences": "/preferences/{actorId}/",
    "facts": "/facts/{actorId}/",
    "summaries": "/summaries/{actorId}/{sessionId}/",
}

# Part of the address the agent calls (<gateway>/<target>/memories/...) and of the access
# rules' names.
MEMORY_TARGET = "memory"
# The Memory gateway compares a request's namespace with these access-token claims
# (docs/adr/0008).
TOKEN_CLAIMS = {
    "preferences": "memory_preferences",
    "facts": "memory_facts",
    "summaries": "memory_summaries",
}


def claim_templates() -> dict[str, str]:
    """Each claim of TOKEN_CLAIMS with its namespace template; for summaries the part every
    session shares. ValueError for a template without {actorId} or with more."""
    templates = {}
    for strategy, claim in TOKEN_CLAIMS.items():
        prefix, _, rest = NAMESPACES[strategy].partition("{sessionId}")
        only_actor = "{actorId}" in prefix and "{" not in prefix.replace("{actorId}", "")
        if not only_actor or rest not in ("", "/"):
            raise ValueError(f"the {strategy} namespace must hold {{actorId}} and no more")
        templates[claim] = prefix
    return templates


def claim_namespaces(actor: str) -> dict[str, str]:
    """Each claim of TOKEN_CLAIMS with this actor's namespace."""
    return {claim: path.replace("{actorId}", actor) for claim, path in claim_templates().items()}


@dataclass(frozen=True)
class AgentConfig:
    model_id: str
    max_output_tokens: int
    event_expiry_days: int
    tracing: bool = False
    max_preferences: int = 0
    facts_top_k: int = TOP_K_DEFAULT
    summaries_top_k: int = TOP_K_DEFAULT


def load_config(path: Path = DEFAULT_PATH) -> AgentConfig:
    """Read and check the settings. ValueError names the key that is wrong."""
    data = tomllib.loads(path.read_text())
    memory = data.get("memory", {})
    # A misspelled key would otherwise be ignored and the default silently used.
    unknown = sorted(set(data) - _TOP_LEVEL) + sorted(f"memory.{k}" for k in set(memory) - _MEMORY)
    unknown += sorted(f"tracing.{k}" for k in set(data.get("tracing", {})) - _TRACING)
    if unknown:
        raise ValueError(f"unknown key(s) in {path.name}: {', '.join(unknown)}")
    model_id = data.get("model_id")
    if not isinstance(model_id, str) or not model_id:
        raise ValueError("model_id must be a non-empty string")
    max_output_tokens = data.get("max_output_tokens")
    if type(max_output_tokens) is not int or max_output_tokens <= 0:
        raise ValueError("max_output_tokens must be a positive integer")
    expiry = memory.get("event_expiry_days")
    if type(expiry) is not int or not EXPIRY_DAYS_MIN <= expiry <= EXPIRY_DAYS_MAX:
        limits = f"{EXPIRY_DAYS_MIN} to {EXPIRY_DAYS_MAX}"
        raise ValueError(f"memory.event_expiry_days must be an integer from {limits}")
    tracing = data["tracing"].get("enabled") if "tracing" in data else False
    if type(tracing) is not bool:
        raise ValueError("tracing.enabled must be true or false")
    preferences = memory.get("max_preferences", 0)
    if type(preferences) is not int or not 0 <= preferences <= MAX_PREFERENCES:
        raise ValueError(f"memory.max_preferences must be an integer from 0 to {MAX_PREFERENCES}")
    top_k = {}
    for key in ("facts_top_k", "summaries_top_k"):
        top_k[key] = memory.get(key, TOP_K_DEFAULT)
        if type(top_k[key]) is not int or not 1 <= top_k[key] <= TOP_K_LIMIT:
            raise ValueError(f"memory.{key} must be an integer from 1 to {TOP_K_LIMIT}")
    return AgentConfig(model_id, max_output_tokens, expiry, tracing, preferences, **top_k)
