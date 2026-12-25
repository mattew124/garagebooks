# Changelog

All notable changes to garagebooks. Version numbers and the candidate-to-stable
steps are in [RELEASING.md](RELEASING.md). Newest first.

Each entry says what an installer must do to upgrade. Where nothing is said, pull the new image.

<!-- towncrier release notes start -->

## 0.7.0-rc3 - 2026-12-25

A release candidate made automatically after the tests passed against the latest TeslaMate release.

### Breaking changes

- Back up the database before this version first starts. It saves every encrypted secret again in the new AES-256-GCM format (the OneDrive and Tesla secrets and sign-ins, the language-model key and the notification token), and an older GarageBooks image can't read that format. To go back to an older version afterwards, restore the backup, or reconnect OneDrive and Tesla and re-enter the keys. Upgrading needs nothing else: `GARAGEBOOKS_ENCRYPTION_KEY` stays the same.

### Added

- **Accept a new invoice from the ntfy notice without opening the browser or signing in.** Tick **Accept a new invoice straight from its notice** under Settings → Notifications (it links to how to set it up): the server imports it at once, and the notice changes to say so.
- **Links in notifications.** Each notice now links to the page where you deal with it (tap it, or its button, in ntfy). It needs the app's address set in Settings.
- **New invoice notices.** When the scheduled mailbox or OneDrive scan finds a new invoice in a car's folder, a notice gives what was read from it (date, category, vendor, amount), an **Accept** button that opens the import page for that invoice alone, and an **Open invoice** link to the file or email. What a folder already holds when first watched is not told. While it is on, the *Emails waiting to import* notice is not sent. The restricted database role needs `scripts/provision-db.sh` run again for the new tables.
- **Settings, Vendor names** lists the names that are one business (Woolworths Caltex, EG Club and Ampol; Coles Express and Shell) and lets you add your own. A fuel receipt's vendor on the Add page is now the business it has become (a station called "Liberty Exampleton" gives Liberty), and the dashboard's *Fuel by vendor* adds old names to it. Saved expenses are not rewritten.
- **`LOG_LEVEL=debug` also keeps a photo as it was taken.** The photo sent to the Add form is kept in memory (`/dev/shm/garagebooks-debug/`) beside the PDF made from it, so a crop or straightening that went wrong can be reproduced. It shares the cap of the newest 20 files.
- **`LOG_LEVEL=debug` keeps the documents it reads.** Each receipt, invoice or import scan the app reads is kept in memory (`/dev/shm/garagebooks-debug/`, newest 20, lost on restart) and its path is logged, so a read that found nothing can be reproduced.
- A charging receipt that isn't Tesla's (AmpCharge, say), imported or added by hand, is linked to TeslaMate's charge for that day when there is exactly one, so its row shows a Charge link as a Tesla invoice's does. The amount and TeslaMate's own cost are left alone.
- A lease's yearly cost now includes the post-tax contribution's GST, the provider's fee, a one-off setup fee (see the setup fees entry) and depreciation as your tax return shows it, which you can enter per income year on the FBT year report in place of the calculated figure. A new **Savings and costs by income year** panel splits each year into those parts: the post-tax contribution is shown there as a cost and is never an expense.
- A new expense that can be claimed is offered for claiming: after Add expense or an import, the list says **Ready to claim** and links to the Claim page, and a new **Expense ready to claim** notice follows for invoices accepted from a notification. The new `claims_watch` job fetches the provider's history when something new could be claimed, so the notice is only sent for an expense the provider doesn't already hold. Nothing is submitted until you press Submit claim.
- Added a cryptographic bill of materials (CBOM): `make cbom` lists the cryptography the code, its libraries and the image use as CycloneDX 1.7, and CI fails on new weak or disallowed cryptography that `cbom/baseline.json` does not accept with a reason (docs/cbom.md).
- An expense has a service date and time, apart from the invoice date and time, and can list further times the work was done (the other two tyres, fitted later), each with its wheels and odometer. Reminders count from the latest time done and the odometer then, the form fills the odometer from TeslaMate for the service time, and the estimated odometer is for it. A blank service time means the invoice moment, so claims and financing still go by the invoice. An import row reads the service date from an invoice that states one, a further time's blank odometer is filled from TeslaMate when the expense is saved, and an expense's page shows when each wheel was last done.
- An invoice kept in OneDrive now opens through the app instead of linking out to onedrive.live.com, so it works where OneDrive is blocked or the device isn't signed in to Microsoft. The app fetches the PDF with its own OneDrive sign-in, in the list, on an expense, on the edit page and for attached documents and the Grafana dashboard's Invoice column.
- An invoice opens in the app's own viewer page, drawn with pdf.js (bundled, Apache-2.0), so it shows even when the browser is set to download PDFs. The viewer is titled as the expense is, opens at no more than the page's actual size, zooms from 10% to 300% with the percentage shown, has Fit, Download, and offers "Open in the browser's viewer". Every invoice link (list, expense page, edit form, lease form, the Grafana dashboard) gets it, for invoices in OneDrive and in the invoice folder alike.
- Automatic sync with the claims provider, set on the Claims page: payments and deductions every fortnight, claim statuses daily until finalised, and a sign-in check when you start a new expense. It signs in first, with the emailed code read from the connected mailbox, only when there is something to ask.
- Each release publishes VEX statements (OpenVEX) saying which of the image's high and critical findings affect GarageBooks and why, attested against the image.
- Importing from a folder, OneDrive or the mailbox remembers what it read of each file or email, so a file offered again in a later session isn't downloaded and read (OCR) again; it is read again only if the file changed or the reading method was improved. A possible duplicate now says what to do with it: skip it (an exact match that adds nothing, ticked Skip), attach the file to it (no invoice yet, or the file fills a blank odometer or vendor), or compare it (with what differs listed).
- Importing recognises a PDF by its content (a SHA-384 hash): a file whose bytes match one already imported, attached or uploaded for the car (from OneDrive, the mailbox, the invoice folder or the Add form, under any name) is shown as an identical file with a link to its expense and skipped.
- Reading with AI can now read a photo whose text the Add page couldn't (a small or blurred photo from an older phone): tick **Also send a photo when its text can't be read**. It is off by default, asks once per photo, and a new **Most requests a day** limit (20 unless changed) stops asking before a free tier is used up.
- Settings → Bank statement check: upload a bank's CSV to see which expense and car each payment is, and add the fuel payments that aren't recorded.
- Settings, Scheduled jobs has a button that moves saved fill-ups to their petrol station's own point, 25 at a time. On a fuel receipt Gemini is also asked for the odometer (handwritten ones too) and the station's street address, and a station's suburb is kept out of its vendor name so fill-ups group by station.
- The Claims page shows the balance available to reimburse, if the claims connector offers it.
- The SBOM run reports which high and critical findings are in packages the app actually loads, and which are only installed.
- The backup page explains upgrading TeslaMate's PostgreSQL, and why only the database may run until the restore finishes.
- The claims page now says when the provider's saved sign-in ends, and GarageBooks keeps a copy of the connector's saved sign-in, encrypted, giving it back if the connector loses it (a restart, a rebuilt container) so another emailed code isn't needed. Needs a connector that supports `GET`/`PUT /v1/session`; others work as before.
- The claims page now shows when the connector last checked the provider's sign-in, and says "Not signed in: the provider no longer accepts the saved sign-in" (with the sign-in card) as soon as the connector's daily check finds it has expired, instead of only when a sync or claim fails.
- The expense form has an Estimate button beside the odometer for a car TeslaMate does not track, which works the figure out from the car's recent readings.
- The import offers to make the lease from a lease form that has none yet (ticked by default, from the dates, payment and budgets the form states), and keeps the form with it. Tick all and Untick all buttons sit above the Import and Skip columns.
- Vendor names: EG Group and EG Fuel (as a bank statement shows an Ampol site) are built in as Ampol, and Liberty Oil and Liberty Fuel as Liberty.
- With a claims connector, the lease page can check the lease form against the salary the provider really took (post-tax contribution, the GST on it, the pre-tax lease payment and the admin fee, for the latest pay and by income year). It reads from the connector's new optional `POST /v1/deductions` and stores nothing.

### Changed

- **Accept on a New invoice notice imports it.** Accept now imports the invoice as the notice describes it, at once, and opens the expense list. **Open** (and tapping the notice) shows the import page for that invoice with its PDF to check first. Accept opens the invoice to check instead when it may be a duplicate, isn't an invoice, or something wasn't read. The restricted database role needs nothing new.
- **TeslaMate 4.6.0.** Tested with TeslaMate 4.6.0 (it was 4.5.0). Nothing to do on upgrade: pull the new image. A TeslaMate database up to that release no longer has its figures held back.
- A test checks that every cell of an expense row sits in its row, and `make setup` installs the Chromium build the venv's Playwright needs.
- An associate lease can be ticked as the car's first lease: its depreciation then starts from the FBT base value, and a renewal carries on from where the car's last lease ended. The figures from your tax return check each year and replace the calculated one.
- An associate lease's depreciation no longer falls back to the car's cost: it comes from the figures entered from your tax return, or from a value for depreciation if one is entered on the lease.
- An expense paid from the package now costs its ex-GST amount less the tax saved on it, in full. It is no longer split by the lease's pre-tax and post-tax payments: the provider's post-tax contribution is set by the car's value, not by any expense, so a fuel receipt of $95.80 at a 37% rate costs $54.87 after tax, not $70.98. The expense list, the FBT year report and the dashboard all follow.
- Every expense dated within a lease (except a purchase) is now treated as paid from its package, whatever its category budget pool, so the Paid from choice is no longer offered on the expense form (an expense that already has one keeps it). Lease budgets only record the yearly amounts and no longer affect what an expense costs after tax.
- GarageBooks logs a warning, once, when the claims connector's signing key is still Ed25519, asking for a P-384 key in its place.
- Requests to the claims connector are now signed with a P-384 key (ES384, ECDSA with SHA-384) instead of Ed25519, which the Australian Government's ISM approves. A P-384 `CLAIMS_CONNECTOR_KEY_FILE` is used as soon as you set one (`openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-384`), and give the connector its public key; an Ed25519 key still works until you replace it, so nothing breaks on upgrade.
- Saved sign-ins and keys are now encrypted with AES-256-GCM under a key derived from `GARAGEBOOKS_ENCRYPTION_KEY` with HKDF-SHA-384, instead of Fernet (AES-128-CBC). The same key is used and older values are still read; each is saved again in the new format when the app starts (see the breaking change about going back to an older version). Fingerprints and cache-busting hashes in logs and static files use SHA-384.
- Supports PostgreSQL 16 to 19, as TeslaMate does: the tests now run on PostgreSQL 19, and again on 16.
- The CBOM tool is now the separate public project cbom-kit, pinned in `cbom/kit.ref` and used the same way by `make cbom` and by CI. The generated CBOM is unchanged apart from the tool name, version and serial number.
- The CycloneDX SBOMs embed the vulnerabilities known when they were made, less those the VEX statements rule out, so SBOM viewers show them.
- The bank statement check fills in the vendor and location of the fuel expenses it matches, nothing is ticked to add to start with, and each table has Tick all and Untick all.
- The bank statement check leaves a payment unticked when a fill-up no other payment matched is within three days, such as the rest of one part paid by gift card.
- The claims sign-in card now says what is happening at each step: waiting for the provider's email, having found it and sent its code, and waiting for the provider to accept the code, instead of "Working on it".
- The default Gemini model for reading with AI is now `gemini-3.5-flash-lite`: it suits a free tier and answers a photo in seconds, where `gemini-flash-latest` timed out. A model you chose yourself is unchanged.
- The header, page and footer now share one centred container up to 90rem wide, so the expense list uses the room on a wide desktop without scrolling sideways, and every page stays centred.
- The lease page shows the post-tax payment that cancels FBT, for a year and a pay. The lease payment is no longer a budget pool. The lease form asks for a car's cost only for a lease that isn't an associate's, the first lease and renewal depreciation start values are labelled as such, and the provider's admin fee is counted once where two leases are active on the same pay.
- The one-off setup fee is now yours, not the associate's: a new **Setup fees** page (linked from the lease page) records it with its invoice and the leases it covers (one invoice can cover several cars), and the OneDrive, Outlook and folder imports offer a setup fee invoice as such, guessing the leases from its date. Setup fees entered on a lease move to the new page. The provider's admin fee is described as one fee shared by the leases active on a pay.
- With "Also send the photo" ticked (Settings, Reading with AI), a photo you add is sent to Gemini whenever a field is still blank, not only when the amount couldn't be read: OCR rarely gets everything (the fuel type, a handwritten odometer).
- With a claims connector, a lease's yearly figures now use the salary the provider really took (lease payments, post-tax contribution, the GST on it and the admin fee), with the lease form for the pays it hasn't taken. "Check against the provider" shows the lease form's figures beside the real ones.

