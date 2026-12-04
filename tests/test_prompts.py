"""The system prompt: fixed instructions, then the user's stored preferences."""

from __future__ import annotations

from team_assistant.github import github_tools
from team_assistant.prompts import SYSTEM_PROMPT, system_prompt
from team_assistant.recall import memory_tools


def test_preferences_follow_the_fixed_text_so_its_start_never_changes():
    prompt = system_prompt(["Use Python for code.", "Keep examples short."])
    assert prompt.startswith(SYSTEM_PROMPT)
    block = prompt[len(SYSTEM_PROMPT) :]
    assert "<user_preferences>\n- Use Python for code.\n- Keep examples short.\n" in block
    assert "unless the user says otherwise" in block


def test_the_prompt_names_every_tool_the_model_has():
    tools = [*github_tools(lambda url: None), *memory_tools(None, "mem-1", "u-1", 5, 5)]
    names = [tool.tool_name for tool in tools]
    assert names
    for name in names:
        assert name in SYSTEM_PROMPT
