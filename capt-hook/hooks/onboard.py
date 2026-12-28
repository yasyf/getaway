from __future__ import annotations

import subprocess
from pathlib import Path

from captain_hook import Allow, Event, Input, T, Tool, ToolInput, Warn, nudge

CLI_DIR = Path(__file__).resolve().parent.parent.parent / "cli"

ONBOARD_MAX_BYTES = 120
ONBOARD = (
    "Travel preferences are not configured yet. "
    "Invoke `/getaway:onboard` to run first-run onboarding before planning a trip."
)
if len(ONBOARD.encode("utf-8")) > ONBOARD_MAX_BYTES:
    raise ValueError(f"ONBOARD notice exceeds {ONBOARD_MAX_BYTES} bytes")


def prefs_unconfigured() -> bool:
    # WORKAROUND: CLAUDE_PLUGIN_ROOT is unset under `uvx capt-hook run`, so the CLI path resolves from this file.
    result = subprocess.run(
        ["uv", "run", "--project", str(CLI_DIR), "getaway", "prefs", "status"],
        capture_output=True,
    )
    return result.returncode != 0


nudge(
    ONBOARD,
    only_if=[Tool("Skill"), ToolInput(skill=r"\Agetaway(?::(?:getaway|refresh))?\Z")],
    when=lambda _: prefs_unconfigured(),
    events=Event.PostToolUse,
    max_fires=1,
    tests={
        Input(tool="Skill", tool_input={"skill": "getaway"}): Warn(pattern=r"getaway:onboard"),
        Input(tool="Skill", tool_input={"skill": "getaway:getaway", "args": "SFO to Tokyo in September"}): Warn(
            pattern=r"getaway:onboard"
        ),
        Input(tool="Skill", tool_input={"skill": "getaway:refresh", "args": "refresh my balances"}): Warn(
            pattern=r"getaway:onboard"
        ),
        Input(
            tool="Skill",
            tool_input={"skill": "getaway:getaway", "args": "SFO to Tokyo in September"},
            commands={"uv run": '{"configured":true}'},
        ): Allow(),
        Input(tool="Skill", tool_input={"skill": "getaway:onboard"}): Allow(),
        Input(
            tool="Bash",
            command="git status",
            transcript=[T.assistant(T.tool("Skill", skill="getaway:getaway", args="SFO to Tokyo in September"))],
        ): Allow(),
        Input(tool="Bash", command="git status"): Allow(),
    },
)
