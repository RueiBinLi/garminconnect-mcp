from __future__ import annotations

import tomllib
from pathlib import Path

import anyio

from garminconnect_mcp import server

EXPECTED_PROMPT_ONLY_TOOLS = {
    "garmin_profile",
    "garmin_create_running_workout",
    "garmin_schedule_existing_workout",
    "garmin_unschedule_existing_workout",
    "garmin_reschedule_existing_workout",
    "garmin_delete_workout",
    "garmin_create_and_schedule_running_workout",
    "garmin_schedule_weekly_running_plan",
}

REMOVED_FROM_MCP_TOOLS = {
    "garmin_ping",
    "garmin_schedule_workout",
    "garmin_create_scheduled_workout",
    "garmin_unschedule_workout",
}


def test_codex_garmin_mcp_config_is_safe_and_project_local() -> None:
    config = tomllib.loads(Path(".codex/config.toml").read_text())
    garmin = config["mcp_servers"]["garmin"]

    assert garmin["command"] == ".venv/bin/garminconnect-mcp"
    assert garmin["args"] == ["serve"]
    assert garmin["required"] is True
    assert garmin["default_tools_approval_mode"] == "prompt"
    assert "env" not in garmin
    assert "env_vars" not in garmin
    assert "cwd" not in garmin

    async def registered_names() -> set[str]:
        return {tool.name for tool in await server.mcp.list_tools()}

    mcp_tools = anyio.run(registered_names)
    assert mcp_tools.isdisjoint(REMOVED_FROM_MCP_TOOLS)

    tools = garmin["tools"]
    assert all(cfg == {"approval_mode": "auto"} for cfg in tools.values())
    auto_tools = set(tools)

    # Every auto-approved tool must be a registered read-only/preview MCP tool.
    assert auto_tools <= mcp_tools
    # Raw profile and every write/delete tool must remain on prompt approval.
    assert auto_tools.isdisjoint(EXPECTED_PROMPT_ONLY_TOOLS)
    assert mcp_tools - auto_tools == EXPECTED_PROMPT_ONLY_TOOLS
