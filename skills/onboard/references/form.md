## Confirm in the form

Collect the answers with a cc-present form, not the approval board.
Seed each field's `placeholder` with the user's current preference,
from `$CLI prefs show` — on a fresh install `prefs show` exits 3
(uninitialized): run `$CLI prefs init` once and seed from the neutral
template it writes. The saved preference always wins the placeholder —
a discovery never displaces it. Auto-fill discoveries appear only as a
label suffix naming the source and its strength — `— Calendar suggests
YVR, weak: 2 of 3 segments`, `— united.com reads 88,000`,
`— AwardWallet reads 88,000, 2 days ago`, or `— Gmail:
delta eCredit $300, expires 2026-12-31` — never as the keep-on-blank
value; accepting one means typing it.
This document passes `cc-present push --dry-run`:

```json
{
  "version": 1,
  "title": "getaway onboarding",
  "intro": "Set your award-travel preferences. Anything you leave blank keeps the value shown as its placeholder. Press Submit when done.",
  "submit": { "label": "Save preferences", "note": "Writes the values below to ~/.getaway/preferences.json." },
  "blocks": [
    { "id": "sec-airports", "type": "section", "title": "Airports" },
    { "id": "home-airport", "type": "input", "label": "Home airport (IATA or seats.aero region code — QBA, WST, NYC…)", "placeholder": "SFO" },
    { "id": "origin-airports", "type": "input", "label": "Origin airports to search from (comma-separated IATA or seats.aero region codes — QBA, WST, NYC…)", "placeholder": "SFO,SJC,SAN,PDX,DEN,LAS,SLC,YVR" },
    { "id": "sec-avoid", "type": "section", "title": "Avoid" },
    { "id": "avoid-transit", "type": "input", "label": "Airports you never want to connect through — comma-separated IATA or seats.aero region codes; a region code expands to its airports on save", "placeholder": "none" },
    { "id": "avoid-airlines", "type": "input", "label": "Airlines to avoid — name:soft or name:hard, comma-separated", "placeholder": "Ethiopian:soft", "multiline": true },
    { "id": "sec-layovers", "type": "section", "title": "Layovers" },
    { "id": "layovers-style", "type": "input", "label": "Layover style — minimize (shortest workable connections) or explore (happy to leave the airport on a long stop)", "placeholder": "minimize" },
    { "id": "layovers-min-connection", "type": "input", "label": "Shortest acceptable connection, in minutes", "placeholder": "75" },
    { "id": "layovers-min-transfer", "type": "input", "label": "Shortest acceptable airport change — landing at one airport and departing from another, in minutes", "placeholder": "180" },
    { "id": "layovers-prefer-cities", "type": "input", "label": "Cities worth a long layover — comma-separated IATA or seats.aero region codes; a region code expands to its airports on save", "placeholder": "none" },
    { "id": "layovers-avoid-cities", "type": "input", "label": "Cities never worth a long layover — comma-separated IATA or seats.aero region codes; a region code expands to its airports on save", "placeholder": "none" },
    { "id": "sec-balances", "type": "section", "title": "Mileage balances", "md": "List every program you hold. Format: program:points, comma-separated." },
    { "id": "balances-programs", "type": "input", "label": "Airline programs (program:points, comma-separated)", "placeholder": "aeroplan:88000, alaska:90000", "multiline": true },
    { "id": "balances-hotels", "type": "input", "label": "Hotel programs (program:points, comma-separated)", "placeholder": "hyatt:60000, marriott:120000", "multiline": true },
    { "id": "balances-transferable", "type": "input", "label": "Transferable points (bank:points, comma-separated)", "placeholder": "amex:150000, chase:80000", "multiline": true },
    { "id": "statuses", "type": "input", "label": "Elite status (program:tier, comma-separated)", "placeholder": "united:1K, hyatt:Globalist", "multiline": true },
    { "id": "sec-cards", "type": "section", "title": "Credit cards", "md": "Transferable-points cards you hold — they annotate bank transfer paths in planning, never gate them. Format: bank:product, slugs from registry card-products." },
    { "id": "cards", "type": "input", "label": "Cards held (bank:product, comma-separated)", "placeholder": "amex:platinum, chase:sapphire-reserve", "multiline": true },
    { "id": "sec-status-goals", "type": "section", "title": "Status goals" },
    { "id": "status-goals", "type": "input", "label": "Status targets (program:target:by, comma-separated — by is an ISO date)", "placeholder": "none", "multiline": true },
    { "id": "sec-instruments", "type": "section", "title": "Travel instruments", "md": "Instruments to add — the placeholder lists what's already on file. One per line, free text with the expiry date included: a monetary credit (delta eCredit $300 expires 2026-12-31), a hotel free-night certificate (hyatt free night, Category 1-4, expires 2027-01-31), or a companion fare (alaska companion fare expires 2027-06-30)." },
    { "id": "instruments-add", "type": "input", "label": "Instruments to add (one per line, expiry included)", "placeholder": "none", "multiline": true },
    { "id": "sec-documents", "type": "section", "title": "Travel documents" },
    { "id": "documents-passports", "type": "input", "label": "Passports held (countries, comma-separated)", "placeholder": "none" },
    { "id": "documents-residency", "type": "input", "label": "Residency and long-stay permits (comma-separated — US green card, UK ILR…)", "placeholder": "none" },
    { "id": "documents-visas", "type": "input", "label": "Standing visas (comma-separated — US B1/B2 to 2030…)", "placeholder": "none" },
    { "id": "sec-auth", "type": "section", "title": "API keys" },
    { "id": "op-ref", "type": "input", "label": "1Password reference for the seats.aero API key", "placeholder": "op://Vault/item/field" },
    { "id": "awardwallet-op-ref", "type": "input", "label": "1Password reference for the AwardWallet API key (optional — one-call balance refresh)", "placeholder": "op://Vault/item/field" },
    { "id": "serpapi-op-ref", "type": "input", "label": "1Password reference for the SerpApi key (optional — cash-fare fallback when Google Flights scraping fails)", "placeholder": "op://Vault/item/field" }
  ]
}
```

