## Auto-fill from Gmail

This section is the Gmail subagent's brief. Spawn it with the chosen
account and the tally-narrowed `from:` list; it returns
`{programs, statuses, balances, instruments, cards, home_airport,
origin_candidates, document_signals, notes}` as JSON. Query 1 runs at
the main level first, so the tally can seed both gatherers.

Invocation mechanics — gog detection, the lockdown flags, and the
trust doctrine — live in gather.md's
[Gmail read](../../refresh/gather.md#gmail-read-gog-lockdown) and
[Calendar read](../../refresh/gather.md#calendar-read-gog-lockdown); Read
`${CLAUDE_PLUGIN_ROOT}/skills/refresh/gather.md` first.

Resolve the account per gather.md's account rule (`gog auth list
--json`; ask when more than one is configured, never guess). In
onboarding the mailbox pick happens at the main level before the
gatherers spawn — the lone pre-spawn question in this flow.

Run the seven reads below — six headers-first Gmail queries and one
calendar read — fetching at most 10 message bodies total across
queries 1–5 per gather.md's body-fetch rule (the flight-history
fallback, the instruments-mining read, and the card read carry their
own budgets: 25, 10, and 5):

1. **Programs, airlines, and banks** — `from:(<every domain from
   registry programs --domains and registry banks>) newer_than:1y`,
   `--max 100`, the domains from gather.md's
   [Program and bank registries](../../refresh/gather.md#program-and-bank-registries).
   Tally sender domains with `jq`: the heavy hitters are the frequent
   airlines and the candidate programs, and bank senders with hits join
   the browser host list. This query is the main-level pre-spawn step;
   the remaining reads run inside the subagent.
2. **Status and balances** — the tally-narrowed `from:` list plus
   `subject:(status OR elite OR tier OR statement OR balance OR "miles
   summary") newer_than:1y`, `--max 25`. Take tier strings verbatim;
   parse balances to integers, most recent email wins.
3. **Home airport** — a calendar read, not a Gmail query: ten years
   of Google Calendar's Gmail-auto-extracted flight events, each
   carrying the departure airport as the trailing IATA token of its
   `location`. The invocation and the jq tally live in gather.md's
   [Calendar read](../../refresh/gather.md#calendar-read-gog-lockdown);
   project and tally in the pipe so the raw event list never enters
   context. The most frequent departure airport is `home_airport` only
   when it has at least 10 segments and at least twice the runner-up's
   count, and the runners-up in frequency order are
   `origin_candidates`. Short of either margin, return
   `home_airport: null` with `origin_candidates` as the full
   frequency-ordered list, leader included, and the top counts and
   failed margin in `notes` — the orchestrator phrases the label
   suffix from them ("— Calendar suggests YVR, weak: 2 of 3
   segments"). Calendar scope missing or denied, or fewer than 10
   parsed departure segments in the tally (0 is a normal path — Gmail
   auto-extraction can be off): run the flight-history fallback below.
4. **Bank points** — the query and its parse rules live in gather.md's
   [Gmail read](../../refresh/gather.md#gmail-read-gog-lockdown); senders
   map to `balances.transferable` keys through `registry banks`.
5. **Travel-document signals** — headers only, zero body fetches:
   `from:(uscis.dhs.gov OR ttp.cbp.dhs.gov OR travel.state.gov OR
   cbp.dhs.gov OR canada.ca OR cic.gc.ca) subject:(passport OR visa OR
   "green card" OR "permanent resident" OR naturalization OR "Global
   Entry" OR NEXUS) newer_than:5y`, `--max 50`. Tally with `jq` into
   `document_signals` as `[{domain, hits, hint}]` — sender domain,
   message count, and the strongest subject keyword as the hint. These
   are suggestion material only: they reach the form's document fields
   as label suffixes ("— Gmail: 6 uscis.dhs.gov mails, 'green card'
   subjects"), never as adopted values.
6. **Travel instruments** — the
   [instruments-mining flow](../../refresh/gather.md#instruments-mining-gmail)
   verbatim: headers-first over the registry domains, its own 10-body
   budget, returning `instruments` as tagged-union rows
   (`monetary_credit`, `hotel_night_certificate`, `companion_fare`)
   with issuer and program slugs from the registry. Rows reach the
   form's travel-instruments section as label suffixes — mined values
   are suggestions, adopted only by typing.
7. **Credit cards held** — headers-first over the bank domains only:
   `from:(<the bank domains from registry banks>) subject:("welcome
   to" OR cardmember OR "card member" OR "annual fee" OR "your new
   card" OR "card is on its way" OR statement) newer_than:1y`,
   `--max 50`. Product names usually sit in the subject or the
   sender's display name ("Your Platinum Card® statement is ready");
   spend a dedicated budget of 5 sanitized body fetches, newest
   first, one per issuer whose headers name no product. Map names to
   slugs through `$CLI registry card-products` and return `cards` as
   `[{issuer, product, evidence}]` rows — a name matching no registry
   product goes in `notes`, never invented. Mined cards are hints for
   banks the browser pass could not read — a dashboard-seen card
   beats a mined one — and reach the form's cards field as label
   suffixes, adopted only by typing.

The flight-history fallback: `from:(<the program domains from
registry programs --domains>)
(itinerary OR receipt OR confirmation OR eticket OR "e-ticket" OR
"boarding pass" OR reservation) newer_than:10y`, paged with `--all`
and tallied with jq — the raw message list never enters context
either. Then spend up to 25 sanitized body fetches on this question
alone — a dedicated budget, separate from the shared 10 — stratified
across years and airlines, preferring PNR-bearing transactional
subjects ("eTicket Itinerary and Receipt", "Your Flight Receipt",
"booking confirmation"). Departure airports come from the bodies'
"City (XXX)" patterns. Dedupe by PNR plus flight number and date
before tallying — one physical flight can arrive as confirmation,
eTicket receipt, boarding pass, and schedule change; the same
frequency-and-margin rule then decides `home_airport` and
`origin_candidates`.
