## Balances from logins

The browser read fans out per host: after the main-level priming tap,
spawn one browser gatherer per host beside the Gmail gatherer — all in
one message, with the host list derived and fixed at spawn time. Each
gatherer returns one `{slug, balance, tier}` record — a bank gatherer
`{slug, balance, tier, cards}`, per gather.md's browser read — or a
skip note; the orchestrator aggregates them, mapping card display
names to slugs through `$CLI registry card-products`. Programs the Gmail gatherer surfaces
after the spawn reach the form as Gmail-sourced label suffixes — offer
a second browser pass only when the user wants exact numbers.

Derive the host list automatically: the Gmail-tally programs and
banks, any programs, hotels, or banks the user has named, and the
keys already in `balances.programs`, `statuses`, and
`balances.transferable`, minus the hosts the AwardWallet read
adopted — banks and hotels need no special casing,
since each host gets its own gatherer and session and the shared
per-session grant keeps the whole fan-out at one tap — mapped to
login hosts and `gather_auth` classes through `$CLI registry hosts`
(gather.md's
[Program and bank registries](../../refresh/gather.md#program-and-bank-registries)).
Route by class per gather.md's browser read: cookie hosts fan out in
parallel; token and device-wall hosts ride one sequential Arc-CDP
gatherer.
The mechanics — the priming `auth`, the per-host cookie pulls,
per-site extraction, the failure branches — are gather.md's
[Browser read](../../refresh/gather.md#browser-read).
