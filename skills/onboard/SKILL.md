---
name: onboard
description: Sets up getaway travel preferences. Triggers when the user wants to set up getaway ("set up getaway", "set up my travel preferences", "run getaway onboarding") or to record airports, airline and hotel points balances, elite statuses, status goals, travel instruments (airline eCredits, vouchers, companion certificates, hotel free-night certificates), credit cards held (Amex Platinum, Chase Sapphire Reserve), travel documents (passports, residency, standing visas), layover preferences (minimize or explore, connection floor, long-stop cities), or avoid lists for award planning. Auto-fills from AwardWallet, Gmail, and logged-in airline and bank sites; nothing is written until the form's Submit. Refreshing balances already on file is /getaway:refresh.
allowed-tools: Bash(jq:*), Bash(op:*), Bash(gog:*), Bash(cookiesync:*), Bash(uv:*), Agent
---

# onboard

Onboarding collects the user's airports, balances — airline and hotel
programs alike — elite statuses, status goals, travel instruments,
credit cards held, travel documents — passports, residency, standing
visas — and avoid lists and writes them in one pass. It is
optional: the user may skip it and plan on the neutral template. The
CLI shorthand throughout:

```bash
CLI="uv run --project $CLAUDE_PLUGIN_ROOT/cli getaway"
```

When the user accepts onboarding, run auto-fill immediately — announce
each step, do not ask permission for it. Start at the main level with
Gmail query 1, the domain tally: the browser gatherer's host list
derives from it, and the mailbox question below is asked here, before
any spawn. Run `$CLI awardwallet pull` beside query 1 — main level,
before the priming: rows passing gather.md's
[AwardWallet read](../refresh/gather.md#awardwallet-read) gate become
label suffixes on their form fields, and their hosts leave the
browser fan-out at spawn time; no key (exit 2) costs one status line.
Prime the cookie grant at the main level per gather.md's
[browser read](../refresh/gather.md#browser-read) — Touch ID denied
means the spawn goes Gmail-only, no browser gatherers. Then run the
gatherers below as parallel subagents in one spawn message — the
Gmail gatherer (reads 2–7, the calendar read among them, and body
fetches) beside one browser gatherer per host. The gatherers degrade
independently: skipping one costs nothing but its answers, and none of
them writes a byte. The form's Submit is the sole write gate, and the
form is never delegated.

## Read before acting

Read [references/gmail.md](references/gmail.md) before Gmail query 1. It is also the Gmail gatherer's brief, so hand that subagent its absolute path, `${CLAUDE_PLUGIN_ROOT}/skills/onboard/references/gmail.md`. Read [references/logins.md](references/logins.md) before spawning the browser gatherers, and [references/form.md](references/form.md) before pushing the form.
