# Reference

## Invoice links

**Invoice links** must be `https://` (rendered as a link, so `javascript:`/`data:` are refused). Whoever opens one needs access to it, and it lasts as long as its sharing settings. An uploaded invoice's link is its plain OneDrive address, not a share link: it opens for you, signed in to that Microsoft account, and for nobody else.

An invoice kept in the [invoice folder on the server](local-folder.md) has no link at all. The expense stores the file's path below that folder, and the app serves it at `/invoice/<expense id>`, behind the same forward-auth as every page: shown in the app's own viewer page (drawn with [pdf.js](https://github.com/mozilla/pdf.js), which is bundled with the app, so no browser PDF setting matters), as the bare PDF with `?raw=1`, or saved as a file with `?download=1`. A client that isn't a browser page load (a script, a PDF reader) is sent the bare PDF. Only PDFs inside the mounted folder are ever served.

## Version and updates

The footer of every page links to this documentation and shows the installed version. A released
image also says whether it is the latest, and links to the release notes of the newer release when
there is one.

<!-- screenshot: footer-version - The footer, showing the version and an update notice -->

The version is the release tag the image was built from. A build without one (`docker compose build`,
the dev stack) shows *Development build* and never checks.

To find out whether a newer release exists, the app makes one anonymous request to the public
releases list on `api.github.com`, at most every six hours, in the background (a page never waits for
it). GitHub sees your server's address and a `User-Agent` of `garagebooks/<version>`; nothing
from your data is sent. If GitHub can't be reached, the footer simply shows the version and tries
again later. Set `UPDATE_CHECK=0` in `.env` and restart to switch the check off (and the reading of the
[compatibility record](#teslamate-version)).

The OneDrive button on the expense form shows OneDrive's logo, and the header's Dashboards link shows
Grafana's. The logos aren't shipped with the app: the
first time one is needed, the server asks `cdn.jsdelivr.net` once for a pinned copy from the
[selfh.st/icons](https://selfh.st/icons) collection (licensed [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)), checks that what comes back is a plain drawing, keeps it in memory and passes it to browsers. Nothing
from your data is sent (jsDelivr sees your server's address). If it can't be reached, a plain drawing
that comes with the app (a cloud, a bar chart) is shown instead, and the server tries again later. Set `PROVIDER_ICONS=0` in
`.env` and restart to never ask. The drawing is shown as the collection supplies it, except that the
app rebuilds it from the parts it checked and writes its inline styles as plain attributes. OneDrive is a
trademark of Microsoft Corporation; Grafana is a trademark of Grafana Labs.

An installation on a release candidate (`0.3.0-rc1`) is told about newer candidates and the stable
release that replaces them. One on a stable release is only told about stable releases.

## Outbound connections

If a firewall limits what the server can reach, these are the outside addresses the app uses, all over HTTPS (port
443). Allow the ones for the features you use. A blocked address only stops its own feature.

| Address | Used for | When |
|---|---|---|
| `api.github.com` | Checking for a newer release. | Released images, unless `UPDATE_CHECK=0`. |
| `raw.githubusercontent.com` | Reading the [compatibility record](#teslamate-version) (`/mattew124/garagebooks/main/compatibility.json`). | Only while TeslaMate is newer than this release was tested with, unless `UPDATE_CHECK=0`. |
| `cdn.jsdelivr.net` | OneDrive's and Grafana's icons. | When first shown, unless `PROVIDER_ICONS=0`. |
| `nominatim.openstreetmap.org` | [Address lookup](#address-lookup). | Unless `ADDRESS_LOOKUP=0`. |
| `photon.komoot.io` | [Addresses suggested](#address-lookup) as you type a Location. | Unless `ADDRESS_LOOKUP=0`. |
| `www.ato.gov.au` | Tax rates. | Every 7 days ([scheduled jobs](scheduled-jobs.md)). |
| `login.microsoftonline.com`, `graph.microsoft.com` | OneDrive invoice storage. Files are also transferred through other addresses that Microsoft chooses at the time, so a list of names may not be enough. | Once OneDrive is connected. |
| `fleet-auth.prd.vn.cloud.tesla.com`, `fleet-api.prd.na.vn.cloud.tesla.com`, `fleet-api.prd.eu.vn.cloud.tesla.com` | Tesla charging invoices and service history (your region's API). | Once Tesla is connected. |
| `generativelanguage.googleapis.com` | Reading invoices with Google Gemini. | Only if turned on in Settings. |
| `updateportal.skoda-auto.com` | Checking for new Škoda maps. | Only for a car you switch it on for. |
| `download.updateportal.skoda-auto.com`, `infotainment-cdn.skoda-auto.com` | Downloading map packages. | Only when you download one. |

The app also connects to addresses you give it: your notification service and your
[claims connector](#claims-connector).

Your **browser**, not the server, loads map tiles from `tile.openstreetmap.org` and goes to `auth.tesla.com` and
`login.microsoftonline.com` to sign in. Pulling a new image needs `ghcr.io` from the machine that runs Docker.

## Address lookup

The app asks OpenStreetMap's public search (`nominatim.openstreetmap.org`) where a place is, in two cases: when a
fuel receipt is chosen on the Add page (only the station's street, suburb, state and postcode as read from the
receipt's heading are sent, at most four tries; an answer is only used when it is on the street asked for), and when
an expense with a **Location** is saved, or a Tesla charging session is brought in (only that place or address text is
sent, once for each place, kept until the app restarts). For a fuel expense the station's name (its vendor) goes with
the street too, without the building number, and only an OpenStreetMap petrol station on that street is used as the
point: the street's own point can be a kilometre from the pumps. When the address isn't found on the Add page, the
station is searched for in the same way. A station OpenStreetMap tags with no suburb isn't matched by the suburb in the
search, so it is then searched for by name in a box about 6 km each way around the suburb (the suburb's own name and point
are sent), and the one on that street nearest the suburb is used. A business that changed its name (EG Australia became Ampol) is
searched for under its other names too, from [Vendor names](index.md#vendor-names): the box's petrol stations are listed and the
nearest on that street called by any of them is used. Never faster than one request a second. OpenStreetMap sees
the text, your server's address and a `User-Agent` of `garagebooks/<version>`. Nothing else is sent. Set
`ADDRESS_LOOKUP=0` in `.env` and restart to never ask. Use of the service is subject to its
[usage policy](https://operations.osmfoundation.org/policies/nominatim/).

**Suggestions while you type.** A Location box (on an expense, and in the bank statement check) lists matching
addresses after four characters, from [Photon](https://photon.komoot.io/), a free service on OpenStreetMap data (the
public Nominatim search doesn't allow this). Picking one fills the box and saves its map point; typing your own text
works as before. Only the text in that box is sent, by the server (with a box around Australia when `APP_TZ` is an
Australian zone), after a short pause in typing. The public server is for fair use and may be slow or down, in which
case nothing is suggested. `ADDRESS_LOOKUP=0` switches it off too.

## Database connection

The app connects as `DATABASE_USER` with `DATABASE_PASS` to `DATABASE_NAME` on `DATABASE_HOST` (default `database`, the TeslaMate service name) and `DATABASE_PORT` (default `5432`). Set the last two in `.env` only if TeslaMate's database runs under another name or port. `DATABASE_URL` (a full `postgresql://` address) replaces all of these when set.

## TeslaMate version

Each release is tested against one TeslaMate release (named in the README and in `garagebooks/compat.py`). TeslaMate has no stable database schema, so on start the app compares the newest migration in TeslaMate's `schema_migrations` table with the one it was tested against. If the database is **newer**, the app still runs, and holds TeslaMate's figures back: the odometer look-up, TeslaMate's charging costs and the totals that need them say *unavailable* for the cars TeslaMate tracks, with the reason on the Cars page, at the top of the dashboard and in the log. Everything you entered is unaffected. The figures return by themselves once your release is confirmed with that TeslaMate, or you upgrade to one that lists a newer TeslaMate. A release is confirmed after it is out: each day the newest stable release and the newest candidate run their own tests against the latest TeslaMate, and those that pass are recorded in [`compatibility.json`](https://github.com/mattew124/garagebooks/blob/main/compatibility.json). While TeslaMate is newer than your image was tested with, the app reads that file from `raw.githubusercontent.com` (at most every six hours; GitHub sees your server's address and a `User-Agent` of `garagebooks/<version>`, and nothing from your data is sent). `UPDATE_CHECK=0` switches this off too. `ALLOW_UNTESTED_TESLAMATE=1` (in `.env`, restart to apply) uses them anyway and logs an error; use it only for a short while, since a changed table can make the figures wrong. The state is written to the log once each time it changes: at `WARNING` when figures are held back (the line starts `TeslaMate: untested; its figures are held back`), and at `ERROR` when `ALLOW_UNTESTED_TESLAMATE=1` uses them anyway, so a log alert can watch for it. A phone notice is optional too: tick the box under Notifications on the Settings page. An older TeslaMate is not held back. If the role cannot read `schema_migrations`, the app warns and carries on.

## Without TeslaMate

TeslaMate is optional. GarageBooks keeps its own list of cars (the Cars page): the cars TeslaMate tracks are added to it automatically, and any other car, electric or not, is added by hand. What TeslaMate would supply is then entered by hand: the odometer on your expenses, and charging or fuel costs as expenses in the **Charging** and **Fuel** categories.

The app looks at the database once a minute and is in one of four states, shown on the Cars page:

| State | When | What happens |
| --- | --- | --- |
| Connected | TeslaMate's tables are there, readable, and a tested version | Its odometer and charging costs are used for the cars it tracks |
| Not configured | No TeslaMate in this database | Nothing is missing: everything comes from what you enter |
| Untested | A newer TeslaMate than this release was tested with | Its figures are held back, as above |
| Unavailable | Its tables can't be read (permissions, or a table that changed) | The same, with the error as the reason |

Held-back figures are shown as *unavailable*, never as zero, and nothing else stops. When TeslaMate appears, is repaired or is upgraded past, the app notices within a minute, with no restart: it adds TeslaMate's cars, and rewrites the dashboard and the `garagebooks.ownership` view to match. GarageBooks reads TeslaMate's `cars`, `positions` and `charging_processes` tables, and writes only one thing: the `cost` of a charge, when you've connected [Tesla invoices](tesla.md) and left **Set the cost in TeslaMate** on, and none of its own tables points at them, so TeslaMate can be removed, or delete a car, without touching your expenses.

## Scheduled jobs

`SCHEDULER` (in `.env`, restart to apply) says where the periodic work runs: `app` (the default, a background
thread in the app), `worker` (a second container from the same image, started with `docker compose --profile
worker up -d`) or `off`. See [Scheduled jobs](scheduled-jobs.md).

## Cost after tax in the database

For queries of your own: `garagebooks.expense_after_tax('Australia/Brisbane')` returns every expense with its car,
date, amount, whether it counts as paid from the package (`packaged`) and `effective_cost`, what it costs after
tax (the invoice amount for one paid personally, and null for a packaged one while no tax bracket is chosen for its
income year or an earlier one).
The argument is the time zone that decides which lease covers an expense's date. It reads no TeslaMate table.
`garagebooks.marginal_rate('employee', date)` is the rate used for a date (the income year's bracket plus the
Medicare levy), and `garagebooks.tax_position(person, income_year)` says where it comes from;
`garagebooks.tax_bracket` holds the ATO's brackets by income year and `garagebooks.tax_choice` what is chosen in
Settings. `garagebooks.lease_income_year()` gives each lease's payments, your tax saved and, for an associate lease,
the associate's depreciation and extra tax by income year, and `garagebooks.after_tax_by_income_year(tz)` adds the
running costs after tax per car and income year (what the dashboard's after-tax cost of ownership row draws).
`garagebooks.ev_charging_rate` holds the ATO's home charging rate (cents per km) by FBT year. The rules are on
[Novated lease calculations](lease-calculations.md#cost-after-tax-l5).

## Logs

`docker logs` shows gunicorn's request lines plus the app's own events. `LOG_LEVEL` (`debug`, `info` the default, `warning`, `error`; set in `.env`, restart to change) sets both. `info` records startup, the update check's result, schema changes, expenses saved, updated or deleted, OneDrive sign-in and upload results, and anything the invoice folder on the server refuses (a missing folder, no permission). `debug` adds detail such as retries and, for Tesla, one line per call to Tesla (method, path, status, size and Tesla's short reason for a refusal). Tokens, secrets, vendors, notes and amounts are never logged, except that file names, which can contain a vendor, appear at `debug`. At `debug` the app also keeps each document it reads (a receipt or invoice you upload, an import scan) in memory, in `/dev/shm/garagebooks-debug/` inside the container, named by its hash, newest 20 only, so a read that found nothing can be reproduced: the log line for the read ends `kept=<path>`. A photo is kept twice, as taken (`prefill original kept=<path>`, with its own extension) and as the PDF made from it after the page was cropped and straightened, so a crop that went wrong can be reproduced. `docker cp` can't read from memory, so copy a file out with `docker exec <container> cat <path> > <file>`. It is never written to disk and is lost when the container restarts, but it is the document itself, so turn `debug` off again when you've finished.

## Change history

![The History page, listing each change with who made it](images/history-page.png)

A trigger in the `garagebooks` schema writes a row to `garagebooks.change_log` for every insert, update
and delete of an expense, a category or a recorded [claim](claims-connector.md#what-the-app-stores), with the time, the whole row before and after (as JSON) and who
made the change. Because it is in the database, changes made by other tools straight in the database
are recorded too. An update that changes nothing (saving a form untouched) is not recorded. The log is
append-only: a second trigger refuses any update, delete or truncate of it, and the restricted database
role from `scripts/provision-db.sh` is granted only `SELECT` and `INSERT` on it. Nothing is recorded for
changes made before this version first started. The **History** page shows 50 entries at a time, in
`APP_TZ`.

The log holds the same vendors, notes and amounts as the expenses, so a database backup holds them too.
Deleting an expense does not remove its history.

**Who** comes from `AUTH_USER_HEADER`, the name of the request header your forward-auth gate sets to the
signed-in user (`X-authentik-email` for Authentik, `Cf-Access-Authenticated-User-Email` for Cloudflare
Access). Set it in `.env` and restart. It is unset by default, and then every change shows as *unknown*.
Set it **only** when the proxy removes that header from requests it receives from clients and
sets it itself, as the gates above do: otherwise anyone who can reach the app can put any name in the
log. The value is trimmed to 200 characters, with control characters dropped. Changes made outside the
app have no name either way.

## Claims connector

`CLAIMS_CONNECTOR_URL` (with `CLAIMS_CONNECTOR_KEY_FILE`, a private key file that signs each request; the
shared `CLAIMS_CONNECTOR_TOKEN` and `CLAIMS_CONNECTOR_TOKEN_FILE` are deprecated) turns on claiming expenses from a salary packaging provider through a separate connector
service. Unset, the feature is invisible and its addresses answer 404. The settings, what the connector
is sent and the protocol it speaks are on the [Claims connector](claims-connector.md) page.

## Timezone

Date and time are entered in `APP_TZ` and stored as `timestamptz`. TeslaMate's `positions.date` is naive UTC; the odometer lookup converts before comparing.

## Notifications

The address notices are sent to is set on the Settings page, not in `.env`. It is a secret, so it is never
logged, shown back or put in an error; it is stored unencrypted in the `garagebooks` schema, so a database
backup holds it. An ntfy access token, if you set one, is kept encrypted with
`GARAGEBOOKS_ENCRYPTION_KEY`. Sending is by the `notifications` scheduled job, every 15 minutes. See
[Notifications](notifications.md).

## Encryption of saved secrets

The sign-ins and keys the app saves (OneDrive and the mailbox, Tesla, the AI key, an ntfy token and the claims
session) are encrypted by the app before they reach the database, with `GARAGEBOOKS_ENCRYPTION_KEY`:

- **Cipher:** AES-256-GCM, an authenticated mode, so a value that is changed or copied from another place fails to
  open instead of decrypting to something else. Each value has its own random 96-bit nonce and a 128-bit tag.
- **Key:** the AES key is derived from `GARAGEBOOKS_ENCRYPTION_KEY` (256 random bits) with HKDF using SHA-384, so
  the key you give is never used directly.
- **Why not XTS:** XTS has no authentication and is meant for whole disks or volumes (sector by sector). For
  values the app saves, an authenticated mode is the right one. Encrypting the volume under the database or the
  invoice folder is a separate layer, done by the host.
- **Older values:** up to version 0.7 the values were Fernet (AES-128-CBC with HMAC-SHA-256). They are still read,
  and the app saves each one again in the current format when it starts (the log says how many).

These are the algorithms the Australian Government Information Security Manual (ISM) lists, but using them is not
an assessment against it: key management (keeping the key out of backups, rotating it) is yours. The sign-in
steps of Microsoft and Tesla fix their own use of SHA-256 (PKCE) and the connector's token identifier is an RFC 7638
thumbprint; those are protocol requirements, not storage.

## CSRF protection

POSTs must carry a same-origin `Origin`/`Referer` header (CSRF guard). Plain `curl` needs `-H 'Origin: https://your-host'`.

## Not covered yet

Depreciation or resale value (so "TCO" is spend, not net cost), deleting invoice files from the app (it removes the link; the file stays), deleting categories.
