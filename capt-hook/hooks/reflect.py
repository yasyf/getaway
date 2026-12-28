from __future__ import annotations

import re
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
    "Did the user state at least one concrete travel fact in `<travel_facts>` worth saving before the session ends?\n"
    "Answer `block=true` when the user stated any of:\n"
    "- a durable travel preference (home/origin airport, avoided airline or transit city, passport/visa/residency, "
    "layover taste, points/miles balance, elite status, or travel credit/voucher/certificate);\n"
    "- a trip detail (route or destination, dates or window, cabin, party size, vibe, or avoided destination);\n"
    "- a getaway API quirk (wrong endpoint/parameter/field, rate limit, or stale cache).\n"
    "Answer `block=false` when the user only asked to load, test, explain, or check the skill without stating any "
    "travel fact."
)
ROUTE_HINT = re.compile(
    r"\b(?:"
    r"(?i:from|to|via|through|into|out of|avoid|skip|no|prefer)\s+[A-Z]{3}"
    r"|[A-Z]{3}\s*(?:->|→|–|-|/|\s+(?i:to)\s+)\s*[A-Z]{3}"
    r"|(?i:avoid)\s+[A-Z][a-z]+"
    r")\b"
)
TRAVEL_FACT = re.compile(
    r"\b(?:"
    r"airports?|airlines?|carriers?|flights?|fly|flying|flew|hotels?|resorts?|stay(?:ing)?\s+(?:at|in)|cabins?"
    r"|itinerar(?:y|ies)|trips?|vacations?|destinations?|regions?|vibes?|beaches?|ski(?:ing)?"
    r"|origin|home base|based in|rout(?:e|ing)|transit|connect(?:ion|ions|ing)?|layovers?|stopovers?"
    r"|non-?stop|direct flights?|overnight|red-?eyes?|long stops?|positioning|open-?jaw|one-?way|round-?trip"
    r"|economy|business|first class|lie-?flat|polaris|qsuite"
    r"|passports?|visas?|residen(?:cy|t)|citizen(?:ship)?|global entry|nexus|tsa pre"
    r"|points|miles|balances?|status|elite|tiers?|vouchers?|cert(?:ificate)?s?|companions?|free nights?|credits?|fna"
    r"|globalist|explorist|platinum|titanium|ambassador|diamond|gold|1k|mvp|super elite"
    r"|aeroplan|avios|alaska|united|delta|american|chase|amex|bilt|capital one|citi|hyatt|marriott|bonvoy|hilton|ihg"
    r"|british airways|air france|klm|lufthansa|ana|jal|qatar|emirates|etihad|turkish|singapore|krisflyer|cathay"
    r"|virgin|qantas|iberia|finnair|air canada|southwest|jetblue|lifemiles|flying blue|star alliance|oneworld|skyteam"
    r"|depart(?:ure|ing)?|outbound|inbound|dates?|flexible|\d+[\s-]+(?:nights?|days?|weeks?)"
    r"|spend\s+(?:a\s+(?:day|night|week|few\s+days)|\d+\s+(?:days?|hours?|nights?|weeks?))"
    r"|solo|couple|party|passengers?|travell?ers?|adults?|kids|children|family|partner|spouse|wife|husband"
    r"|january|february|march|april|may\s+\d{1,2}|(?:in|for|around|during|early|mid|late)\s+(?:may|fall|spring)"
    r"|june|july|august|september|october|november|december|summer|autumn|winter|weekends?"
    r"|seats\.aero|rooms\.aero|rate[\s-]?limits?|429|endpoints?|stale|cach(?:e|ed|ing)|api\s+quirks?"
    r")\b",
    re.IGNORECASE,
)


def user_prompts(evt: BaseHookEvent) -> list[str]:
    transcript = evt.ctx.t
    if isinstance(transcript, RemoteSession):
        prompts = transcript.prompts(selection="first", count=n) if (n := len(transcript)) else []
    else:
        prompts = [turn.prompt for turn in transcript.turns if turn.prompt]
    return [cleaned for prompt in prompts if (cleaned := typed_words(prompt).strip())]


def has_travel_fact_candidate(text: str) -> bool:
    return bool(ROUTE_HINT.search(text) or TRAVEL_FACT.search(text))


@dataclass(frozen=True, slots=True)
class TravelFacts:
    tag: str = "travel_facts"
    required: bool = True

    def content(self, evt: BaseHookEvent) -> str | None:
        matches = [prompt for prompt in user_prompts(evt) if has_travel_fact_candidate(prompt)]
        return "\n\n".join(matches) if matches else None


llm_gate(
    PROMPT,
    message=REFLECT,
    label="reflect",
    contexts=[TravelFacts()],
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
            ]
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
                T.user(
                    "<system-reminder>Travel preferences: SFO home airport, 90k Alaska miles.</system-reminder>\n"
                    "Check what getaway skills are loaded."
                ),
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