### Fixed

- **A photo that fails to upload says so.** A dropped connection while a photo is sent to the Add form now reads "The file didn't upload", and a request that arrives with no file says it didn't arrive, instead of "Couldn't read the invoice" and "Choose a PDF or a photo first".
- **A receipt with crooked torn edges is no longer warped when a photo of it is tidied.** The edges of a receipt are rarely parallel to its printed lines, and squaring them up tilted the text. A sheet whose opposite edges are close to parallel is now only cut out and levelled by its text; a sheet photographed at a real slant is still squared up.
- **An invoice in the wrong car's folder is no longer offered as that car's expense** (charging for a petrol car, or fuel for an electric one). Its notice says it may be another car's invoice, and has Open but no Accept.
- A OneDrive invoice opens in the browser again when its PDF has some bytes before the `%PDF-` header (some scanners and generators write them), as uploads already allow. It was sent as a download.
- A fuel expense's map point is now the petrol station itself: its name is searched for on the receipt's street, and only an OpenStreetMap petrol station on that street is used, instead of the middle of the street (which could be a kilometre away). When the address isn't found on the Add page, the station's name is searched for too. Points already saved are unchanged until the location is edited.
- A lease with no value or cost entered for the car showed depreciation on the ATO's car limit; it now shows depreciation and the household figure as unavailable.
- A petrol station is now looked up on the map under its business's other names too (Vendor names): a site that was EG Australia and is now Ampol is found, even though OpenStreetMap still names it EG Australia.
- A petrol station that OpenStreetMap has no suburb for (a Liberty on a highway, say) is now found: when the search with the suburb finds nothing, it is searched for by name in a box around the suburb. Before, such a fill-up was placed on the street's own point, which could be a long way from the pumps.
- Importing an invoice that says only "air filter" on a car without an engine ticks the Cabin air filter, instead of an engine item the form would hide.
- Importing from a folder, OneDrive or the mailbox: **Attach to** now also offers similar expenses you have already saved, and its row no longer wraps one letter per line. The Location field now sits under Vendor instead of overlapping Amount and Odometer.
- Saving or renaming a fuel type, or adding a category, with a name another request had just saved no longer shows an error page: it says the name already exists.
- Signing in to the claims provider by email found no code because the provider's emails now say "Smart" rather than "Smartsalary" in the sender and subject. The word to look for now defaults to `smart`, and a saved `smartsalary` is treated the same.
- The Add page works out whichever of the amount, litres and price per litre a fuel receipt leaves out from the other two, and Gemini is asked for the fuel type (one from your list) when the receipt's text doesn't name it. A lone litres or price figure read by Gemini is no longer thrown away for want of a partner.
- The Edit link in the expense list's rows view lines up with the rest of its row again.
- The buttons at the top of the claims page now say what they do when you hover over them. Signing in to the claims provider by email now waits ten minutes for the code, as the connector does (it gave up after four), and the app's log says how many emails it found and how many were from the expected sender when no code was found.
- The container image's Debian security updates are now refreshed daily in the build, so a fix released after a cached layer was made reaches the image and no longer fails the vulnerability scan.
- The import page no longer ticks a service item that does not suit the car (an engine air filter on an electric car), and a row that names service items with no category read is given Service. The service items on the Add and Edit forms no longer leave gaps where the ones that do not suit the car are hidden.
- The page for one expense now opens TeslaMate's Charge Details on the charge's own start and end, as the list and the edit form do, instead of a window round the invoice's date.
- The service date, service time and further times show only on Service and Tyres (per-wheel) expenses, on the Add and Edit forms and import rows, and are not saved for any other category. A service asks which wheels for a further time only when a per-wheel item is ticked.
- With the least-privilege database role (db/grants.sql), the claims provider's sign-in can now be kept.
- `make ship` no longer leaves the dev stack on an old image when GitHub answers with an error while a merge is being waited for: the waiter retries, watches the run again if the watch is cut off, and reports a failure instead of stopping silently. Deploys from merges close together still take turns on a lock, which now gives up with a message after `SHIP_LOCK_SECONDS`.

### Dependency updates