Drive it with `Skill(cc-present:present)` — the standard loop: push,
rounds, submit, outcomes, close.

Reading the outcomes back takes judgment; the form's free-text fields and
the preference schema differ:

- `input` blocks carry no seeded value — the placeholder displays what
  blank keeps. A field absent from the outcomes means the user left it
  blank: keep the placeholder's value — the current preference, or the
  neutral template on a fresh install — so omit it from the writes.
  A blank never adopts a discovery; adopting one takes a typed answer.
  Never overwrite a preference with an empty value.
- Airport answers accept 3-letter IATA-shaped codes plus the region
  pseudo-codes `$CLI registry regions` lists. Reject anything else.
  Storage splits by how the code is consumed: `home_airport` and
  `origin_airports` keep pseudo-codes verbatim — `search --origin`
  re-expands them server-side on every call — while `avoid_transit`
  expands a pseudo-code to its member airports at save, because
  transit enforcement matches literal segment IATA codes and a stored
  `WST` would never match an SFO connection.
- `avoid-transit` answers are comma-separated airport codes; split them
  into the `avoid_transit` array. A blank field keeps the current list,
  so omit the key; a literal `none` clears it, so send
  `"avoid_transit": []`.
- `avoid-airlines` answers are `name:soft|hard`, but the `avoid_airlines`
  preference stores `{code, name, strength}` objects matched on the IATA
  `code`. Resolve each airline name to its code yourself (Ethiopian is
  ET) and build the full object.
- Layover answers map to the `layovers` object. The style accepts only
  `minimize` or `explore` — reject anything else. The shortest
  connection (`min_connection_minutes`) and the shortest airport change
  (`min_airport_transfer_minutes`) each parse to a positive integer of
  minutes. The two city lists split on commas, and a region pseudo-code
  expands to its member airports at save — the `avoid_transit`
  doctrine, because layover scoring matches literal segment IATA codes.
  A literal `none` clears a list to `[]`. The merge warning applies
  here too: the patch replaces the whole `layovers` object and
  `prefs set` rejects a partial one, so always send all five fields,
  merged with the current values — a blank field keeps its current
  subvalue, and a partially answered section still sends the full
  object.
- Balance answers are `program:points` free text — the airline, hotel,
  and transferable fields all parse the same way. Parse the points to
  integers; resolve names to registry slugs (Alaska is `alaska`,
  Hyatt is `hyatt`, Amex is `amex`). Each pair writes as one
  `$CLI prefs set-balance <slug> <points>` — the CLI validates the
  slug against the registry and routes it itself, airline and hotel
  programs to `balances.programs` and banks to
  `balances.transferable`. No merge dance: untouched balances stay
  put.
