from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from captain_hook import Allow, Block, Event, Input, T, UsedSkill, llm_gate
from captain_hook.snapshots.client import RemoteSession
from captain_hook.turn import typed_words

if TYPE_CHECKING:
    from captain_hook.events import BaseHookEvent

REFLECT = (
    "Before stopping, land each durable fact the user stated: `getaway prefs set` for lasting preferences, "
    "`getaway trip set` for this trip, `getaway learnings add --scope api` for API quirks. "
    "The routing rules are in `references/reflect.md` of the getaway skill."
)
PROMPT = (
    "Did the user state at least one concrete travel fact in `<user_prompts>` worth saving before the session ends?\n"
    "Answer `block=true` when the user stated any of:\n"
    "- a durable travel preference (home/origin airport, avoided airline or transit city, passport/visa/residency, "
    "layover taste, points/miles balance, elite status, or travel credit/voucher/certificate);\n"
    "- a trip detail (route or destination, dates or window, cabin, party size, vibe, or avoided destination);\n"
    "- a getaway API quirk (wrong endpoint/parameter/field, rate limit, or stale cache).\n"
    "Answer `block=false` when the user only asked to load, test, explain, or check the skill without stating any "
    "travel fact."
)


@dataclass(frozen=True, slots=True)
class UserPrompts:
    tag: str = "user_prompts"
    required: bool = True

    def content(self, evt: BaseHookEvent) -> str | None:
        transcript = evt.ctx.t
        if isinstance(transcript, RemoteSession):
            prompts = transcript.prompts(selection="first", count=n) if (n := len(transcript)) else []
        else:
            prompts = [turn.prompt for turn in transcript.turns if turn.prompt]
        typed = [cleaned for prompt in prompts if (cleaned := typed_words(prompt).strip())]
        return "\n\n".join(typed) if typed else None


llm_gate(
    PROMPT,
    message=REFLECT,
    label="reflect",
    contexts=[UserPrompts()],
    only_if=[UsedSkill("getaway:getaway", "getaway:onboard", "getaway:refresh", scope="session")],
    events=Event.Stop,
    max_fires=1,
    transcript=False,
    agent=False,
    tests={
        Input(
            transcript=[
                T.user("Plan an award trip from SFO to Tokyo in September, business class."),
                T.assistant(T.tool("Skill", skill="getaway:getaway", args="SFO to Tokyo in September")),
            ]
        ): Block(pattern=r"(?s)prefs set.*trip set.*learnings add"),
        Input(
            transcript=[
                T.user("Refresh my balances — my Alaska balance is actually 90k miles."),
                T.assistant(T.tool("Skill", skill="getaway:refresh", args="refresh my balances")),
            ]
        ): Block(pattern=r"(?s)prefs set.*trip set.*learnings add"),
        Input(
            transcript=[
                T.user("Set up getaway: I fly out of SFO, have a Canadian passport, and avoid United."),
                T.assistant(T.tool("Skill", skill="getaway:onboard")),
            ]
        ): Block(pattern=r"(?s)prefs set.*trip set.*learnings add"),
        Input(
            transcript=[T.assistant(T.tool("Bash", command="uv run --project cli getaway search --origin SFO --dest NRT"))]
        ): Allow(),
        Input(transcript=[T.assistant(T.tool("Bash", command="git status"))]): Allow(),
        Input(transcript=[]): Allow(),
        Input(
            transcript=[T.assistant(T.tool("Skill", skill="getaway:getaway", args="SFO to Tokyo in September"))]
        ): Allow(),
        Input(
            transcript=[
                T.user(
                    "Load the getaway:getaway skill with the Skill tool, then stop. "
                    "Do not plan, search, onboard, or run anything else. "
                    "Reply in one line with whether any notice came back after the skill loaded."
                ),
                *T.tool_turn("Skill", result="Launching skill: getaway:getaway", skill="getaway:getaway"),
                T.user(
                    "Base directory for this skill: /plugins/getaway/skills/getaway\n"
                    "Travel preferences are not configured yet. "
                    "Invoke `/getaway:onboard` to run first-run onboarding before planning a trip.",
                    isMeta=True,
                ),
                T.assistant(
                    "Yes: after the skill loaded, a PostToolUse hook notice said travel preferences "
                    "aren't configured yet and to run `/getaway:onboard` before planning a trip; I haven't run it."
                ),
            ],
            llm={"block": False},
        ): Allow(),
        Input(
            transcript=[
                T.user("Never route me through IST, and I'd happily spend a day in Istanbul on a layover."),
                *T.tool_turn("Skill", result="Launching skill: getaway:getaway", skill="getaway:getaway"),
                T.assistant("Noted: avoiding IST transit and welcoming Istanbul stopovers."),
                T.user("Thanks, that's all for now."),
                T.assistant("Done."),
            ]
        ): Block(pattern=r"(?s)prefs set.*trip set.*learnings add"),
        Input(
            transcript=[
                T.user("<system-reminder>Travel preferences: SFO home airport, 90k Alaska miles.</system-reminder>"),
                *T.tool_turn("Skill", result="Launching skill: getaway:getaway", skill="getaway:getaway"),
            ]
        ): Allow(),
        Input(
            transcript=[
                T.user("What airlines does seats.aero support?"),
                *T.tool_turn("Skill", result="Launching skill: getaway:getaway", skill="getaway:getaway"),
            ],
            llm={"block": False},
        ): Allow(),
    },
)