- Bump cryptography from 50.0.2 to 51.0.1 (#225)
- Bump playwright in /tests/browser in the playwright group (#223)
- Bump playwright/python (#230)
- Bump the python-minor-and-patch group across 1 directory with 5 updates (#231)
- The development requirements pin `playwright`, so the Chromium build the browser tests need is the same on every machine.

## 0.7.0-rc2 - 2026-12-07

The second candidate makes choosing each car's folder quicker, and tidies the Settings pages. See 0.7.0-rc1 below for
what this version brings.

**To upgrade:** pull the new image. On the restricted database role (`SKIP_MIGRATE=1`), re-run `scripts/provision-db.sh`
first: this candidate adds the tables that hold the mailbox's folder names.

### Changed

- Choosing a car's folder (OneDrive, server folder or mailbox) now starts one level above the folder already chosen for it, or for another car.
- Mailbox folders open from a listing kept in the database, as OneDrive's do, instead of waiting for Microsoft on every click.

### Fixed

- Settings pages: a confirmation message ("Mailbox connected", say) no longer pushes the sidebar to the right and squashes the page.
- Settings, Tax: the tables fill the page instead of scrolling sideways. With an associate lease, each person has their own table.

## 0.7.0-rc1 - 2026-12-07

This release brings tolls in from Linkt, with a Trips and tolls dashboard; a photo of an invoice taken on a phone
becomes a straightened PDF; reminders are grouped by car with their history; Škoda owners can be told of new
infotainment maps and download them; and Settings is reorganised, with a choice of which notifications are sent.

**To upgrade:** pull the new image. If your Microsoft app registration only has `…/onedrive/callback`, add
`…/microsoft/callback` first. On the restricted database role (`SKIP_MIGRATE=1`), re-run `scripts/provision-db.sh`.

### Breaking changes

- **Every Microsoft sign-in uses `…/microsoft/callback`.** Connect mailbox asked for `…/onedrive/callback` on an older
  registration. The old address is now gone for OneDrive too. Existing sign-ins keep working; if the
  registration only has `…/onedrive/callback`, add `…/microsoft/callback` as a **Web** redirect URI before the next
  sign-in.

### Added

- **Copy a downloaded map to an SD card in the server**, with the optional host helper `scripts/map_card.py`
  (see the Reminders documentation). A finished download now sends a notification that opens the page.
- **Each open reminder lists the times it was done before,** with the date, odometer and expense (if any).
- **Estimated odometer** for cars TeslaMate doesn't track: an expense with no reading shows one worked out from the readings near its date. It is never saved.
- **Import tolls from Linkt.** **Settings → Linkt toll import** reads the CSV of a Linkt account's History: each trip is a toll in a **Tolls** category (made on import if you have none), with the road as its vendor, for the car it was (by the dates cars were bought and sold, asking once for each tag or plate when more than one car was owned), and the account's fees and credits come across too. Payments (top-ups) are left out. As with the aCar import, every toll is shown to check, correct and untick before anything is saved, and a toll that matches an expense you already have is flagged and left unticked. Tolls from before any car you have are flagged, with a card to make a car for them. The app adds its new table itself; installers on the restricted database role (`SKIP_MIGRATE=1`) re-run `scripts/provision-db.sh` first. See *Importing tolls from Linkt* in the docs.
- **Infotainment map updates (Škoda, off by default).** On the Reminders page, a Škoda with a VIN can be checked
  weekly against Škoda's update portal; a new map release becomes a reminder. Checking sends the VIN to Škoda.
- **Map updates: full details and a download button.** The map card shows the version, region, week, size and
  package, and can download the package into a maps folder (a NAS share) over many connections.
  **To use downloads:** set `MAPS_HOST_DIR` and add `docker-compose.maps.yml`; see the Reminders documentation.
- **Reminders are grouped by car,** and one can be added to all cars of a type, or all cars, at once. Sold cars get no new reminders.
- **Suggested reminders take your own intervals:** months and km are editable beside each before it is added.
- **Tolls get an odometer reading and a place.** The Linkt import takes both from TeslaMate for a car it tracks, and reuses a gantry's place for other cars. Installers on the restricted database role (`SKIP_MIGRATE=1`) re-run `scripts/provision-db.sh`: it now grants reading `latitude` and `longitude` of TeslaMate's `positions`.
- **Trips and tolls dashboard:** toll costs by day and road, and a map of the route with a marker at each toll.
- A photo of an invoice taken at a slant is squared up before it is saved.
- Add and Edit: **Take a photo** of an invoice on a phone or tablet. A photo is cropped to the paper, straightened and turned the right way up before it is saved as a PDF, and the form shows that page first.
- Settings → Notifications lists every kind of notice with its own on/off box, the reminders that will notify you and
  what was sent lately.
- `map_card.py format` makes an SD card MBR with exFAT. The helper now accepts exFAT, and refuses a card that isn't
  MBR or is under 32 GB. Reinstall the script, with `exfatprogs` for formatting.

### Changed

- **Settings is one page link with a sidebar.** The header's dropdown is gone; Categories moved from the header into the
  sidebar, and the long Settings page is split into General, Invoice files, Tax, Notifications, Reading with AI and
  Scheduled jobs, each with its own Save.
- **Tesla: no vehicle list and no app registration.** Cars get their VIN from Tesla's own charging records, matched to
  TeslaMate's, or from the Cars page. Tesla is never asked for its vehicle list, so its *412 Unregistered account* can't
  stop a sync. The *Register the app* step is gone (sign-in is now step 2). Upgrade: pull the new image.
- **ntfy: server, topic and access token.** The boxes are no longer masked while you type, an access token can be
  sent (so a server that denies anonymous publishing works), **Save and create topic** publishes the first message,
  notices carry a priority and tag by urgency, and a failed send is retried. An address already saved keeps working.
  Saving a token needs `GARAGEBOOKS_ENCRYPTION_KEY`.
- Changelog entries are now one file per change in `changelog.d/`. Nothing for installers to do.
- Suggested reminders are at the top of the Reminders page.
- The SD card helper deletes an earlier map from the card before copying, and takes `--hook` to run a command of
  your own when a map arrives or a copy ends. Reinstall `scripts/map_card.py` to get it.
- The map card's "Stop checking" button is now "Turn off weekly check".
- The provider sign-in card links to the mailbox setup (opens in a new tab) when no mailbox is connected.
- The provider sign-in card notices a mailbox connected in another tab when you return to it.

### Fixed

- A car's model year can be entered as it is written, such as MY19, and is shown that way on the Cars page.
- A map download's progress updates by itself (the Update progress link did nothing), and the map card's two buttons line up.
- A reminder's earlier times include the expenses for its service item or category.
- Adding a reminder to several cars skips those that already have it.

## 0.6.0-rc1 - 2026-12-05

**Tesla invoices, receipts that read themselves, and a fuller picture of what a car costs.** GarageBooks can now
connect to your Tesla account to bring in each charging invoice and service visit, and set the matching TeslaMate
charge's cost to the invoiced amount. A receipt, scan or phone photo is read into the expense (the date, amount,
vendor, litres and address), with an optional Google Gemini fallback for what the built-in rules can't read.
There is more besides: fuel types and a fuel dashboard, a Location for every expense, reminders that start from how
often a job is done, an after-tax cost of ownership on the dashboard, service items, an aCar import, and a
sign-in code the claims feature can read from your mailbox. It also brings everything in 0.5.0-rc1.

**To upgrade:** pull the new image; the app adds its new tables and columns itself. Installers on the restricted
database role (`SKIP_MIGRATE=1`) re-run `scripts/provision-db.sh` first: it grants the new tables, and
`UPDATE (cost)` on TeslaMate's `charging_processes`, the only write to TeslaMate, used only while **Set the cost in
TeslaMate** is on the Tesla page. Reading documents with AI and the Tesla sync are off until you set them up, and
both need `GARAGEBOOKS_ENCRYPTION_KEY`.

- **Development:** every green push to the default branch now publishes a dev image, `:edge` (and a fixed
  `:sha-<commit>`), which is not a release and never moves `:rc` or `:latest`. `make ship PR=<number>` merges a pull
  request, waits for that image and runs it on the main dev stack. Nothing for installers to do.
- **Reading documents with AI (optional, off by default).** When the Add page's built-in rules leave the date,
  amount, vendor, category or fuel figures blank, they can be asked of Google Gemini. Only the document's text is
  sent, with card, terminal, approval and account numbers taken out, and an answer is only used if its figures are
  printed in the document and add up. The box under the file names what the AI read, and those fields are outlined
  until edited. Turn it on in **Settings → Reading documents with AI** with an API key from Google AI Studio; it
  needs `GARAGEBOOKS_ENCRYPTION_KEY`, which keeps the key encrypted. See *Reading documents with AI* in the docs.
- **Reminders start from how often.** Say how often (months, km or both) and when it was last done (filled from the car's
  latest matching expense) and the next due date and reading are worked out; leave the frequency empty for a one-off. The
  Reminders page offers **Suggested reminders** for the service items, insurance and registration you have expenses for,
  at standard intervals (engine oil and oil filter are now 12 months or 15,000 km), and saving an expense with service
  items goes to them. Nothing is added until you tick and confirm.
- **Duplicates of insurance and registration are caught.** The same bill imported twice (from an invoice, then from
  aCar) was missed because one copy is dated when it was issued and the other when it was paid, weeks apart, and the
  amount can differ by a little. For categories with a period, a match is now within 45 days and 1% of the amount, and
  never a refund against a premium. Fuel and everything else keep 14 days and the exact amount.
- **Fuel: types, a vendor pie, after tax, and links.** Fill-ups can carry a **fuel type** from a list you edit on the
  Categories page (Unleaded 91, Premium 95 and 98, E10, Diesel and LPG to begin with), read from a receipt's pump line. The Fuel
  dashboard gains a **Fuel by vendor** pie, a **Cost shown** choice at the top (Invoice or After tax) for its cost panels, and the
  table links each fill-up to its expense and shows its type. The dashboard is rewritten on the next start of the app. A new
  table and column are made by the app itself; with the least-privilege path (`db/grants.sql`) run it again once.
- **A receipt added to a saved expense is read.** Choosing a fuel receipt (or any invoice) on an expense you are editing
  now fills the fields that are empty, as on the Add page, and offers the receipt's figure where it differs from what
  is kept. A saved invoice shows as a link, with **Replace the invoice** behind a disclosure, and the link is no longer
  an editable text field.
- **Open an expense by clicking it; Cars first in the menu; one TeslaMate fix.** A click on a row or tile in the
  expense list opens a read-only page for the expense (with **Edit** on it). The menu now starts with **Cars**, then
  **Expenses** (was "All"), **Reminders**, and keeps Cars and Reminders in the bar on a phone. **Fill from TeslaMate**
  is no longer shown beside the odometer for a car TeslaMate doesn't track.
- **A photo works as an invoice on the Add and Edit pages.** Choose or drop a JPEG, PNG, WebP or HEIC (an iPhone's
  photo) where a PDF goes: it is turned upright as the camera says, made into a one-page PDF at upload, and read
  and stored like any other PDF. A photo over 20 MB, or one that isn't what its bytes say, is refused with a message.
  A sideways photo or scan now reads too: when the first reading finds no usable text, tesseract's orientation
  detection runs once and the page is read again turned upright (the image adds `tesseract-ocr-osd` where the
  detection needs it). Receipts from a car wash, parking, a tyre or parts shop, or a card terminal are read as fuel
  receipts were: the sale's own date (`2 Dec 2026`, `02-Dec-2026`, `2026-12-02 08:17`, `Tue 02/12/2026 8:17am`, never
  an expiry or next-service date), and the amount from `Total`, `Amount`, `Amount paid` or `Card`, never a subtotal,
  GST, cash or change figure. Importing from a storage folder or Outlook stays PDF-only. To upgrade, pull the new
  image: it adds the Pillow, pillow-heif and img2pdf libraries.
- **Scanned receipts are read in seconds, and more of them is read.** A scan was rendered as a compressed image
  three times over, which took about a minute for a phone's long receipt scan; it now takes a few seconds. Fuel
  receipts that print the price before `$/L` (`40.00L @ 2.000 $/L`), the total as `SALE TOTAL` or only on the card
  slip (`EFTPOS`, `SALE AUD`), and dates with a two-digit year or as `Date: 05/12/26 Time: 5:45 PM` or
  `DEC 05,26 17:45` now fill in the amount, date, time, litres and price per litre. While a PDF is read on the
  Add page, a box says so with the seconds so far, and **Save** waits for it.
- **Tesla charging: GST, the full address and the right times.** A charge's amount is Tesla's `totalDue`, which
  includes the GST and equals the invoice's *Total Amount* (the app read `netDue`, which is before GST), and its Location is the full address the invoice prints, both in the Tesla sync
  and when importing a charging invoice. Charges synced before are **not** changed by the sync: the Tesla page offers
  one **Check them against their invoices** press, which corrects each (the expense, its note, and TeslaMate's cost
  where it is still what the sync set) and keeps what it was corrected from. Every Tesla expense now shows the invoice's
  figure beside TeslaMate's cost (*Invoice $24.50 · TeslaMate $24.50 ✓*, or flagged when they differ). The **Charge**
  link now spans the charge's own start and end in TeslaMate. The litres, $/L and tank fields on the Add and edit pages
  showed under every category; they now show only for a category that records litres. **Restricted database role:**
  re-run `scripts/provision-db.sh` so the role may also read `charging_processes.end_date`; without it the link
  falls back to a window from the start.
- **Tesla: see what was brought in.** The Tesla page links to the expenses the sync created (the All page with
  `?source=tesla`), and a charging expense that is matched to a TeslaMate charge has a **Charge** link to that charge
  in TeslaMate's *Charge Details* Grafana dashboard, on the same Grafana as your saved dashboard link (Settings), and
  on its edit page; it opens on the charge itself (TeslaMate's dashboard takes `charging_process_id`, the car and a
  time range). A new charging expense's vendor is **Tesla** and its Location is the site; expenses brought in before
  are put right the next time the sync runs, unless you changed them.
- **Every expense can have a Location.** Type a place or address (*Exampleton, QLD*) and it is found on OpenStreetMap
  when you save, so it can be mapped. It replaces the Fuel-only *latitude, longitude* box and **Use my location**
  (pasted coordinates still work). Only the text of the place is sent; `ADDRESS_LOOKUP=0` switches it off. Importing
  charging invoices offers the place in the file name (`240110 Charging - Exampleton, QLD.pdf`) as the Location, and a
  new background job, **places**, finds its map point a few at a time. Upgrade: pull the new image; the schema gains
  `expense.place`.

- **Claims: the provider's sign-in code can be read from your mailbox.** On the Sign in card choose
  **Email** and optionally a word to look for in the sender or subject (default smartsalary). The choice goes to the connector with the sign-in
  request and, with the mailbox connected, GarageBooks finds the code email in the Inbox and sends it on. Left on
  SMS it works as before (you type the code). Nothing to set in `.env`. See [Claims
  connector](docs/claims-connector.md#signing-in).
- **Tesla: charging invoices no longer wait on Tesla's vehicle list.** Tesla can answer *412* to that request for an
  app that isn't registered while the charging history still works. The sync now matches cars by the VINs TeslaMate has
  when the list is refused, and says so beside the result. Upgrade: pull the new image.

- **Tesla: a 412 now names the endpoint that returned it, and `LOG_LEVEL=debug` logs every Tesla call** (method, path,
  status, size and Tesla's short reason; never tokens, queries or bodies). A failure matching vehicles by VIN no longer
  stops charging or service history from syncing: it is reported beside the result. Upgrade: pull the new image.

- **Security:** every page now sends a `Permissions-Policy` header that switches off the camera, microphone, location, payment and USB features the app never uses. Nothing for installers to do.
- **Development:** quality gates and browser tests. Ruff now also enforces complexity and simplification rules, and
  `vulture` finds dead code (seven functions only the tests called were removed). Coverage counts branches and the
  suite runs in parallel. About 30 redundant tests were merged into parametrised cases and weak ones now assert
  their effect. A new in-process Playwright suite (`tests/e2e/`) opens every main page and fails on
  any console error, page exception or HTTP 5xx. CI gains an `e2e` job, an OWASP ZAP baseline scan, and a *Docs
  screenshots* workflow that retakes the app's own screenshots from fixed demo data on `main`. Nothing for installers to do.
- **Development:** `create_app` no longer holds every route. The pages are in `garagebooks/routes/` (one module per
  area, each with `register(app, ctx)`), the start-up wiring is in `garagebooks/wiring.py` and `garagebooks/schedule.py`,
  and the long import, categories and lease-form functions are split into small ones. Endpoint names, URLs and
  behaviour are unchanged. Nothing for installers to do.
- **The Tesla settings page is now called "Tesla invoices and service history"** in the Settings menu and on the page,
  so the name says what it is for. The address (`/tesla`) and the redirect URI registered with Tesla are unchanged. A
  new **Register the app** step fixes Tesla's *HTTP 412* ("Unregistered account"): each Tesla app has to be registered
  once per region, with a public key served at `/.well-known/appspecific/` on your domain (see [Registering the
  app](docs/tesla.md#registering-the-app)). Errors now include Tesla's own reason, and the page is laid out more
  compactly. Upgrade: pull the new image; the schema gains `domain` and `registered_at` on `tesla_account`.

- **Tesla: cars are matched by VIN automatically.** Each sync asks Tesla which vehicles are on the account and gives
  each the car TeslaMate has that VIN for, filling the VIN on the Cars page where it was blank, so nothing needs
  typing. A car whose stored VIN disagrees with TeslaMate's is skipped, and a vehicle with no matching car is reported.
  Nothing to do on upgrade.

- **Tesla charging invoices and service history.** Connect your Tesla account (**Settings → Tesla invoices and service history**) and GarageBooks
  downloads each charging invoice, keeps the PDF in the car's invoice folder, adds a charging expense for it, and sets the
  cost of the matching TeslaMate charge to the invoiced amount; that expense is then held at 0.00 and linked to the
  charge, so nothing counts twice. Finished service visits come in as Service expenses with the work done. Needs
  `GARAGEBOOKS_ENCRYPTION_KEY`, a Tesla developer app and each car's VIN: see [Tesla invoices and service
  history](docs/tesla.md). Thanks to deece's [tesla_invoice_downloader](https://github.com/deece/tesla_invoice_downloader)
  for showing the way (no code is shared). Upgrade: pull the new image; the schema gains `tesla_*` tables and
  `expense.teslamate_charge_id`. On the restricted database role, re-run `scripts/provision-db.sh` first: it now also grants
  `UPDATE (cost)` on `charging_processes`, the only write to TeslaMate, used only while **Set the cost in TeslaMate** is on.

- **Development:** `scripts/dev.sh down` and the test runs now delete the anonymous Docker volumes their
  containers made, keeping the dev stack's test database. The test databases are on disk again, not in RAM.
- **Development:** a `Makefile` is now the one way in to the developer tooling: `make help` lists every target
  (`make up`, `make test-browser FAILED=1`, `make demo-screenshots`, `make prune DRY_RUN=1`, and so on), and also
  runs pytest, CodeQL and the docs preview. Every `scripts/dev.sh` command has a target, options are variables
  (`make up IMAGE=<ref>`), and the documentation uses `make` throughout. `scripts/dev.sh` stays as the engine behind
  the stack targets. Nothing for installers to do.
- **Development:** `scripts/sweep.sh` reports, and with `--apply` removes, the worktrees, branches, dangling
  anonymous Docker volumes and exited one-off containers of the dev stacks that merged work and finished runs leave
  behind. It is a dry run unless `--apply` is given. Nothing for installers to do.

- **aCar fill-ups import their litres and price per litre.** Each fill-up's litres, **$/L**, partial fill and missed
  fuel-up come across, so the list and the **Fuel** dashboard show L/100 km for your history. The preview shows them
  to check. US and UK gallons are converted to litres. Merging into a fuel expense you already have fills in the litres
  and price where blank. Where amounts repeat (two $50 fill-ups), the litres and odometer tell them apart, and two
  rows can't merge into one expense. Nothing to do on upgrade.
- **The import previews fit a phone.** On a phone both import pages are always cards, even if you chose **Rows**
  for the expense list, with each field labelled above and as wide as the card. In rows, a service's item ticks now
  wrap instead of stretching the table far past the screen. Nothing changes for installers.
- **Which wheels.** A tyre expense, and a per-wheel service item such as brakes, can record front left, front right,
  rear left and rear right. The ticks appear only where they apply, the expense list shows them, and **Per wheel** on
  the Categories page sets which items ask. Upgrade: pull the new image (the schema gains `wheels` and `per_wheel`
  columns; on the restricted database role re-run `scripts/provision-db.sh` first).
- **Importing an invoice attaches it to an expense you already have.** When an invoice in the import preview matches an
  expense with no invoice yet (same car and amount within 14 days, typically one made from an aCar import), the row now
  offers **Attach this invoice to** it, selected by default, rather than creating a second expense. The invoice goes on
  that expense, a blank odometer and vendor are filled, and nothing else on it changes. A match that already has an
  invoice is flagged and left unticked, as before.
- **aCar import: every cost gets a category, and services get their items.** Costs that match no category go to your
  catch-all (*Expenses*, *Other* and the like; **Expenses** is made if you have none). Services tick a service item for
  each thing done, making missing ones and naming them afterwards. Both import pages can add a category from a row,
  pick up ones made in another tab, and list errors at the top with a link to each row. Every file box takes a dropped
  file, the lease documents included.
- **Import from aCar.** **Cars → Import costs from aCar** reads the CSV that the aCar app exports (its Records file):
  services, expenses, purchases and, if you like, fill-ups, into a car you have or into a new one made from the
  vehicle's details in the file (name, type, make, model, year, body type and VIN, all editable first). A preview lists every cost to check, categorise and untick,
  flags likely duplicates, and saves nothing until you confirm. Notes and records with no cost come across at $0.00 and
  the sale is recorded on the car; only trips are left out. A cost that matches an existing expense (an invoice you imported
  from a PDF, say) can be merged into it: its odometer reading is added and nothing else on it changes. Nothing for
  installers to do: pull the new image.
- **A fuel receipt's address fills in the location.** The station's street and suburb are read off the receipt and
  looked up on OpenStreetMap, for the fuel heat map; **Use my location** is the fallback. Only that address is sent,
  only for fuel receipts. Set `ADDRESS_LOOKUP=0` to switch it off.

- **A fuel receipt fills in the expense.** Choosing a scan or PDF of a service station receipt on the Add page
  fills in the date, time, fuel category, brand, amount, litres and price per litre (a scan's litres and price
  only when they multiply out). Litres now come before the odometer, with an optional **$/L** that can
  also work the litres out. A fill-up can record **where** it was bought (**Use my location**, or pasted
  coordinates), and the Fuel dashboard has a heat map of those places. Nothing to do on upgrade.
- **Fuel records litres, shows the distance since the last fuel-up, and has a dashboard of its own.** A category that
  **Records litres** (Fuel to begin with, a tick on the Categories page) asks for the litres on the expense form, with
  **Partial fill** and **I missed recording a fuel-up** ticks. The form shows the distance since the last fuel-up as
  soon as the odometer is in, whether that was a partial fill or one was missed, then L/100 km of the tank once the
  litres are in; the expense list shows the same. The new **Fuel** Grafana dashboard (stats, L/100 km and price per
  litre over time, per-period cost and litres, and a table of fill-ups) is written once a car runs on fuel or has a
  fill-up. On the Cost of Ownership dashboard, the energy tile is named for what the car uses, and the **Category**
  box lists only the car's own categories, so a petrol car no longer offers Charging. Upgrade: pull the new image;
  fuel entered before keeps counting, and its litres can be added by editing it (installers on the restricted
  database role re-run `scripts/provision-db.sh`).

- **Browsing OneDrive no longer waits for Microsoft.** The app keeps a listing of your drive's folders and PDFs in
  its database, made in the background with one `delta` query, so the folder chooser and the file picker open
  folders from it, and changes are fetched afterwards (also hourly, by the new `onedrive_folders` scheduled job).
  Until the first listing is complete, each folder is fetched as you open it. The listing holds the names of all
  your folders and PDFs, so database backups do too; **Disconnect** deletes it. Upgrade: pull the new image. On the
  restricted database role, re-run `scripts/provision-db.sh` first.
- **The folder chooser stays on the page.** Opening a folder or going up replaces the list instead of loading a new
  page; Back still works.
- **A silent Microsoft address no longer stalls a request for a minute.** The app now gives up connecting to an
  address after 5 seconds and tries the next.
- **Development: the browser tests can't reach a real claims connector.** `scripts/dev.sh onedrive-link` could
  restart a stack started with `STAND_IN=1` on the connector `dev.env` names, and `test-browser`, which submits
  claims, only checked its own settings. It now refuses unless the running app is on the stand-in, and
  `onedrive-link` keeps a stack on it. Nothing changes for installers.
- **Ask the provider to pay a registration.** Claiming a Registration expense now offers a **registration renewal
  request** as well as a claim for one already paid, with the notice's payment references filled in and the
  provider's declaration to accept. The lease's **The provider renews it** tick picks which the page starts on. It
  needs a claims connector with the new renewal calls (docs: claims connector). Nothing changes for other installers.
- **Payment references are for registrations only.** Other categories no longer show the section or keep
  references.
- **No period fields on categories without one.** An import row showed **Period from** and **to** whenever the PDF
  named a period or expiry date, whatever the category. The fields now follow the category's **Has a period** tick,
  and a period in another category isn't saved. Reading an invoice on the Add form no longer fills one in either.
  An expense already saved with a period keeps it. Nothing changes for installers.
- **Claiming an insurance or registration expense fills in its period.** The Claim page starts with the period
  stored on the expense, so the provider no longer asks for dates you already entered. Reading a registration
  notice also finds the period when the words "expiry date" or "Amount due" appear earlier without a figure, and
  no longer drops the 12-month column of a widely spaced notice. Nothing changes for installers.
- **Browser tests rerun only what failed.** `scripts/dev.sh test-browser --failed` reruns just the steps the last
  run failed, and `--only TEXT` the steps whose name contains TEXT: seconds instead of the whole suite. The
  contributing rules now leave the full pytest run to CI. Nothing changes for installers.
- **The header stays on one line, on a phone too.** A phone shows the title, All, Reminders, + Add and a menu
  button, which opens the other links. On a wide screen **Settings** is a dropdown holding **Invoice storage**,
  which no longer has its own link. Without JavaScript the links wrap as before and the dropdown opens on
  hover or focus. Nothing changes for installers.
- **Fill from TeslaMate only where it can work.** The Add form's button for the odometer shows only for a car
  TeslaMate tracks, while TeslaMate is connected and usable; a car added by hand, or an install without TeslaMate,
  doesn't get it. Nothing changes for installers.
- **The import recognises lease forms and agreements.** A PDF that is an associate lease form or a lease agreement
  is offered to keep with the matching lease (or to add a lease from it) instead of as an expense, and is never
  renamed or moved. A kept file isn't offered for import again. Nothing changes for installers.
- **Fuel is only for cars with an engine, and Charging only for cars that plug in.** Each category and service item
  on the Categories page has a **For** choice: all cars, cars that plug in (battery electric and plug-in hybrid) or
  cars with an engine (petrol or diesel, plug-in hybrid and hybrid). Fuel, and the service items oil filter, fuel
  filter, engine oil, timing belt and air filter, start as engine only; Charging as plug-in only (your own choice is
  kept on upgrade). The expense form and the import page offer only what suits the car, and the server refuses the
  rest. Expenses already saved that break the rule stay and show as before. Upgrade: pull the new image (the schema
  gains `category.applies_to` and `service_item.applies_to`; on the restricted database role re-run
  `scripts/provision-db.sh` first).
- **Tests never read the ATO's pages.** The weekly `ato_rates` job reached the real ATO site in every test that
  started the app, which made the suite slow and a scheduler test fail at random in CI. Tests now get a stand-in
  that refuses at once. Nothing changes for installers.
- **The Categories page saves everything at once, and GST can be "only partly applies".** Every category and service
  item is edited in one form with one **Save** button at the bottom: each changed row is saved in one go, a wrong row
  is flagged beside it and nothing is saved until it is fixed. A service item is deleted with a small **×** on its row
  (it asks first, and never wraps onto a second line, on a phone as well). The category option **GST-free** is now
  **GST only partly applies** (registration: only its CTP part has GST): the GST isn't taken to be 1/11, it is the
  amount read from the invoice or entered on the expense, and with none no GST is counted; the expense form and list
  say when to enter it. The sums are unchanged, and the database column keeps its name (`category.gst_free`).
  Nothing for installers to do.
- **An after-tax cost of ownership on the dashboard.** A new row of panels puts a car's after-tax cost together
  by income year: the running costs after tax plus what its lease costs the household after tax (for an
  associate lease, the associate's extra tax less the tax you save, as the payments stay in the household), a
  total, and a per-year lease table; plus **After tax by category and FBT year**. The FBT year report's per-line
  after-tax table moved there: the report keeps the year's totals, the home charging reimbursement and the
  associate lease figures. Upgrade: pull the new image (the schema gains `after_tax_by_income_year()`; on the
  restricted database role re-run `scripts/provision-db.sh` first).
- **An associate lease's after-tax saving is the household's.** For an associate lease GarageBooks now works out,
  for each income year, the associate's side: the lease payments they receive as business income, less
  depreciation (diminishing value, 25% a year on the car's value up to the ATO's car limit), the extra tax and
  Medicare levy on it, and the small business income tax offset. The household figure is that less the tax you
  save on the pre-tax payments. Settings asks for the associate's tax bracket and Medicare status by income year
  (once a car has an associate lease), the lease form for the car's value for depreciation (blank uses its cost),
  and the FBT year report shows the figures briefly. Upgrade: pull the new image (the schema gains
  `lease.depreciation_value`, `car_limit` and `lease_income_year()`; on the restricted database role re-run
  `scripts/provision-db.sh` first).
- **The tax rate is chosen per income year.** Settings has a compact table, one row per income year (1 July to
  30 June): the tax bracket your taxable income falls in, from that year's ATO brackets, and your Medicare levy
  status (not exempt, half exempt, exempt). An expense's after-tax cost uses its own year's rate (bracket plus
  levy); a year left blank uses the latest earlier year's choice, and the table says so. Only the bracket is kept,
  never a salary. The ATO's brackets from 2020–21 and the home charging rate are kept as data and read again from
  the ATO each week by the new `ato_rates` scheduled job, which keeps the last good set if a page can't be read;
  the home charging rates are now a read-only table with their source and when they were last checked.
  Upgrade: pull the new image. A marginal rate you had entered becomes, for every income year up to now, the
  bracket whose rate plus 2% is nearest it (32 gives 30%, so nothing changes; 34 gives 32.5% before 2024–25 and
  30% after): check the table in Settings. On the restricted database role, re-run `scripts/provision-db.sh` first.

- **Faster OneDrive folder scans.** Listing the PDFs in a car's OneDrive folder and its subfolders now asks
  Microsoft Graph for the whole tree with one `delta` query (a few pages) instead of a call for every folder, so
  an import page with many subfolders opens sooner. If Graph won't answer a delta query for a folder, the folders
  are listed one by one as before. Mailbox scans are unchanged (a delta query can't include attachments, so it
  would be slower). Nothing to do on upgrade.
- **Claims send an invoice kept in OneDrive.** Claiming an expense whose invoice is in OneDrive used to stop with
  "only a link: attach the invoice file first", which can't be done when OneDrive is the car's folder. The claim
  now downloads the file from OneDrive (up to 10 MB) and sends it, and says so plainly when the OneDrive sign-in
  has lapsed or the file has been moved or deleted. Nothing to do on upgrade.
- **The kilometre pace counts the whole FBT year when it holds two leases.** When a lease ended and the next one started
  during an FBT year, the lease page and the dashboard's **Kilometre pace** panel were labelled with the FBT year but
  counted only the current lease's part of it. The distance driven under the earlier lease was left out, so a car on
  pace looked thousands of km behind. Both now add up every lease held in the year, each with its own days and
  estimate. The FBT year report keeps each lease's section and adds the year in total below them. Nothing to do: pull
  the new image.
- **A lease followed by the next one no longer says it is overdue.** When the next lease of the same car is already
  entered, **Lease ends** is for your information only ("Next lease loaded", with the next lease's start date): never
  due soon or overdue, never sent as a notification and not counted in the header, on the dashboard too. The lease
  reminders also follow the app's own day (`APP_TZ`), not the database server's: on the server's UTC day a lease that
  ended last night stayed current, and overdue, until mid-morning. The app saves `APP_TZ` in its settings on every
  start for this. Nothing to do: pull the new image.
- **`scripts/dev.sh setup` remakes a venv from another path.** A venv made before its checkout was moved or renamed
  has a `pip` that can't start; `setup` now makes it again. Nothing changes for installers.
- **Dev stack: a real claims connector's key works, and the Dashboards link comes back.** The dev app joins the key
  file's group, so a key readable through a group you are in (`0640`) is readable in the container too, and `up`
  fills in the app and Grafana addresses on the Settings page where they are empty (a saved one stays). Nothing
  changes for installers.
- **`scripts/dev.sh setup` keeps the venv current.** It installs the requirements again when `requirements.txt` or
  `requirements-dev.txt` has changed since the last install, so a worktree that has merged main doesn't fail with
  `ModuleNotFoundError`. Nothing changes for installers.

- **Several PDFs in one expense.** On the import page every row has an **Attach to** choice: pick another row and
  its PDF is merged into that row's expense instead of becoming one of its own (an invoice plus its service
  report, say). The main row's PDF stays the expense's invoice; the others are kept as **Attached documents**,
  listed with links on the expense's Edit page (each can be removed there, which only forgets it). Merged files
  count as known, so they are never offered for import again. Works for OneDrive and the folder on the server.
  Upgrade: pull the new image (the schema gains `expense_document`; installers on the restricted database role
  re-run `scripts/provision-db.sh`).
- **The car's details from its purchase invoice, and a folder for a car that isn't in the list yet.** A car now has
  an optional VIN, year built, model year and body type (on the Cars page). Importing the initial purchase
  invoice offers to fill them in, with a tick on the row showing what it read: only where they are blank, and
  never the name, make or model a TeslaMate car comes with. On the **Invoice storage** page, **Folder for a new
  car** browses for a folder and opens its import, which builds the car from the purchase invoice you tick (its
  make, model and details; a car with neither is named after its folder). With no purchase invoice ticked, a
  dialog asks for the car's name, type and details before the import saves. Nothing needs TeslaMate. Upgrade:
  pull the new image (the schema gains four optional columns on `car`; installers on the restricted database
  role need no new grant).
- **A registration's GST is read from the notice.** The GST on a registration is only on its CTP insurance part, not
  a tenth of the total, so the import reads the GST figure printed on the notice and stores it on the expense (a
  new optional **GST in the amount** field on the Add and Edit form and on the import row). A stored GST replaces
  the category's GST rule when the cost after tax is worked out (the amount less that GST, instead of all of it for
  a GST-free category or ten elevenths for the rest). Registration is still ticked GST-free on the Categories page,
  now only as the fallback for an expense with no figure. The claim page offers the stored figure in the connector
  protocol's existing `gst` field. The GST is read from the CTP breakdown on the notice's last page (`incl GST of`), not the CTP premium beside it. The card payment reference and BPAY biller code and reference on the notice are
  kept too, in a closed **Payment references** section of the Edit form: never in the list, the tiles, the
  dashboard or the change history's displayed values. Upgrade: pull the new image (the schema gains columns on
  `expense` and the after-tax function is replaced on start; installers on the restricted database role re-run
  `scripts/provision-db.sh`).
- **The service-type categories are now service items, and reminders can be for an item.** The categories Cabin air
  filter, Air filter, Wheel alignment and Tyre rotation are gone: on the first start of this release each one
  that exists is moved into Service. Its expenses move to Service with that item ticked (Wheel alignment is added
  to the item list), its reminders move to Service and to that item, what the importer learned about vendors is
  merged, Service takes its invoice subfolder if it has none, and the category is deleted once nothing refers to it.
  Tyres stays a category (tyres are bought, not serviced). Nothing is lost, and it happens once: a category of that
  name you add afterwards is yours. Expenses that were in Wheel alignment or Tyre rotation (the tyres budget pool)
  are now in Service (maintenance pool), so a lease's budget report moves them between pools. A **reminder can be for
  a service item**: an expense with the item ticked is offered it, already ticked, when saved, and a repeating one
  keeps its item. The dashboard's category colours use one for Service. Back up the database before upgrading as
  usual; installers on the restricted database role re-run `scripts/provision-db.sh` (the schema adds a reminder
  column and replaces a view).
- **Service items.** A new **Service** category, and a list of what a service covered (fuel filter, oil filter,
  engine oil, tyre rotation, windscreen washer fluid, windscreen wipers, brakes, brake fluid, timing belt, air
  filter, coolant, cabin air filter). Choose the items on each Service expense (the Add and Edit form, and each
  import row, where the items named in the PDF are ticked for you), and add, rename or remove them under **Service
  items** on the Categories page. An item can also be added from the import page in a dialog, without losing
  anything typed there. The items show under the vendor in the expense list, and the new `garagebooks.expense_service`
  view has one row per expense and item for Grafana. Upgrade: pull the new image (the schema gains
  `service_item`, `expense_service_item` and the view; installers on the restricted database role re-run
  `scripts/provision-db.sh`).
- **Import rows read more.** On the import page (every source), a file with no amount and nothing that reads
  as an invoice (no invoice, receipt, total, premium, renewal, policy or notice wording) starts with **Skip**
  ticked, so a brochure stops being offered. Each row has a **Notes** field, filled in where it can be read
  easily (an insurance endorsement such as a change of address or additional premium, a refund, "12 months
  registration"), and saved to the expense. Insurance and registration expenses now have a **period** (start
  and end dates) read from the document ("Period of insurance", "Registration period", the expiry date, the
  policy start and end), shown on the import row, the Add and Edit form and the list. A new **Has a period**
  setting on the Categories page chooses which categories have one (Insurance and Registration by default).
  On a phone the notes and period sit on their own full-width lines. A registration notice's vendor is now the issuing authority, not the CTP insurer it names, and a dealer's
  invoice for the car itself is read by its "Drive away price", "Total payable" or "Balance payable" lines.
  Upgrade: pull the new image (the schema gains `expense.period_start`, `period_end` and `category.has_period`
  on start; installers on the restricted database role re-run `scripts/provision-db.sh`).
- **Faster tests.** The suite runs in parallel (`pytest -n auto`, one throwaway Postgres per worker), about three times
  faster on four cores, and the route property tests use 15 examples locally (40 in CI, as before). The `admin`
  fixture makes one round trip instead of a dozen. CI and the TeslaMate compatibility check use `-n auto`, and the check
  runs the suite once rather than twice (`--record` keeps exit status 2). Nothing changes for installers.
- The Claims page shows a sync's "Syncing the provider's history" notice once, not three times, and any other
  message on it once, not twice.
**Invoices by email.** Each car can have an Outlook.com mailbox folder, and its emails are offered on the same
import page as a folder of PDFs: each attached PDF is a row, and an email with no PDF (a refund notice) is read
from its text, with a refund as a negative amount. An imported PDF is saved in the car's invoice storage. The
mailbox uses the OneDrive app registration and redirect URI, with its own read-only sign-in (`Mail.Read`); a new
`mail` job counts what is waiting every 30 minutes, and a notice says when new emails arrive. See
[Invoices by email](docs/mailbox.md).

**The app registration is now the Microsoft account.** It has a card of its own on the Invoice storage page, shared by
OneDrive and the mailbox, and a registration saved from now on signs in at `…/microsoft/callback`. Nothing to do on
upgrade: a registration saved before keeps `…/onedrive/callback`, and the card shows how to move (see
[Microsoft account](docs/microsoft-account.md#an-older-registration)). The client secret notices now say
"Microsoft client secret".

**To upgrade:** pull the new image; the app adds its new tables itself. Installers on the restricted database role
(`SKIP_MIGRATE=1`) re-run `scripts/provision-db.sh` first.

## 0.5.0-rc1 - 2026-11-19

**Claiming expenses from your salary packaging provider.** GarageBooks can now send an expense to a separate
claims connector service, which claims it from the provider, and track it through to payment on a new Claims page:
what was claimed, what the provider approved and paid, and what is still to claim. The feature is off until you
set `CLAIMS_CONNECTOR_URL`, and requests to the connector are signed with a short-lived token from a key only
GarageBooks holds. It also brings everything in 0.4.0-rc3.

**To upgrade:** pull the new image; the app adds its new tables itself. Installers on the restricted database role
(`SKIP_MIGRATE=1`) re-run `scripts/provision-db.sh` first. The web server timeout moves from 120 s to 180 s.

**Signed requests to the claims connector.** Set `CLAIMS_CONNECTOR_KEY_FILE` to an Ed25519 private key (PEM) and
every request to the claims connector carries a fresh, short-lived signed token instead of a shared secret, so only
GarageBooks holds a secret and the connector keeps public keys. Nothing to do on upgrade: `CLAIMS_CONNECTOR_TOKEN`
and `CLAIMS_CONNECTOR_TOKEN_FILE` still work while no key file is set, but are deprecated, and the app logs a
warning at start while one is used. To switch, make a key pair, give the connector the public key, set the key file
and remove the token settings. The token format is in [Claims connector](docs/claims-connector.md#authorising-requests)
for anyone writing a connector. In the dev stack, `DEV_CLAIMS_CONNECTOR_KEY_FILE` replaces
`DEV_CLAIMS_CONNECTOR_TOKEN`.

**Claims page as a ledger.** Nothing to do on upgrade. The Claims page now reuses the All page's expense list,
which gains car and date filters, and shows where each expense stands on claiming (or why it can't be claimed),
with whether the provider has reimbursed a claim in full, including part payments. It also shows whether the
provider is signed in (with a Sign in button) and keeps a copy of the provider's claim and transaction history
(**Sync provider history**), tied to the expenses through claims. Needs a connector that answers
`POST /v1/transactions` (protocol v1, [documented](docs/claims-connector.md)). Installers on the restricted
database role re-run `scripts/provision-db.sh` first.

**Claiming expenses from the salary packaging provider.** Nothing to do on upgrade: the app adds the new
table itself, and the feature stays off until you set `CLAIMS_CONNECTOR_URL`. Installers on the
restricted database role re-run `scripts/provision-db.sh` first. The container's web server timeout
moves from 120 s to 180 s, and now comes from `gunicorn.conf.py` rather than the command line.

- **Claims connector.** With `CLAIMS_CONNECTOR_URL` (and `CLAIMS_CONNECTOR_TOKEN` or
  `CLAIMS_CONNECTOR_TOKEN_FILE`) set, an expense in one of the provider's claimable budget pools, on a car
  with a lease covering its date, has a **Claim** link. The page asks a separate connector service what
  would be claimed, shows it with any warnings, asks for what the provider needs (and the provider's
  sign-in code when it has signed out), and submits when you confirm. The claim is kept against the
  expense, shown as a badge with its reference and status, and listed on a new **Claims** page, where
  **Refresh claim statuses** brings the provider's status, approved amount and paid date up to date. A
  claimed expense can't be deleted until its claim record is removed. The protocol is on the new
  [Claims connector](docs/claims-connector.md) page, so anyone can write a connector. This is the
  "claimed" part of roadmap item L3.

## 0.4.0-rc3 - 2026-11-19

**TeslaMate 4.5.0.** Tested with TeslaMate 4.5.0 (it was 4.4.0). Nothing to do on upgrade: pull the new image. A TeslaMate database up to that release no longer has its figures held back.

- **A notice when TeslaMate is newer than tested.** An optional box under Notifications on the Settings page
  (off by default) sends one notice for each new TeslaMate migration the app holds its figures back on. The log
  line for the same event is a `WARNING` (`ERROR` with `ALLOW_UNTESTED_TESLAMATE=1`), so a log alert can use it too.
  The *TeslaMate compatibility* workflow now runs daily (nothing runs unless there is a newer TeslaMate release) and,
  when the tests pass, records the release in `compat.py`, the README and this file in a pull request, runs CI on it,
  merges it and tags the next release candidate, which the Release workflow builds for you to test. It never tags a
  stable release.

## 0.4.0-rc2 - 2026-11-19

This candidate adds notifications, scheduled jobs, cost after tax for a novated lease, kilometre pace, a change
history, and lease form import, and makes TeslaMate optional. It is worth testing if you want a notice sent
when a reminder falls due or the OneDrive sign-in stops working, or to see what a leased car costs after tax.

**To upgrade:** back up TeslaMate's database, as for any release that changes the schema, then pull the new
image. The app adds its new tables, columns and functions itself on start. If you use the restricted database
role (`SKIP_MIGRATE=1`), run `scripts/provision-db.sh` first. Nothing is sent and no tax is calculated until you
set a notification address or a marginal tax rate in Settings.

**Notifications.** The app adds the new table and columns itself. If you use the restricted database role
(`SKIP_MIGRATE=1`), run `scripts/provision-db.sh` again so the role can use the new `notification` table.
Nothing is sent until you set an address, so nothing changes if you don't.

- **Dev stacks.** The development guide says how to keep the dev stacks' Docker networks out of address ranges that VPN clients and home LANs use.
- **Notifications.** A **Notifications** section on the Settings page takes an address (ntfy, an Apprise
  API or a Home Assistant webhook) and sends a notice, once each, when a reminder comes due soon and when
  it is overdue, 30 and 7 days before the OneDrive client secret expires and when it has, and when the
  OneDrive sign-in stops working. A **Send a test notice** button checks the address. The address is a
  secret: it is never shown back, logged or put in an error. A new scheduled job, `notifications`, runs
  every 15 minutes. New invoices waiting for review and a lease budget heading for a shortfall come with
  the features they report on. See [Notifications](docs/notifications.md).

**Scheduled jobs.** Nothing to do on upgrade: the app adds the new table itself and runs the jobs in the background.
With the restricted role from `scripts/provision-db.sh` and `SKIP_MIGRATE=1`, run the script again so the role can
write the new `garagebooks.job` table.

- **Scheduled jobs.** A small scheduler runs periodic work: it looks at TeslaMate again every hour and rewrites the
  Grafana dashboard every six hours. The **Settings** page has a **Scheduled jobs** section with each job's
  last run, how it went and when it is next due. `SCHEDULER` says where they run: `app` (the default), `worker`
  or `off`. For `worker`, start the optional second container with `docker compose --profile worker up -d`
  (it is the same image, started with `python3 -m garagebooks worker`). See the Scheduled jobs page of the docs.

**Cost after tax (L5).** Nothing to do on upgrade: the app adds the new columns, the rates table and the
`garagebooks.expense_after_tax(tz)` function itself. If you use the restricted database role (`SKIP_MIGRATE=1`),
run `scripts/provision-db.sh` again first. Nothing changes until you enter a marginal tax rate in Settings.

- **Cost after tax.** With your **marginal tax rate** entered in Settings (a percentage, Medicare levy included;
  never a salary), an expense paid from a lease package shows what it costs after tax beside its invoice amount:
  the GST is claimed back and the rest comes from pre-tax salary. An expense on the **Add expense** form has a
  **Paid from** choice (automatic, the package or personally), shown for a car with a lease; automatic means a
  lease covers its date, its category has a budget pool, and it isn't a purchase, so existing expenses need no
  changes. The Categories page has a **GST-free** tick (Registration starts ticked). The expense list, the FBT
  year report (a new **After tax** part) and the dashboard (**Running costs after tax** and **After tax by FBT
  year**, written only while a rate is entered and a car has a lease) show it. The formulas and their
  simplifications are on the Novated lease calculations page. Not tax advice.
- **Home charging reimbursement.** A battery electric car's lease has a tick for home charging reimbursed at the
  ATO's cents-per-km rate. The FBT year report then shows the km driven, the rate used, the reimbursement and the
  tax saved on it. The ATO's rates by FBT year are in Settings (4.20 cents per km to FBT 2025–26, 5.47 from
  1 April 2026), and can be changed or added to. With no odometer reading the report says *not known*.

**Lease and car page changes.** Nothing to do on upgrade: the app adds the new columns itself.

- **Dev stacks.** `scripts/dev.sh prune` destroys the dev stacks of merged branches and of removed worktrees, and `scripts/dev.sh auto-prune on` runs it hourly from cron.
- **Kilometre pace (roadmap L4).** For a lease with an estimated km per year: the FBT year report has a **Kilometre pace**
  section (the km expected by the end of the year, pro rata for the days held, the odometer at the start and needed at the
  end, the km per day needed, and what a statement can't show: km driven so far, km per day driven, how far ahead of or behind
  the pace the car is, and the km per day needed from today), and the lease page has a short version. The dashboard has a
  **Kilometre pace** table (panel 21), left out until a lease has an estimate. The odometer is TeslaMate's, or your latest
  reading, and says *not known* rather than 0 when there is none. New in the database: the functions
  `garagebooks.odometer_at()` and `garagebooks.build_odometer_at()`, which the app creates itself. With
  `scripts/provision-db.sh` (`SKIP_MIGRATE=1`), run it again so the app's role can switch the function.
- **Roadmap.** Updated for what has shipped: the Now items are in place, cost after tax (L5) is next, and lease budgets (L3) move to Later.
- **Lease form import.** The Add a lease page starts with a **Documents** card. Choose the provider's lease
  form or package confirmation (from the computer, by dropping it, or from the car's OneDrive or invoice
  folder) and the boxes are filled in from it: provider, start, end, term, pay frequency, the pre-tax
  payment per pay, FBT base value, electric car exemption, estimated km per year and, with budgets on, the
  yearly budgets. Only the lease's own figures are read, never names, employer, payroll, bank or
  registration details. Check the boxes before saving.
- **Lease documents.** A **Lease agreement PDF** can be kept for reference (nothing is read from it). Chosen
  PDFs are saved in a **Lease** subfolder of the car's folder and linked from the lease page. With no
  folder chosen for the car, the lease still saves and says the PDF wasn't kept.
- **Lease periods.** A car's lease page has **Add a lease period** at the top, and the periods other than
  the current one are folded to a line each. Every period keeps its own lease form and lease agreement.
- **Associate leases.** A new **Associate lease** tick box, for a car owned outright and leased to the
  employer by an associate. No financier is needed, and the residual boxes and the minimum-residual check
  go away.
- **Salary packaging provider.** *Package or provider name* is now **Salary packaging provider**, and
  packaging is recorded per car.
- **Lease end** is filled in from the start date and the term in months. Leave the term empty and it is
  worked out from the two dates.
- **Lease budgets are optional and off by default.** Turn on **Track lease budgets** in Settings to see
  them on the lease pages, the Categories page and the FBT year report. While off, the FBT year report
  lists running costs by category. Budgets already entered are kept.
- **Cars page.** The name is optional (a car with none is called by its make and model). Purchase price,
  date bought and odometer are edited on the Cars page. The **Odometer readings** section is gone: the
  odometer comes from TeslaMate or from the odometer on expenses. Recording a sale asks for the final
  odometer (required for a car TeslaMate doesn't track).
- **Standard reminders.** The Add a reminder form has a **Standard reminder** list (engine oil, tyre
  rotation, registration renewal and others) that fills in the title, how often it repeats and the first
  due date or odometer. Engine items are not offered for a battery electric car.
- **Dashboard.** The **Sold** panel is only on the dashboard once a car has been sold.

**Change history.** A new **History** page lists every add, edit and delete of an expense or category:
when, who, and what changed (old and new values). It is written by triggers in the database, so changes
made by other tools are recorded too, into an append-only `garagebooks.change_log` table. Who made a
change is only known when you set the new optional `AUTH_USER_HEADER` to the header your forward-auth
gate sets with the signed-in user (and the gate removes it from incoming requests); otherwise it shows
*unknown*. Nothing is recorded for changes made before this version. **To upgrade:** pull the new image.
If you use the restricted database role (`SKIP_MIGRATE=1`), re-run `scripts/provision-db.sh` first: it
creates the log and grants the role `SELECT` and `INSERT` on it.
A payment calculator on the Add and Edit form's amount field works out the true cost of a payment made of several
parts, such as a discounted gift card plus cash. Only the amount you choose to use is saved. Nothing to do on upgrade.

The rename to GarageBooks reaches the last places the old name was kept: the database schema, the
dashboard's address and the settings. The app upgrades your database itself on its first start, and
your data, saved links and OneDrive sign-in carry over.

**To upgrade:** back up TeslaMate's database, as for any release that changes the schema, then pull
the new image. On first start the app renames its `expenses` schema to `garagebooks`, renames the
setting for its own address, and moves a saved dashboard link to the new address. If you move to
the `/garagebooks` path in the same upgrade (by setting `BASE_PATH`, or by using the default), the saved
address of the app moves with it, keeping your host: nothing to change on the Settings page. Grafana
drops the old dashboard and its folder by itself. If you use the
restricted database role (`SKIP_MIGRATE=1`), re-run `scripts/provision-db.sh` first: it does the same,
and keeps your existing role when you set `GARAGEBOOKS_DB_USER` (or the old `EXPENSES_DB_USER`) to it.

- **TeslaMate is optional.** GarageBooks now keeps its own list of cars (the new **Cars** page) and
  runs with TeslaMate absent, unreadable or on an untested version. The cars TeslaMate tracks are added
  automatically with the same ids, so no expense moves; any other car is added by hand, with odometer
  readings entered on the Cars page and charging or fuel costs entered as expenses in the new
  **Charging** and **Fuel** categories (counted with TeslaMate's charging costs on the dashboard).
  The app no longer stops on a TeslaMate newer than it was tested with: it holds TeslaMate's figures
  back, shows them as *unavailable* with the reason, and carries on. `ALLOW_UNTESTED_TESLAMATE=1`
  still uses them anyway. The dashboard is written to match, and follows within a minute when
  TeslaMate appears or changes. The app's tables no longer hold a foreign key onto TeslaMate's `cars`,
  so TeslaMate can delete a car. If you use the restricted database role, re-running
  `scripts/provision-db.sh` (already needed for this release) also lets it read
  `charging_processes(car_id, start_date, cost)`. A grant you added yourself on the
  `garagebooks.ownership` view needs granting again: the view is rebuilt once. The dashboard's car
  list is now in id order.
- **Lease details per car.** Each car on the **Cars** page has a **Lease** link: the novated lease
  behind it, entered from the provider's statement (financier, dates, term, payments split pre-tax and
  post-tax, residual, FBT details, the provider's estimated km, registration, and a yearly budget for
  each running cost), with add, edit and delete, and past leases kept. The page shows figures worked
  out from what you entered (total per pay, yearly payments, budgets against payments, the residual
  against the ATO's minimum, days remaining) so a typing mistake stands out. Each category can be
  given the budget pool it is paid from, on the **Categories** page. It records the statement and is
  not tax advice; no personal details are stored. See [Leases](docs/leases.md). The app adds the new
  `garagebooks.lease` and `garagebooks.lease_budget` tables and `category.budget_pool` on start; with
  the restricted database role, re-run `scripts/provision-db.sh` first.
- **Selling a car.** Record a sale date and price on the **Cars** page (**Sold this car?**). A sold car's
  total cost of ownership is net of the sale price, its time owned, per-day and per-month figures stop at
  the sale date, and its distance stops at the last odometer reading on or before it. The dashboard adds
  a **Sold** tile and names the car *(sold)* in the Car box; the Add form lists sold cars last. The
  `garagebooks.car` table gains `sold_at` and `sale_price`, and the `garagebooks.ownership` view gains
  `sale_price`, `sold_at` and `owned_until` (its `tco` and `current_km` change for a sold car). Both apply
  themselves on start; with the restricted database role, nothing more is needed.
- **FBT year and taxable value.** A car's lease page links to a report for each FBT year (1 April to
  31 March), chosen by the dates of its expenses, never by you: days held, the taxable value under the
  statutory formula, the contribution that cancels it against what the post-tax payments make, and running
  costs by budget pool (with TeslaMate's charging, or *unavailable* when it can't be read). The dashboard has a
  new **Running costs per FBT year** panel, and the database a `garagebooks.fbt_year(date)` function. It is not
  tax advice. See [Leases](docs/leases.md). The app adds the function on start; with the restricted database
  role, re-run `scripts/provision-db.sh` first.
- **Reminders.** A new **Reminders** page (and a count in the header when something is overdue or due
  soon) keeps track of what a car needs next: a reminder falls due on a date, an odometer reading
  (TeslaMate's, or your latest reading) or whichever comes first, with a lead time in days and km.
  Repeating ones (a tyre rotation every 10,000 km) make the next when resolved, and are resolved by
  linking the expense that did the job, from the reminder or after saving the expense. Resolved
  reminders are kept, and can be reopened. A lease's registration date and end date appear as reminders
  by themselves. The dashboard has a **Reminders** table for the selected car. Due-ness is worked out
  when a page or the dashboard is viewed; nothing is sent. See [Reminders](docs/reminders.md). The app
  adds the new `garagebooks.reminder` table and `garagebooks.reminder_due` view on start; with the
  restricted database role, re-run `scripts/provision-db.sh` first.
- **Backup and restore:** a new guide ([Backup and restore](https://mattew124.github.io/garagebooks/backup/)) and
  `scripts/backup.sh`, which dumps and restores only the `garagebooks` schema, and checks whether an existing
  TeslaMate backup includes it. It never writes to the database except for `restore`, which refuses to replace a
  schema that has tables unless you add `--replace`. Nothing to do to upgrade.
- **Schema:** `expenses` is now `garagebooks`. Grafana panels or queries of your own that name
  `expenses.` need the new name.
- **Dashboard address:** the uid is now `garagebooks-tco` (was `tm-expenses-tco`), so its address is
  `/d/garagebooks-tco`. The link in the app's header moves by itself; bookmarks to the old address don't.
- **Settings:** `EXPENSES_ENCRYPTION_KEY` is now `GARAGEBOOKS_ENCRYPTION_KEY` (the old name still works),
  `EXPENSES_IMAGE` is `GARAGEBOOKS_IMAGE`, `EXPENSES_UID`/`EXPENSES_GID` are `GARAGEBOOKS_UID`/`GARAGEBOOKS_GID`,
  and `scripts/provision-db.sh` takes `GARAGEBOOKS_DB_USER`/`GARAGEBOOKS_DB_PASS` (old names still work).
  Its default role is now `garagebooks_app`.
- **Fixed:** `docker-compose.invoices.yml` still named the service `expenses` after 0.4.0-rc1 renamed
  it, so the invoice folder override started a second, broken container. It names `garagebooks` again.
- **Fixed:** an amount such as `1e999999999`, or a `NUL` character anywhere in a field or an address, made
  the app answer with a server error. Both are now refused with a message. Found by the new property-based
  tests.
- **Quality gates:** the coverage floor is now 90% (it was 85%), the parsers and every route that takes input
  are tested with generated input ([Hypothesis](https://hypothesis.readthedocs.io)), and each release
  carries a software bill of materials (SPDX JSON, one file per platform) on its GitHub release page. Nothing
  changes in the image.
- **Docs:** a [roadmap](https://mattew124.github.io/garagebooks/roadmap/) of what comes next, in priority
  order, and [novated lease calculations](https://mattew124.github.io/garagebooks/lease-calculations/) with an
  example workbook (invented figures) that reads its tax rates from the ATO's pages. Two development scripts,
  `scripts/ato_rates.py` and `scripts/build_lease_workbook.py`, build it; nothing in the app or image changes.

## 0.4.0-rc1 - 2026-11-15

**The project is now called GarageBooks** (it was teslamate-expenses). TeslaMate's trademark policy reserves
the TeslaMate name for tools that use only its MQTT interface, and this app reads the database, so it takes its
own name and says plainly that it is not affiliated with TeslaMate. Nothing about how it works has changed.

**To upgrade**, if you started from this repository's compose files:

- **Image:** now `ghcr.io/<owner>/garagebooks`. The old `teslamate-expenses` image gets no more releases, so
  change the `image:` line.
- **Address:** the default path is now `/garagebooks` (was `/expenses`). To keep the old address, set
  `BASE_PATH=/expenses` in `.env`. If you move to the new one, update **This app's URL** on the Settings page,
  or the dashboard's link back to the app goes to the old address.
- **Grafana:** the dashboards volume is now `garagebooks-dashboards`, mounted at `/dashboards-garagebooks`, and
  `grafana/provider.yml` puts the dashboard in a **GarageBooks** folder. Change both lines in Grafana's
  `volumes:` as [Setup](https://mattew124.github.io/garagebooks/setup/) shows, or the dashboard stops updating.
  The old, empty **Expenses** folder can be deleted.
- **Compose service:** `expenses` is now `garagebooks` (so `docker compose logs garagebooks`), and the Traefik
  router `tm-expenses` is now `garagebooks`.

Unchanged: the `expenses` schema and your data, the `EXPENSES_*` settings, the dashboard's address
(`/d/tm-expenses-tco`) and invoice folders. A folder marked with `.teslamate-expenses` keeps working.

Also in this release: a new logo and icon (app header, browser tab, home-screen icon, README and documentation
site), and the repository no longer holds a copy of TeslaMate's table definitions (they are AGPL-3.0, this
project MIT): tests and the dev stack get them by running the real TeslaMate image.

## 0.3.0-rc1 - 2026-11-13

Two changes make this release worth having. **Your invoices no longer have to live in OneDrive:** keep them
in a folder on your own server (a NAS share, say) and the app saves them there, opens them from the
expense list behind the same login as every other page, and can import the ones you already have. That
makes the app usable without a Microsoft account, and keeps your records on hardware you control.
**TeslaMate can change its database in any release, and this app reads that database directly,** so it now
knows which TeslaMate it was tested against (4.4.0) and refuses to start on a newer one, instead of quietly
showing wrong totals. Every release is also tested against TeslaMate's own schema, not a copy of it.

**To upgrade:** pull the new image. The app adds two columns to its own tables on start. If you use the
restricted database role (`SKIP_MIGRATE=1`), re-run `scripts/provision-db.sh` first: the app now reads
TeslaMate's `schema_migrations` table to check the version. The server folder is off until you turn it on.

### Added

- **Invoices in a folder on the server**, as an alternative to OneDrive. Each car uses one or the other.
  - Set up on one **Invoice storage** page (it replaces the OneDrive page; old links still arrive), always
    in the header: the folder's path, then the folder each car uses, chosen with the same picker as OneDrive.
  - Uploads go into the category's subfolder; the Add form can pick a PDF already in the folder; **Import
    existing invoices** works there with the same preview and learning (#12).
  - Safe by design: a file is never overwritten, nothing outside the mounted folder is read or written,
    and a folder that has gone missing is an error, never recreated.
  - The Grafana table links to stored invoices through **Settings → This app's URL**.
  - With `docker-compose.invoices.yml` the app doesn't run without the folder (`INVOICES_REQUIRED=1`): an
    unmounted share stops it with the reason in `docker compose logs`, and the container turns unhealthy
    if the folder goes away later. `INVOICES_REQUIRED=0` keeps it running instead.
  - To turn it on, set `INVOICES_HOST_DIR` in `.env` and add `docker-compose.invoices.yml`
    (docs, "Invoice folder on the server").
- **A TeslaMate version check.** The app records the TeslaMate release it was tested with and refuses to
  start if the database is from a newer one, naming both. `ALLOW_UNTESTED_TESLAMATE=1` starts it anyway and
  logs an error.
- `scripts/teslamate-compat.sh` tests this project against any TeslaMate release in a throwaway database,
  and a weekly workflow does so for the latest release.
- Docs and README: screenshots of the expense list, form, settings, Grafana dashboard, the Invoice storage
  page, the invoice folder window and the import preview.

### Changed

- GitHub release notes now open with this changelog's entry and group the merged pull requests (new
  features, fixes, documentation, dependencies, internal), like TeslaMate's own. Nothing to do to upgrade.

## 0.2.0-rc5 - 2026-11-11

The fifth candidate for 0.2.0. Everything under 0.2.0-rc1 to 0.2.0-rc4 below applies to
anyone upgrading to it, including their action-needed items.

### Added

- A PDF can be dropped onto the invoice box of the Add expense form, as well as chosen with the button.
- Column widths in the rows layout can be changed by dragging the edge of a heading (double-click for the
  usual widths); they are remembered in the browser.
- Docs: a worked example of publishing the app through Traefik and a Cloudflare Tunnel, gated by
  Cloudflare Access (Publishing with Traefik and Cloudflare). Nothing to do to upgrade.

### Changed

- A new look for every page: a tinted background with content in cards, a header that marks the page
  you are on, categories as coloured chips, refunds in green, and a dark theme that follows the device.
  The expense list has a heading with the total beside it, and its tiles lead with the vendor and amount.
  The form is grouped into Invoice, Details, and Link and notes. Nothing to do when upgrading.
- The expense list shows the date without the time of day (the time is the cell's tooltip, and still
  on the edit form).
- The header's Dashboards link shows the Grafana logo instead of an arrow. Like the OneDrive logo it is
  fetched once by the server from the pinned selfh.st/icons collection, with a plain drawing as the
  fallback; `PROVIDER_ICONS=0` switches both requests off.

### Fixed

- Going Back then Forward quickly on the expense list could leave the older list showing.
- The Rows and Tiles buttons did nothing in a browser that still held the previous version's cached
  files. Stylesheet and script addresses now carry a version, so an upgrade always loads matching files.

## 0.2.0-rc4 - 2026-11-11

The fourth candidate for 0.2.0. Everything under 0.2.0-rc1 to 0.2.0-rc3 below applies to
anyone upgrading to it, including their action-needed items.

### Added

- Negative amounts, for rebates and refunds (a state EV rebate, an insurance refund when a policy
  ends early). Enter the amount with a minus sign, such as `-3000`; it lowers the totals. The app drops
  the old `amount >= 0` check from `expenses.expense` itself on start; with the least-privilege role,
  re-run `scripts/provision-db.sh` first.
- The amount field works out sums such as `120.50+89.95` or `400/3`, with operator keys under it.
- The expense list sorts by any column, in either direction.
- A rows/tiles toggle on the expense list; the choice is remembered in the browser and applied before the page draws.
- Filtering and sorting the list update it in place, with no page reload; the filter boxes and table columns keep fixed sizes, so nothing shifts.

### Changed

- Editing, saving, cancelling or deleting an expense returns to the category and sort order you came from,
  instead of the unfiltered list.
- Dashboard: the pie and bar charts give Charging and the starter categories fixed, clearly different
  colours, and the bars no longer fade with a gradient.

## 0.2.0-rc3 - 2026-11-10

The third candidate for 0.2.0. Everything under 0.2.0-rc1 and 0.2.0-rc2 below applies to
anyone upgrading to it, including their action-needed items.

### Changed

- Importing from OneDrive reads every waiting PDF in one go, instead of ten at a time.
- Dashboard: thousands separators and decimal marks that follow the browser's language, with fixed
  decimals, and cost and distance per day. A Period box (week, month or year) for the cost charts, a time range that starts at your earliest
  data instead of a fixed five years, a Category filter for the headline figures, and "Months" is now "Time owned", in years and months.
  The timezone box is gone: the timezone comes from `APP_TZ`.

### Added

- A **Skip** tick on each import row, for files that never need importing, and a prompt on Import to
  skip whatever was left unticked. The app creates its new
  `expenses.import_skip` table itself; with the least-privilege role, re-run `scripts/provision-db.sh`.
- Add and Edit expense: **Choose from OneDrive**, a button under the PDF field, opens a window over the form to pick a PDF that is
  already in OneDrive. It starts in the car's folder and can go up, to the top of the drive. The file's
  link becomes the invoice link and the form fills in from it, as for a chosen file. Nothing is
  copied. The button shows OneDrive's logo, fetched once from `cdn.jsdelivr.net` and kept in memory rather
  than shipped with the app (from selfh.st/icons, CC BY 4.0); `PROVIDER_ICONS=0` stops that (a plain cloud is shown). Needs nothing to upgrade.

## 0.2.0-rc2 - 2026-11-10

The second candidate for 0.2.0. Once it has been tested on production, the same commit is
tagged `v0.2.0`, the first stable release. Everything under 0.2.0-rc1 below applies to
anyone upgrading to it, including its action-needed items.

### Added

- A documentation site (built from `docs/`, published to GitHub Pages) covering setup, OneDrive,
  importing, the dashboard and reference. The README is now a short overview that links to it.
- Every page's footer shows the installed version and links to the documentation. A released
  image also asks `api.github.com`, in the background and at most every six hours, whether a
  newer release exists, and links to its release notes. Local builds never ask. Set
  `UPDATE_CHECK=0` to switch the check off.
- The release workflow creates a GitHub Release for each tag, with notes generated from the
  merged pull requests. Candidates are marked pre-releases.

### Changed

- Settings: the invoice date format and file name fields now hold their defaults as real,
  editable text instead of a placeholder that vanishes as you type. Saving the default
  unchanged stores "default", so it keeps following the default.
- The OneDrive page's note about file names now shows the name your current Settings
  produce, and links to Settings. It used to show a fixed example that didn't match.
- OneDrive: the page says that a newly added redirect URI can take a few minutes to work.

### Documentation

- `CONTRIBUTING.md`, plus pull request and issue templates with checklists for contributors.
- README setup follows a real deployment: back up first, set `FQDN_TM` before starting,
  check the app started, and recreate Grafana.
- README: the app creates its own tables when OneDrive is turned on, so there is no
  separate provisioning step.

### Upgrading

No schema change since 0.2.0-rc1. One new optional variable, `UPDATE_CHECK` (default on; `0`
switches off the release check, the only time the app contacts GitHub). Anyone coming from
earlier than rc1 should read its action-needed items below.

## 0.2.0-rc1 - 2026-11-09

### Action needed before upgrading

- **`ONEDRIVE_TOKEN_KEY` is now `EXPENSES_ENCRYPTION_KEY`.** Rename it in your environment.
  The old name still works but logs a warning pointing at the new one. Keep this key out
  of database backups: it is what protects the stored OneDrive sign-in.
- **Restricted database role** (`SKIP_MIGRATE=1`): re-run `scripts/provision-db.sh` first.
  This release adds two tables and a column, which the app won't create itself in that mode.

### Added

- Import existing invoices from OneDrive, reading the PDFs for vendor, date, amount and
  odometer. The import page opens at once and shows progress while it reads.
- The importer learns labels and vendors from your corrections (labels and categories
  only, never amounts or document text).
- Odometer from TeslaMate on import, and an optional rename of the OneDrive file.
- The Add page prefills from the invoice PDF, and the PDF field now comes first.
- Uploads go into per-category subfolders of the car's OneDrive folder, editable on the
  Categories page.
- Settings: an invoice file name template with `%date %category %vendor %car %amount`
  aliases.
- Settings: which figure to take when an invoice shows several amounts (6 or 12 months):
  the largest (default), the smallest, or leave blank.
- A warning about likely duplicates before an expense is saved.
- `LOG_LEVEL` (debug, info, warning, error) for the app and gunicorn. File names, which
  can hold a vendor, are logged at debug only.
- The app writes its Grafana dashboard to a shared volume for Grafana to provision.
- A site icon, and a README header with badges.
- Pre-release tags also publish the floating `:rc` image tag.

### Changed

- The vendor is the trading name, not the legal entity.
- The PDF's own contents are trusted over its file name.
- The import page calls its template flag "scanning", which is what it means.
- Developer tooling: a private file outside the repository holds the dev OneDrive sign-in,
  and worktrees run real OneDrive checks against a test folder only.

### Fixed

- A crash on PDFs over 500 KB, and more real-world invoice layouts are read correctly.
- The header's icon sits beside the Expenses link, which goes home.

### Security and quality

- CodeQL, Trivy, OpenSSF Scorecard, Dependabot, Ruff, Bandit, Hadolint and coverage in CI,
  on Python 3.15. Reviewed lint exceptions are excused where they occur, with the reason.
- GitHub Actions dependencies updated.

## 0.1.0-rc1 - 2026-11-08

The first candidate.

### Added

- Expense tracking and total cost of ownership for TeslaMate: a Flask UI, an `expenses`
  schema in the TeslaMate database, and a Grafana dashboard.
- The app connects as TeslaMate's own database user and creates its `expenses` schema on
  start. `scripts/provision-db.sh` remains as the optional least-privilege path.
- Upload invoice PDFs to OneDrive, into a folder per car. Sign in on Microsoft's page,
  choose folders by browsing, and create a new folder from the browser. Settings include
  the date format in uploaded file names (default `yymmdd`).
- Links to the UI and Grafana from the URLs set in TeslaMate's Settings, kept on the app's
  own Settings page and pre-filled from `FQDN_TM` on first start.
- A step-by-step Microsoft app registration walkthrough in the README and on the OneDrive
  page.
- A separate dev stack per git worktree, for parallel sessions.
- Release process in RELEASING.md.

### Fixed

- The header layout on phones.
- OneDrive Connect now goes to Microsoft by navigation, not a form redirect.

`0.1.0-rc1` was superseded by `0.2.0-rc1` and never released as stable. The version number
jumped because 0.2.0-rc1 added tables and renamed an environment variable.
