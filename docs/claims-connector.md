# Claims connector

If you pay running costs through a novated lease, you claim them back from your salary packaging
provider. GarageBooks can send an expense and its invoice to a **claims connector**, show you what will
be claimed, submit it when you confirm, and remember the claim so nothing is claimed twice. The
connector is a separate service that knows how to talk to one provider (usually by driving that
provider's website). GarageBooks doesn't include one, because each provider is different and its
sign-in is yours alone. This page describes how to turn the feature on, and the protocol a connector
speaks, so you can write one for your provider.

## Turning it on

Set the connector's address in `.env`, then restart the app. With `CLAIMS_CONNECTOR_URL` unset (the
default) nothing about claims appears: no buttons, no pages.

```
CLAIMS_CONNECTOR_URL=http://claims-connector:8765
CLAIMS_CONNECTOR_KEY_FILE=/run/secrets/claims-connector.key
```

| Setting | Meaning |
| --- | --- |
| `CLAIMS_CONNECTOR_URL` | The connector's address, without `/v1`. `http://` or `https://`. |
| `CLAIMS_CONNECTOR_KEY_FILE` | A file holding a P-384 private key (PEM, PKCS#8; an Ed25519 key is still accepted while keys are rotated). With it, every request carries a fresh signed token (see [Authorising requests](#authorising-requests)). Read at each request, so the key can be rotated without a restart. |
| `CLAIMS_CONNECTOR_TOKEN` | **Deprecated.** A shared bearer token, sent as it is. Used only when `CLAIMS_CONNECTOR_KEY_FILE` is not set. |
| `CLAIMS_CONNECTOR_TOKEN_FILE` | **Deprecated.** A file holding that shared token, read at each request. Used instead of `CLAIMS_CONNECTOR_TOKEN` when both are set, and only when `CLAIMS_CONNECTOR_KEY_FILE` is not set. |

Make the key pair once, keep the private key where only GarageBooks can read it, and give the connector the
public key:

```
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-384 -out claims-connector.key
openssl pkey -in claims-connector.key -pubout -out claims-connector.pub
```

Only GarageBooks holds a secret this way: the connector keeps public keys, which can't be used to make a
request. The shared token settings still work for now, and the app logs a warning at start while one is in
use. They will be removed in a later release, so move to the key file.

Keep the connector on a private network the app can reach, never on the internet. It holds a sign-in to
your provider.

A call can take a minute, because a connector may be driving a browser. The app waits up to 150 seconds
for an answer, and the container's web server allows a request 180 seconds. If you run the app some
other way than the image, give your web server at least that.

## What is offered

An expense can be claimed when all of these hold, and the **Claim** link is shown only then:

- its category belongs to one of the provider's budget pools other than **lease payments**: fuel or
  charging, tyres, maintenance, insurance, registration or other (set a category's pool on the
  Categories page);
- the amount is more than nothing (a refund can't be claimed);
- the car has a [lease](leases.md) covering the expense's date;
- no claim has been recorded for it yet.

See [Claiming an expense](leases.md#claiming-an-expense) for what you do in the app. The rest of this
page is for people writing or running a connector.

## The protocol (version 1)

Every request carries `Authorization: Bearer <token>` and, when it has a body, `Content-Type:
application/json`. Every answer is a JSON object with `"ok": true` or `"ok": false`. The path starts
with `/v1`. A connector answers 401 for a token it doesn't accept.

### Authorising requests

The token is a signed JSON Web Token ([RFC 7519](https://www.rfc-editor.org/rfc/rfc7519)), made fresh for
every request. A connector that implements this holds only public keys.

**Keys.** Each caller has a P-384 key pair (ECDSA with SHA-384, [RFC 7518](https://www.rfc-editor.org/rfc/rfc7518) `ES384`, an
algorithm the Australian Government's ISM approves). The private key is a PEM file in PKCS#8 form
(`-----BEGIN PRIVATE KEY-----`, what `openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-384` writes). Other curves
are refused. An Ed25519 key pair ([RFC 8037](https://www.rfc-editor.org/rfc/rfc8037), `EdDSA`) still works, so keys can be
replaced one caller at a time; retire it by deleting its public key from the connector. The public key is a PEM file in SubjectPublicKeyInfo form (`-----BEGIN PUBLIC KEY-----`, what
`openssl pkey -pubout` writes). A connector is given one public key for each caller it serves.

**Header.** `{"alg": "ES384", "typ": "JWT", "kid": "<thumbprint>"}` (`EdDSA` for an Ed25519 key). The `kid` is the
[RFC 7638](https://www.rfc-editor.org/rfc/rfc7638) JWK thumbprint of the public key, so each side works it out
from its key and nothing has to be configured to match: the unpadded base64url encoding of the SHA-384 of
exactly `{"crv":"P-384","kty":"EC","x":"<x>","y":"<y>"}`, where `<x>` and `<y>` are the unpadded base64url
encodings of the point's two 48-byte coordinates. (For an Ed25519 key it is the SHA-256 of
`{"crv":"Ed25519","kty":"OKP","x":"<x>"}`, `<x>` being the key's 32 raw bytes.)

**Claims.**

| Claim | Value |
| --- | --- |
| `iss` | `garagebooks` |
| `aud` | `claims-connector` |
| `iat` | The time it was made, in seconds since 1970. |
| `exp` | `iat` plus 60. |
| `jti` | A random, unique string (16 random bytes, base64url). |

**What a connector checks.** It refuses the request (401) unless all of these hold
([RFC 8725](https://www.rfc-editor.org/rfc/rfc8725) lists the pitfalls):

- the `alg` is exactly `ES384` for a P-384 key (`EdDSA` for an Ed25519 one; never `none`, never anything the token itself asks for), and the `kid` is one
  of its keys, so it uses that key and no other;
- the signature is valid, `iss` and `aud` are the values above, and `exp`, `iat` and `jti` are present;
- the token isn't expired (allow about 30 seconds for clocks that differ), `iat` isn't more than about 30
  seconds in the future, and `exp - iat` is at most 300 seconds;
- the `jti` hasn't been used before. Remember each accepted one until its `exp`: a second use is a replay.

The 401 answer is `{"ok": false, "error": "unauthorised"}` with the header
`WWW-Authenticate: Bearer error="invalid_token"` (just `Bearer` when there was no token).
`tests/fake_connector.py` in the repository is a
short reference verifier.

A connector may keep accepting the old shared token for a while so that it can be updated before the caller.
GarageBooks sends one only when no key file is configured.

### Objects

An **expense**:

```json
{
  "id": 41,
  "car": {"id": 1, "name": "Family car", "make": "Example", "model": "Model A"},
  "pool": "tyres",
  "category": "Tyres",
  "date": "2026-11-07",
  "amount": 1200.00,
  "vendor": "Example Tyres Pty Ltd",
  "notes": "Four tyres",
  "fields": {"gst": "109.09", "description": "New tyres"}
}
```

- `pool` is the category's budget pool: `fuel_charging`, `tyres`, `maintenance`, `insurance`,
  `registration` or `other`.
- `date` is the day the cost was incurred, in the app's time zone (`APP_TZ`).
- `amount` includes GST.
- `fields` holds what the expense already stores (`gst`, and `start` and `end` for its period), what the
  owner typed, and what the connector asked for in a 422: `gst`,
  `description`, `provider`, `policy_number`, `start`, `end` or `invoice_date`. Dates are `YYYY-MM-DD`
  and money is a decimal string. It is empty when there is none of these.

An **invoice** is `null`, or:

```json
{"name": "INV12345.pdf", "content_type": "application/pdf", "data_base64": "JVBERi0xLjcK..."}
```

The app sends the expense's invoice file, up to 10 MB, wherever it is kept: it reads it from the invoice
folder, or downloads it from OneDrive with the app's own OneDrive sign-in (so the sign-in must be current: if
it has lapsed, the claim page says so, and **Connect OneDrive** on the Invoice storage page fixes it). It
doesn't send an invoice that is only a link to somewhere else (an email in the mailbox, a web page), and it
sends only the expense's invoice, not the other documents attached to it on the import page.

### `GET /v1/health`

Answers 200 with whether the connector is up and signed in to the provider:

```json
{"ok": true, "provider": "Example Salary Packaging", "session_saved": true,
 "session_valid": true, "session_checked_at": "2026-12-17T20:00:00+00:00",
 "signin": {"state": "idle"}}
```

`session_valid` and `session_checked_at` are optional: a connector that checks, about once a day, that the provider
still accepts its saved session says so here (`session_valid` is `false` for a session that was refused, and
`null` before the first check). The page then shows "Not signed in" and the sign-in card before a claim fails.
A connector without them is treated as before: a saved session counts as signed in.

A connector may also give `session_expires`, when the provider's login ends (an ISO-8601 UTC time, or `null`),
which the page shows as "The saved sign-in lasts until ...".

`signin.state` is one of `idle`, `starting`, `code_needed`, `checking`, `signed_in` or `failed`, with an
optional `message` (what to enter) and `error` (why it failed).

### `POST /v1/preview`

Body: `{"expense": EXPENSE, "invoice": INVOICE}`. It works out what would be claimed and sends nothing
to the provider that can't be undone.

200:

```json
{"ok": true, "provider": "Example Salary Packaging", "kind": "Running cost", "car": "Family car",
 "amount": 1200.00, "gst": 109.09, "ex_gst": 1090.91, "fields": {"description": "New tyres"},
 "summary": ["Claim $1,200.00 for Tyres", "Dated 7 November 2026"],
 "warnings": []}
```

`warnings` is a list of sentences. When it isn't empty, for example `"Already claimed: reference
REF0001"`, the app shows it prominently and offers no Submit button, and the connector must refuse a
submit of the same thing.

Other answers:

| Status | Body | The app |
| --- | --- | --- |
| 422 | `{"ok": false, "error": "...", "needs_fields": [{"key": "description", "label": "What was it for?", "type": "text"}]}` | Shows an input for each (`key` is one of `policy_number`, `start`, `end`, `description`, `provider`, `invoice_date`; `type` is `date` or `text`; `label` is the provider's own wording), then previews again with the values in `expense.fields`. |
| 409 | `{"ok": false, "error": "...", "needs": "signin"}` | Offers the sign-in below. |
| 400, 500, 502 | `{"ok": false, "error": "..."}` | Shows the error text. |

### `POST /v1/submit`

Body: `{"expense": EXPENSE, "invoice": INVOICE, "confirm": true}`. The app only sends it when the owner
presses **Submit claim**. A connector must refuse without `"confirm": true`, and must refuse a claim
that has a preview warning.

200:

```json
{"ok": true, "provider_id": "98765", "reference": "REF0001", "status": "Submitted", "amount": 1200.00}
```

`provider_id` identifies the claim in later status checks, and is required: without it the app can't
record the claim. Errors are as for preview.

### Registration renewal requests

For an expense in the `registration` pool, the owner can ask the provider to pay the registration instead of
claiming it back. These are separate calls, so a connector without them answers 404 and the app says it can't send
the request. It never falls back to a claim. A connector without them needs no change.

`POST /v1/renewal/preview` takes `{"expense": EXPENSE, "invoice": INVOICE}`, where the invoice is the unpaid renewal
notice. `expense.fields` holds, as far as the expense has them or the owner typed them: `card_payment_ref`,
`bpay_biller_code`, `bpay_ref`, `ctp_gst` (the GST on the compulsory third party insurance), `customer_number` and
`licence_number`. It may ask for any of them with a 422 `needs_fields`. 200:

```json
{"ok": true, "provider": "Example Salary Packaging", "kind": "registration renewal", "car": "Family car",
 "summary": ["Renewal request for ABC123"], "warnings": [],
 "declaration": "I acknowledge that:\n- The information provided is correct."}
```

`declaration` is required: the owner must accept it, and without one the app offers no send button. A renewal
already under way belongs in `warnings`.

`POST /v1/renewal/submit` takes the same two objects with `"confirm": true` and `"accept_declaration": true`, and a
connector must refuse it without both. 200:

```json
{"ok": true, "provider_id": "renewal-1", "reference": null, "status": "Renewal requested"}
```

`provider_id` is required, as for a claim; if the provider gives no identifier, the connector makes a stable one. It
may be asked about in `POST /v1/status` (answer `"status": null` when there is nothing to report). The app keeps
none of the renewal fields. In `/v1/transactions`, report the provider's payment of the renewal as a
`direct_payment`.

### `POST /v1/status`

Body: `{"provider_ids": ["98765", "98766"]}`. 200:

```json
{"ok": true, "claims": [
  {"provider_id": "98765", "reference": "REF0001", "status": "Paid", "approved_amount": 1100.00, "paid_date": "2026-11-14"},
  {"provider_id": "98766", "status": null, "error": "not found"}
]}
```

`paid_date` is `YYYY-MM-DD` or `null`. A claim with `"status": null` keeps whatever the app already
knew.

### `POST /v1/transactions`

The provider's history: what it paid or deducted, and the claims it holds. Body:
`{"cars": [{"id": 1, "name": "Family car", "make": "Example", "model": "Model A"}], "since": "2026-01-01", "to": "2026-11-18"}`.
`cars` is every car GarageBooks has, so the connector can say which one a row belongs to; `since` and `to` are
optional (`YYYY-MM-DD`), and a connector picks its own period, such as three years, when they are missing. 200:

```json
{"ok": true, "provider": "Example Salary Packaging",
 "claims": [
  {"provider_id": "98765", "reference": "REF0001", "line_id": "4401", "date": "2026-11-07", "amount": 1200.00,
   "approved_amount": 1100.00, "status": "Approved", "paid_date": "2026-11-14", "description": "Tyres", "car_id": 1}
 ],
 "transactions": [
  {"provider_id": "a1b2#1", "date": "2026-11-14", "amount": 600.00, "gst": 0.00, "type": "Reimbursement",
   "status": "Paid", "description": "Tyres", "payee": null, "kind": "claim_payment", "car_id": 1,
   "claim_provider_id": "98765", "reference": "REF0001"},
  {"provider_id": "a1b2#2", "date": "2026-11-20", "amount": 500.00, "gst": 0.00, "type": "Reimbursement",
   "status": "Paid", "description": "Tyres", "payee": null, "kind": "claim_payment", "car_id": 1,
   "claim_provider_id": "98765", "reference": "REF0001"}
 ]}
```

- `provider` is the provider's name, kept on the cached rows.
- `claims` has one row per claim line (a claim of several expenses gives several rows with the same
  `provider_id`). `amount` is what was claimed, including GST; `approved_amount` is what the provider will pay for
  the line, or `null` if it hasn't said.
- `transactions[].provider_id` is the connector's stable key for the transaction: the same transaction always has
  the same one, so a repeat sync updates it instead of adding it twice.
- `kind` is `claim_payment` (the provider paid something towards a claim), `per_km_charging` (an electric car's
  cents-per-kilometre home charging reimbursement, which is paid with no expense behind it) or `other` (anything
  else the provider shows, such as a salary deduction).
- A claim is often paid in **parts**, so a payment names its claim in `claim_provider_id` (the connector works
  that out from the provider's own data) rather than being matched to an expense by amount. A payment it can't
  tie to one claim has `null`.
- `car_id` is one of the `cars` ids, or `null` when the connector can't tell.

The provider's own site is slow (years of history take minutes), so GarageBooks asks from a `since` date, waits up
to 15 minutes, and runs the sync in the background: the first one goes back to a month before your earliest expense,
and later ones only fetch from 90 days before the newest thing it already holds (the **Full resync** button starts
again from the beginning). A sync replaces its copy of that period only, so older history is kept. A connector should
answer as quickly as it can, and may leave out `other` transactions it can't link to anything.

Errors are as for preview (409 `needs: signin` offers the sign-in below). Each sync replaces GarageBooks's copy with the answer (a transaction or claim the connector no longer reports is dropped). GarageBooks keeps what it is told in its
own database (`garagebooks.provider_claim` and `garagebooks.provider_transaction`), so its page can be filtered and
still opens when the connector is down.

### `POST /v1/deductions` (optional)

The salary the provider took for the package, one row for each benefit, car and pay date. GarageBooks uses it for
the lease page's "Check against the provider's deductions": the latest pay beside the lease form, and the totals by
income year. It only reads at the provider. Each claims sync and that page keep the `LEASE`, `CONTRIBGST` and
`ADMIN FEE` rows, and the yearly lease figures use them. Same body as `/v1/transactions` (`cars`, `since`, `to`,
all optional). 200:

```json
{"ok": true, "provider": "Example Salary Packaging",
 "deductions": [
  {"provider_id": "c3d4#1", "date": "2026-12-02", "amount": 1000.00, "gst": null, "status": "processed",
   "description": "Car Lease", "benefit_code": "LEASE", "tax_type": "pre-tax", "car_id": 1},
  {"provider_id": "c3d4#2", "date": "2026-12-02", "amount": 120.00, "gst": null, "status": "processed",
   "description": "Car Lease", "benefit_code": "LEASE", "tax_type": "post-tax", "car_id": 1},
  {"provider_id": "c3d4#3", "date": "2026-12-02", "amount": 10.91, "gst": null, "status": "processed",
   "description": "Contribution GST", "benefit_code": "CONTRIBGST", "tax_type": "pre-tax", "car_id": 1},
  {"provider_id": "c3d4#4", "date": "2026-12-02", "amount": 2.60, "gst": null, "status": "processed",
   "description": "Admin Fee", "benefit_code": "ADMIN FEE", "tax_type": "pre-tax", "car_id": null}
 ],
 "daily": [{"date": "2026-12-02", "pre_tax": 1013.51, "post_tax": 120.00}]}
```

- `deductions` are the provider's salary deductions only (not its payments), with `provider_id`, `description` and
  `car_id` as for `/v1/transactions`. `car_id` is `null` for a deduction that belongs to no car, such as the
  provider's admin fee.
- `benefit_code` is the provider's code for the benefit. GarageBooks reads `LEASE` (the lease payment: its
  `tax_type` says whether the row is the pre-tax or the post-tax part), `CONTRIBGST` (the GST on the post-tax
  contribution, taken from pre-tax salary) and `ADMIN FEE`. Others (fuel, maintenance, insurance, registration, tyres)
  are the running-cost budgets and are ignored here.
- `tax_type` is `pre-tax` or `post-tax`, or `null` when the provider gives none for the row (a `LEASE` row without it
  is left out of the check). `daily` is the pre-tax and post-tax totals of each pay date.
- The post-tax contribution is set by the car's value (the employee contribution method: the FBT taxable value), not by
  these rows: they record what was taken each pay. A connector that doesn't offer the call answers 404.

### `POST /v1/budgets` (optional)

The yearly budget of each running-cost pool, for each car, as the provider holds it now. Each claims sync asks for
it when **Track lease budgets** is on. It only reads at the provider. Body `{cars}` (as `/v1/transactions`). 200:

```json
{"ok": true, "provider": "Example Salary Packaging",
 "budgets": [
  {"car_id": 1, "pool": "insurance", "yearly_amount": 1200.00,
   "fbt_year_start": "2026-04-01", "fbt_year_end": "2027-03-31"}
 ]}
```

`pool` is `fuel_charging`, `insurance`, `registration`, `maintenance`, `tyres` or `other`. `fbt_year_start` says which
budget year the figure is for. A car the connector can't match has no rows. A connector that doesn't offer the call
answers 404, and budgets stay as entered.

### `GET /v1/balance` (optional)

What the provider says can be reimbursed now, shown at the top of the Claims page:

```json
{"ok": true, "provider": "Example Salary Packaging", "available_reimbursement": 500.00}
```

It must ask the provider, not answer from a cache: GarageBooks also uses it to check that the session still works. A
lapsed session answers 409 with `"needs": "signin"`. A connector that doesn't offer the call answers 404: no balance
is shown, and `/v1/transactions` from today is the check of the session instead.

### `GET /v1/profile` (optional)

What the provider holds about you that its forms ask for, to fill [odometer declarations](odometer-declarations.md):

```json
{"ok": true, "provider": "Example Salary Packaging",
 "values": [{"key": "member_no", "label": "Member number", "value": "AB12345"}]}
```

The keys and labels are whatever the connector says: each value can be chosen for a form field, by its label. Values
keyed `given_name` and `surname`, if present, are also the signer's name until one is saved. The last
answer is kept. A lapsed session answers 409 with `"needs": "signin"`; a connector that doesn't offer the call answers
404.

### `POST /v1/form` (optional)

The provider's blank form at an address the owner gave, fetched with the connector's sign-in where it needs one:

```json
{"url": "https://provider.example/forms/declaration.pdf"}
```

```json
{"ok": true, "name": "declaration.pdf", "data_base64": "JVBERi0…", "sha256": "…",
 "fetched_at": "2026-05-20T10:00:00+10:00", "cached": false}
```

`sha256` is of the PDF's bytes, in hex; `cached` says the connector answered from a copy it keeps. 400 for an address
it won't fetch, 404 for none there (or no such call), 409 with `"needs": "signin"`. GarageBooks checks the hash and
size, and uses its stored copy whenever no good form comes back. The connector should fetch only from the provider's
own addresses.

### Automatic sync

Set under **Settings → Claims** (the [Scheduled jobs](scheduled-jobs.md) page links there):

| Setting | Default | What happens |
| --- | --- | --- |
| Sync payments and deductions | every 14 days | Fetches the provider's history, salary deductions and lease budgets, then the balance. Set **next on** to your pay day to keep to it. |
| Check claim statuses | every day | Only while a claim isn't finalised (not paid, rejected or cancelled). |
| Sign in when I start a new expense | on | Checks the session as the Add page opens, and signs in if it has lapsed, so the expense can be claimed once saved. |

The provider is signed in to only when one of these has something to ask. With **Email** chosen on the sign-in card
and the mailbox connected, that needs nobody: the code is read from the mailbox. Each sign-in sends one email, and a
scheduled one that fails isn't tried again for a day. With **SMS**, these run only while you are already signed in.

### Signing in

A provider that asks for a code (a text message, say) needs a person. The app drives it like this:

1. A call answers 409 with `"needs": "signin"`. The page offers **Sign in**.
2. `POST /v1/signin` with `{"channel": "sms"}` answers `{"ok": true, "state": "starting"}`. The app then polls
   `GET /v1/health` every 2 seconds, for up to four minutes.
3. When `signin.state` is `code_needed`, the page shows `signin.message` and a box for the code.
   `POST /v1/signin/code` with `{"code": "123456"}` answers `{"ok": true, "state": "checking"}`, and the
   app keeps polling.
   The sign-in card asks how the provider should send the code (**SMS** or **Email**) and, for email, a word to look for in the sender or subject (default `smart`). Both are remembered, and the choice goes to the connector in the sign-in request:
   `POST /v1/signin` with `{"channel": "sms"}` or `{"channel": "email"}` (a connector that ignores `channel` sends
   SMS). The state may also carry `since`, the UTC time the connector asked for the code. When the choice is email
   and the [mailbox](mailbox.md) is connected, each poll (every 2 seconds) also makes one small
   call for the Inbox's emails received since `since`, with a short preview of each and no attachments. The first
   whose sender or subject mentions the chosen word (default `smart`; spaces and case ignored, the match is
   loose on purpose) and whose text has exactly one six-digit number (an email is opened in full only when its preview
   holds none) has that number sent as above, once per email, so the code goes on within one poll of arriving. The
   mailbox is only read, only its Inbox, and only while a code is wanted; a failure reading it is logged and the
   box for the code stays.
   Once the provider accepts a code read this way, the app moves that one email to Deleted Items, unless you clear
   **Delete the code email** under Settings, Claims. That needs `Mail.ReadWrite`: a mailbox connected before asks to
   be reconnected there, and until then the email is left alone. Add the permission to the app registration too if
   you listed them by hand.
4. `signed_in` carries on to the claim. `failed` shows `signin.error`.

### `GET /v1/session` and `PUT /v1/session` (optional)

So a connector that loses its saved sign-in (a restart, a rebuilt container) needn't ask for another emailed code,
GarageBooks keeps a copy, encrypted, and gives it back. A connector that has no saved session, or doesn't support
this, simply answers 404 and nothing else changes.

`GET /v1/session` answers `{"ok": true, "session": "<opaque string>"}`, or 409 with `"needs": "signin"` when none is
saved. It doesn't contact the provider. `PUT /v1/session` with `{"session": "<the string from GET>"}` installs it and
answers `{"ok": true}`; it answers 400 when the string is not a saved session or a sign-in is in progress.

The session is as sensitive as the provider password: it can act as you. GarageBooks encrypts the copy it keeps
(see [Encryption of saved secrets](reference.md#encryption-of-saved-secrets)) and never logs it or shows it. The
hourly `claims_session` job saves it when it changed, and puts it back only when `/v1/health` says the connector has
none saved (`session_saved` is `false`), never over one the connector holds: a connector several GarageBooks
installations share keeps the one it has. Rotating the encryption key makes the kept copy unreadable; sign in again.

### An example exchange

The owner opens a tyres expense of $1,200.00 dated 7 November 2026. The app calls `POST /v1/preview`;
the connector finds the form needs a description:

```
POST /v1/preview            -> 422 {"ok": false, "error": "The form needs more details.",
                                    "needs_fields": [{"key": "description", "label": "What was it for?", "type": "text"}]}
```

The owner types "New tyres" and presses **Check again**; the app repeats the call with
`"fields": {"description": "New tyres"}` and gets the 200 preview above. The owner reads it, presses
**Submit claim**, and the app calls `POST /v1/submit` with `"confirm": true`. The connector answers
with `provider_id` `98765` and reference `REF0001`, and the app records them against the expense and
shows `REF0001` beside it. A week later, **Refresh claim statuses** calls `POST /v1/status` with
`{"provider_ids": ["98765"]}` and learns the claim is paid.

## How the history lines up with expenses

After each sync the app ties everything together in the same order every time:

1. **Claims to expenses.** A claim made from GarageBooks belongs to the expense it was made for (its
   `provider_id`). Any other claim line, such as one made on the provider's own site, belongs to the one expense with
   the same car, day (in `APP_TZ`) and amount, when exactly one line and exactly one unclaimed expense fit. Anything
   ambiguous stays unmatched rather than guessed at. An expense with a claim is treated as claimed, and isn't offered
   again.
2. **Payments to expenses, through their claim.** A payment goes to its claim's expense. Several part payments on
   one claim all go to the same expense.
3. **Is the claim reimbursed in full?** The payments found for a claim are added up and compared with what the claim
   should pay (the approved amounts, or the amounts claimed if none is approved yet). The expense shows
   **Reimbursed in full**, **Part paid** with the amount still to come, **Awaiting payment**, or **Overpaid**; the
   **Claims** filter on the list finds the ones that aren't in full.

A `per_km_charging` payment is the one kind that needs no expense, and is never flagged. Every other payment that
doesn't reach an expense is shown as **No matching expense**, so a claim made outside GarageBooks that matches no
expense, or an expense not yet entered, stands out.

## What the app stores

The history cache is described above. One row per claimed expense, in `garagebooks.expense_claim`: the provider's name, `provider_id`,
reference, status, the amount, the fields typed, when it was submitted, and later the approved amount,
paid date and when the status was last checked. The row appears in the [change history](reference.md#change-history).
A claimed expense can't be deleted until you remove its claim record (on its Edit page), which asks
first. Removing the record does not cancel the claim at the provider.

The connector sees the expense and invoice you send it and nothing else. GarageBooks never gives it
database access, and never sends it the other expenses.