- Status answers are `program:tier` free text. Resolve program names to
  slugs the same way and keep the tier string verbatim (`1K`,
  `MVP Gold 75K`). Each pair writes as one
  `$CLI prefs set-status <slug> "<tier>"`.
- Card answers are `bank:product` free text. Resolve display names to
  `$CLI registry card-products` slugs yourself (Amex Platinum is
  `amex:platinum`), build `{issuer, product}` rows, and dedupe. The
  whole list rides the scalar patch as `cards`, and the patch
  replaces it whole, so send it merged with the current rows. A blank
  field keeps the current list; a literal `none` clears it to `[]`.
- Status-goal answers are `program:target:by` free text — the program
  resolves to a registry slug, the target is a tier string kept
  verbatim, and `by` is an ISO date. Build
  `{program, target, by}` rows; the whole list rides the scalar patch
  as `status_goals`, and the patch replaces it whole, so send it
  merged with the current rows. A literal `none` clears it to `[]`.
- Instrument answers are free-text lines, one instrument each. Build
  the tagged-union object per line — `monetary_credit`
  (`{type, issuer, amount, currency, expires}`),
  `hotel_night_certificate` (`{type, program, nights, cap, expires}`,
  the program a hotel slug and `cap` one of
  `{type: "points", points}` / `{type: "category", category}` /
  `{type: "anytime"}`), or `companion_fare` (`{type, issuer,
  expires}`, with no amount field at all) — and write each as one
  `$CLI prefs instrument-add` with the JSON object on stdin. The CLI
  generates the `id`, requires the expiry, and rejects unknown types,
  missing or extra keys, and non-hotel certificate programs — a mined
  row missing its expiry included, so the date has to come from the
  user. This field only adds: blank adds nothing, and the on-file
  list keeps every record — removal is
  `$CLI prefs instrument-remove <id>`, run only when the user asks.
- Document answers are comma-separated free text kept verbatim
  (`Canada`, `US green card`, `US B1/B2 to 2030`) — one array per
  field. A blank field keeps the current array; a literal `none` clears
  it to `[]`. The merge warning bites hardest here: the patch replaces
  the whole `documents` object and `prefs set` rejects a partial one,
  so always send all three arrays, merged with the current values.

Write per-record values first, then one scalar patch. Balances,
statuses, and credits go through their first-class commands — one call
per record, shown above. Everything else — `home_airport`,
`origin_airports`, the avoid lists, `layovers`, `status_goals`,
`cards`, `documents`, `op_ref`, `awardwallet_op_ref`,
`serpapi_op_ref` — goes in ONE `$CLI prefs set` patch on stdin.
The merge is top-level: each key in the patch replaces that whole key,
every omitted key keeps its current value, and `prefs set` rejects
unknown keys. A blank form field is omitted from the patch and from
the per-record calls — never overwrite a preference with an empty
value. A real write:

```bash
CLI="uv run --project $CLAUDE_PLUGIN_ROOT/cli getaway"
$CLI prefs set-balance aeroplan 88000
$CLI prefs set-balance hyatt 60000
$CLI prefs set-balance amex 150000
$CLI prefs set-status united 1K
$CLI prefs instrument-add <<'JSON'
{"type": "monetary_credit", "issuer": "delta", "amount": 300,
 "currency": "USD", "expires": "2026-12-31",
 "note": "eCredit from cancelled LAX"}
JSON
$CLI prefs set <<'JSON'
{"home_airport": "SFO",
 "avoid_airlines": [{"code": "ET", "name": "Ethiopian Airlines", "strength": "soft"}],
 "status_goals": [{"program": "united", "target": "1K", "by": "2027-01-31"}],
 "cards": [{"issuer": "chase", "product": "sapphire-reserve"}],
 "documents": {"passports": ["Canada"], "residency": ["US green card"], "visas": []},
 "op_ref": "op://Vault/item/field"}
JSON
```

```
/Users/<user>/.getaway/preferences.json
```

`prefs status` exits 0 once a balance lands; before that it exits 1,
and the hooks gate on exactly that. Close by running `$CLI prefs show`
and confirming the saved values with the user.
