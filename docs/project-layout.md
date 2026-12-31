# Project layout

What each file in the repository is for. To find your way in:

* **The app** is `garagebooks/`: `__init__.py` builds it, `routes/` holds the pages, `templates/` their HTML,
  and the modules beside them hold the logic. All SQL is in `db.py` and `schema.sql`.
* **A page** is a module in `garagebooks/routes/`, a template in `garagebooks/templates/` and tests in `tests/`.
  "Where the pages are" in [Development](development.md) says how they fit together.
* **Tooling** runs through `make` (`Makefile`, which calls `scripts/`).
* **CI** is in `.github/workflows/`; [Development and release workflow](workflow.md) says what runs when.

A new, renamed or removed file changes this page in the same pull request: `tests/test_project_layout.py`
fails otherwise. Two folders are described as a whole rather than file by file: `changelog.d/` and
`docs/images/`.

## Top level

| File | What it is for |
|---|---|
| `README.md` | The front page: what GarageBooks is, a quick start and where the documentation is. |
| `REVIEW.md` | How to review a pull request: what counts as a finding. |
| `CHANGELOG.md` | What changed in each release. Built from `changelog.d/` at release time, not edited by hand. |
| `CLAUDE.md` | The rules and standards Claude Code follows here. Worth reading for anyone contributing. |
| `LICENSE` | The MIT licence. |
| `compatibility.json` | TeslaMate versions that released GarageBooks versions have been confirmed with after they shipped. Running installs read it. |
| `Makefile` | The front door to the developer tooling: `make help` lists every target. |
| `Dockerfile` | Builds the app's image. |
| `gunicorn.conf.py` | Settings for the web server inside the image: log level and request timeout. |
| `pyproject.toml` | Settings for pytest, Ruff, coverage, Bandit, vulture and towncrier. The app isn't built as a package. |
| `requirements.txt` | Python packages the app runs on, pinned. |
| `zensical.toml` | The documentation site: its menu and theme. |
| `docker-compose.yml` | The install: GarageBooks beside an existing TeslaMate stack. |
| `docker-compose.traefik.yml` | Optional override: publish through Traefik behind forward-auth. |
| `docker-compose.invoices.yml` | Optional override: keep invoices in a folder on the server. |
| `docker-compose.maps.yml` | Optional override: download infotainment maps into a folder on the server. |
| `.env.example` | Template for an install's settings (`.env`). |
| `.gitignore` | What git doesn't track. |
| `.dockerignore` | What isn't sent to the image build. |
| `.worktreeinclude` | Untracked files that Claude Code copies into each new worktree. |

## `garagebooks/`

The app. Routes are in [`routes/`](#garagebooksroutes).

| File | What it is for |
|---|---|
| `__init__.py` | Builds the Flask app (`create_app`). |
| `__main__.py` | `python -m garagebooks worker`: runs the scheduled jobs in their own process. |
| `errors.py` | Errors whose text is written for the user. |
| `wiring.py` | What `create_app` sets up before any page: database, TeslaMate, dashboards, invoice storage, request hooks. |
| `db.py` | The database queries, with one short connection per request. |
| `schema.sql` | The `garagebooks` database schema, applied on every start. |
| `sources.py` | Where a car's figures come from: the car list, odometer and charging costs. The only module that queries TeslaMate's tables. |
| `compat.py` | Which TeslaMate and PostgreSQL versions are tested, and holding TeslaMate's figures back on a newer one. |
| `confirmed.py` | Reads `compatibility.json`: whether this release was confirmed with a newer TeslaMate after it shipped. |
| `constants.py` | Fixed texts and settings the pages share. |
| `validation.py` | Turns a submitted form into clean values, or errors for each field. |
| `workrules.py` | The rules for work on the car: which wheels, no future dates, further times. |
| `logs.py` | Logging set-up (`LOG_LEVEL`). |
| `secretbox.py` | Encrypts the sign-ins and keys the app saves. |
| `updates.py` | Which version is running, and whether there is a newer release. |
| `settings_nav.py` | The pages in the settings sidebar, in order. |
| `dashboard.py` | Writes the Grafana dashboards shipped in the image to `DASHBOARD_DIR`. |
| `icons.py` | Fetches other products' icons rather than shipping them. |
| `acar.py` | Reads an aCar CSV export. |
| `linkt.py` | Reads a Linkt toll history CSV. |
| `statement.py` | Reads a bank or card statement CSV and matches its lines to expenses. |
| `invoices.py` | Guesses an expense from an invoice PDF. |
| `invoicewatch.py` | Finds new invoices in a mailbox or OneDrive folder during the scheduled scans. |
| `llm.py` | Optional reading with Google Gemini of what the built-in rules couldn't. |
| `images.py` | Turns a photo of an invoice into a one-page PDF. |
| `pagetidy.py` | Crops and straightens the photo of a page. |
| `docinfo.py` | Describes a document in a log line without revealing its contents. |
| `dupadvice.py` | What to do with a possible duplicate on the import page. |
| `pdfform.py` | Lists, fills and signs the fields of a PDF form. |
| `formtext.py` | The words printed beside each field of a PDF form. |
| `storage.py` | Where invoice PDFs are kept: OneDrive, or the server's folder. |
| `onedrive.py` | Uploads to a personal OneDrive through Microsoft Graph. |
| `drivestore.py` | The OneDrive folder listing, cached in the database so browsing is instant. |
| `outlook.py` | Reads invoices from an Outlook.com mailbox. |
| `tesla.py` | Tesla's Fleet API: charging invoices and service history. |
| `chargelink.py` | Links a charging receipt to TeslaMate's record of the charge. |
| `fuel.py` | Wording for a fill-up's figures. |
| `vendors.py` | Treats a business's several names as one. |
| `geocode.py` | Looks an address up on OpenStreetMap. |
| `suggest.py` | Addresses suggested while a Location is typed (Photon). |
| `places.py` | Fills in map points for expenses saved without one. |
| `lease.py` | Novated lease data and the figures worked out from it. |
| `leaseform.py` | Reads a provider's lease form to prefill Add a lease. |
| `tax.py` | Tax brackets by income year, and each person's choices. |
| `ato.py` | Reads tax rates from the ATO's pages. |
| `claims.py` | Sends an expense and its invoice to a claims connector ([protocol](claims-connector.md)). |
| `claims_schedule.py` | When to ask the claims provider for news, and sign in to it. |
| `claims_session.py` | Keeps the connector's provider session in the database, encrypted. |
| `code_email.py` | Deletes the claims provider's used sign-in code email. |
| `declarations.py` | Fills, signs, files and emails odometer declarations. |
| `declfolder.py` | A car's declarations folder: the latest form in it, and keeping forms out of the importer. |
| `reminders.py` | Reminders due by date, odometer reading, or both. |
| `recurrence.py` | The date and odometer arithmetic of repeating reminders. |
| `mapupdates.py` | Checks the maker's portal for new infotainment maps (Škoda). |
| `mapdownload.py` | Downloads a map package into the maps folder. |
| `mapcard.py` | The app's side of copying a map to an SD card. |
| `schedule.py` | The list of scheduled jobs and where they run. |
| `jobs.py` | The scheduler that runs them. |
| `jobtext.py` | Wording for the jobs on the Settings page. |
| `notices.py` | What the owner is told, and when. |
| `notify.py` | Sends a notice to ntfy, Apprise or a webhook. |
| `noticeaccept.py` | Handles the Accept button on a new-invoice notice, through ntfy. |

## `garagebooks/routes/`

One module per area. Each has a `register(app, ctx)`.

| File | What it is for |
|---|---|
| `__init__.py` | Registers every module's pages on the app. |
| `registry.py` | Collects a module's routes and hooks for registration. |
| `context.py` | The settings and services shared by every view. |
| `common.py` | Small helpers more than one area uses. |
| `misc.py` | Provider icons and the health check. |
| `api.py` | JSON endpoints the pages' scripts call: prefill, duplicates, fuel, odometer, import lists. |
| `expenses.py` | The expense list, and adding, editing and deleting. |
| `cars.py` | The Cars page. |
| `categories.py` | The Categories page. |
| `fuel_types.py` | Fuel types on the Categories page. |
| `service_items.py` | Service items. |
| `reminders.py` | The Reminders page. |
| `history.py` | Change history and what the app has learned from corrections. |
| `importing.py` | Shared by the folder and mailbox imports: file picker, reading a file into a row. |
| `import_confirm.py` | Checks and saves a folder or mailbox import. |
| `acar_import.py` | aCar upload and preview. |
| `acar_confirm.py` | Checks and saves an aCar import. |
| `linkt_import.py` | Linkt upload, preview and save. |
| `statement_match.py` | The bank statement check. |
| `place_suggest.py` | Addresses suggested for a Location box. |
| `statement_stations.py` | Choosing petrol stations for matched payments. |
| `new_invoices.py` | The buttons on a new-invoice notice. |
| `invoice_files.py` | Serves invoices kept in the server's folder. |
| `storage_kinds.py` | Folder choosing and importing for each kind of storage. |
| `stores.py` | Picks the storage for a car and gets the OneDrive token. |
| `onedrive_routes.py` | The Invoice storage page and Microsoft sign-in. |
| `tesla_routes.py` | The Tesla page, sign-in and sync jobs. |
| `settings.py` | The settings pages. |
| `vendor_names.py` | Settings, Vendor names. |
| `setup_fees.py` | Associate lease setup fees. |
| `leases.py` | The lease page and form, its documents and kilometre pace. |
| `fbt.py` | The FBT year report. |
| `claims.py` | Claiming an expense, and the Claims page. |
| `claims_auto.py` | The claims schedule's settings, and the sign-in check on a new expense. |
| `declarations.py` | Odometer declaration settings, preview, sending and history. |

## `garagebooks/templates/`

Jinja pages. A name starting with `_` is a part that other templates include.

| File | What it is for |
|---|---|
| `base.html` | The frame of every page: header, navigation and footer. |
| `settings_base.html` | The frame of every settings page, with the sidebar. |
| `index.html` | The expense list page. |
| `form.html` | Add and Edit expense. |
| `expense_view.html` | One expense. |
| `error.html` | The error page. |
| `cars.html` | Cars. |
| `categories.html` | Categories. |
| `history.html` | Change history. |
| `learned.html` | What the app learned from corrections. |
| `reminders.html` | Reminders. |
| `reminder_edit.html` | Edit a reminder. |
| `expense_reminders.html` | Resolve reminders from an expense. |
| `storage.html` | Invoice storage, with one card per place. |
| `browse.html` | The folder chooser. |
| `connecting.html` | Waiting for the OneDrive sign-in. |
| `import.html` | Import invoices from a folder or mailbox. |
| `accept_invoice.html` | Accepting a new invoice from a notice. |
| `acar_upload.html` | aCar import: upload. |
| `acar_preview.html` | aCar import: preview. |
| `linkt_upload.html` | Linkt import: upload. |
| `linkt_which.html` | Linkt import: choose the car. |
| `linkt_preview.html` | Linkt import: preview. |
| `statement_upload.html` | Bank statement check: upload. |
| `statement_preview.html` | Bank statement check: preview. |
| `statement_stations.html` | Choose petrol stations. |
| `pdf_viewer.html` | Shows an invoice PDF in the page. |
| `tesla.html` | Tesla invoices and service history. |
| `tesla_connecting.html` | Waiting for the Tesla sign-in. |
| `lease.html` | A car's lease page. |
| `lease_form.html` | Add or edit a lease. |
| `setup_fees.html` | Setup fees. |
| `fbt.html` | FBT year report. |
| `provider_check.html` | A lease's figures against what the provider really took. |
| `claim.html` | Claim one expense. |
| `claims.html` | The Claims page. |
| `declarations_preview.html` | Preview an odometer declaration. |
| `declarations_confirm.html` | Confirm sending a declaration. |
| `settings.html` | General settings. |
| `settings_invoices.html` | Invoice file settings. |
| `settings_tax.html` | Tax settings. |
| `settings_jobs.html` | Scheduled jobs. |
| `settings_notifications.html` | Notification settings. |
| `settings_ai.html` | Reading with AI. |
| `settings_vendors.html` | Vendor names. |
| `settings_claims.html` | Claims settings. |
| `_expense_list.html` | The expense list, shared by every page that shows one. |
| `_history_list.html` | The provider's claim history, laid out like the expense list. |
| `_category_choice.html` | Category choices and service item ticks. |
| `_service_items_field.html` | Service item ticks on an import row. |
| `_import_row.html` | One row of the invoice import. |
| `_acar_row.html` | One row of the aCar import. |
| `_import_dialogs.html` | Adding a category or service item without leaving an import. |
| `_new_car_card.html` | Details of a car an import will create. |
| `_reminder_fields.html` | The fields of a reminder. |
| `_suggested_reminders.html` | Standard reminders to tick. |
| `_error_summary.html` | The list of errors at the top of a long form. |
| `_message.html` | A one-line notice. |
| `_provider.html` | The storage provider's logo. |
| `_storage_local.html` | Invoice storage card: the server's folder. |
| `_storage_mail.html` | Invoice storage card: invoices by email. |
| `_storage_microsoft.html` | Invoice storage card: the Microsoft app registration. |
| `_storage_onedrive.html` | Invoice storage card: OneDrive. |
| `_claim_signin.html` | Signing in to the claims provider. |
| `_claims_declarations.html` | Odometer declaration settings. |

## `garagebooks/static/`

Served to the browser. There are no inline scripts, because the Content-Security-Policy allows only these files.

| File | What it is for |
|---|---|
| `style.css` | All styling, light and dark. |
| `app.js` | The pages' behaviour: forms, folder chooser, imports, calculators. |
| `view.js` | Applies the rows or tiles choice and column widths before the page draws. |
| `claims.js` | The claim page's provider sign-in. |
| `stations.js` | Choosing a petrol station from a list or map. |
| `suggest.js` | The list of addresses under a Location box. |
| `pdf-viewer.js` | Draws an invoice PDF with pdf.js. |
| `icon-32.png` | App icon, 32 px. |
| `icon-64.png` | App icon, 64 px. |
| `icon-180.png` | App icon for a phone's home screen. |
| `provider-grafana.svg` | Fallback Grafana icon. |
| `provider-microsoft.svg` | Fallback Microsoft icon. |
| `provider-onedrive.svg` | Fallback OneDrive icon. |
| `provider-outlook.svg` | Fallback Outlook icon. |

## `garagebooks/static/leaflet/`

Leaflet, the map library, copied unmodified into the repository.

| File | What it is for |
|---|---|
| `README.md` | The version, and how to update it. |
| `LICENSE` | Leaflet's licence (BSD-2-Clause). |
| `leaflet.js` | The library. |
| `leaflet.css` | Its styles. |

## `garagebooks/static/pdfjs/`

pdf.js, the PDF renderer, copied unmodified into the repository.

| File | What it is for |
|---|---|
| `README.md` | The version, and how to update it. |
| `LICENSE` | The pdf.js licence (Apache-2.0). |
| `pdf.min.mjs` | The library. |
| `pdf.worker.min.mjs` | Its background worker. |

## `dev/`

The developer stack, on its own test database. Driven by `make`.

| File | What it is for |
|---|---|
| `compose.yml` | The stack. |
| `compose.traefik.yml` | Publishes it through Traefik. |
| `env.example` | Template for its settings: copy to `dev.env` at the top of the checkout. |

## `requirements/`

| File | What it is for |
|---|---|
| `dev.txt` | Extra packages for tests and linting. |
| `docs.txt` | The documentation site's generator. |

## `db/`

| File | What it is for |
|---|---|
| `grants.sql` | Optional least-privilege database grants, used by `scripts/provision-db.sh`. |

## `grafana/`

| File | What it is for |
|---|---|
| `cost-of-ownership.json` | The Cost of Ownership dashboard. |
| `fuel.json` | The Fuel dashboard. |
| `trips.json` | The Trips and tolls dashboard. |
| `provider.yml` | Grafana provisioning, so an install loads the dashboards by itself. |
| `provider.dev.yml` | The same for the developer stack. |

## `scripts/`

Mostly run through `make`.

| File | What it is for |
|---|---|
| `vulture_whitelist.py` | Names the dead-code finder can't see being used. |
| `dev.sh` | The developer stack on its own test database: the engine behind `make`. |
| `ship.sh` | Merges pull requests, waits for the image and deploys it to the main developer stack. |
| `image-needed.sh` | Whether a merge needs a new `edge` image (only when what it is built from changed). |
| `merged.sh` | Shared check for whether work is already in `main`. |
| `sweep.sh` | Removes what merged work leaves behind: worktrees, branches, Docker volumes. |
| `upgrade-dev-db.sh` | Moves a developer database to a newer PostgreSQL major. |
| `onedrive-test-folder.py` | Points a developer stack at the OneDrive test folder (`make onedrive-link`). |
| `provision-db.sh` | Optional hardened database set-up with a least-privilege role. |
| `backup.sh` | Backs up, restores and checks the `garagebooks` schema alone. |
| `demo-seed.sql` | Invented TeslaMate data for the demo stack. |
| `dev-sample-expenses.sql` | Invented expenses for a developer stack. |
| `dev-sample-invoices.py` | Invented invoice PDFs for trying the import. |
| `dump-teslamate-schema.sh` | Prints the structure of the TeslaMate tables read from a running database. |
| `filter-schema-dump.awk` | Makes that dump loadable and stable. |
| `teslamate-compat.sh` | Tests the project against a given TeslaMate release. |
| `auto_rc.py` | Decides which release candidate the compatibility workflow may tag by itself. |
| `confirm_releases.py` | Tests the current releases against a TeslaMate release and records those that pass. |
| `merge-bot-pr.sh` | Opens a workflow's own pull request, approves its runs, and merges it once CI passes. |
| `changelog.py` | Builds a release's changelog entry from `changelog.d/`. |
| `changelog-entry.sh` | Prints one release's changelog entry. |
| `release_prep.sh` | Prepares a release pull request: changelog and documentation screenshots. |
| `teslamate-listing.sh` | Manages the entry on TeslaMate's "Projects using TeslaMate" page. |
| `teslamate_listing.py` | Keeps that entry in step with the app. |
| `ato_rates.py` | Reads tax rates from the ATO for the lease workbook. |
| `build_lease_workbook.py` | Builds the novated lease what-if workbook. |
| `codeql.sh` | Runs the CI CodeQL analysis locally. |
| `linked-packages.sh` | Lists the Debian packages the app loads, for the SBOM. |
| `sbom_usage.py` | Which serious findings are in packages the app loads. |
| `vex.py` | Manages the VEX statements about the image's findings. |
| `map_card.py` | Runs on the host: unzips a downloaded map onto an SD card. |

## `tests/`

`make test` runs them. Each needs Docker for a throwaway Postgres.

| File | What it is for |
|---|---|
| `__init__.py` | Makes `tests` importable. |
| `conftest.py` | Shared fixtures: a Postgres migrated by the real TeslaMate image, and the app. |
| `forms.py` | An invented PDF form for the declaration tests. |
| `fake_connector.py` | A stand-in claims connector for tests and developer stacks. |
| `test_acar.py` | Reading aCar exports. |
| `test_acar_import.py` | Importing aCar exports. |
| `test_actual_deductions.py` | Lease figures using the salary really deducted. |
| `test_after_tax.py` | Cost after tax. |
| `test_app.py` | The expense list, forms and categories. |
| `test_associate_tax.py` | Associate lease figures after tax. |
| `test_ato_rates.py` | Reading ATO rates. |
| `test_auto_rc.py` | Automatic release candidates. |
| `test_backup.py` | `backup.sh`. |
| `test_budget_sync.py` | Lease budgets from the provider. |
| `test_car_details.py` | VIN, year and body type. |
| `test_categories_page.py` | The Categories page. |
| `test_cbom_declarations.py` | The cryptography declarations match the code. |
| `test_changelog.py` | Building changelog entries. |
| `test_charge_link.py` | Linking charging receipts to TeslaMate charges. |
| `test_charging_invoice.py` | Reading Tesla charging invoices. |
| `test_claim_offer.py` | Offering to claim a new expense. |
| `test_claims.py` | Claiming an expense. |
| `test_claims_code_mail.py` | Finding the sign-in code in the mailbox. |
| `test_claims_history.py` | The Claims ledger. |
| `test_claims_renewal.py` | Asking the provider to pay a registration. |
| `test_claims_schedule.py` | The claims schedule. |
| `test_claims_code_delete.py` | Deleting the used sign-in code email. |
| `test_claims_session.py` | Saving and restoring the provider session. |
| `test_claims_signing.py` | Signed tokens for the connector. |
| `test_compat.py` | Behaviour on an untested TeslaMate. |
| `test_compat_script.py` | `teslamate-compat.sh`. |
| `test_confirm_releases.py` | `confirm_releases.py`. |
| `test_confirmed.py` | Reading the compatibility record. |
| `test_dashboard.py` | Writing the dashboards. |
| `test_debug_keep.py` | Keeping documents at debug level. |
| `test_declarations.py` | Odometer declarations. |
| `test_declarations_rounds.py` | When declarations are due, the claim method per FBT year, several cars, folders and permissions. |
| `test_dev_local_notes.py` | The local notes copy made by `dev.sh`. |
| `test_dev_setup.py` | `make setup`. |
| `test_dev_stack.py` | The developer stack stays away from live data. |
| `test_dev_stand_in.py` | Browser tests only use the stand-in connector. |
| `test_doc_logging.py` | Debug logs never hold document contents. |
| `test_docs.py` | The documentation site is complete and holds no real data. |
| `test_docs_drift.py` | The docs still list the settings and commands. |
| `test_drive_viewer.py` | Opening OneDrive invoices through the app. |
| `test_drivestore.py` | The cached OneDrive listing. |
| `test_duplicates.py` | Duplicate warnings. |
| `test_error_messages.py` | An unexpected error's text never reaches the browser. |
| `test_fbt.py` | FBT year and taxable value. |
| `test_fuel.py` | Litres and consumption. |
| `test_fuel_prefill_figures.py` | Working out a receipt's third figure. |
| `test_fuel_receipt.py` | Fuel receipts on the Add form. |
| `test_fuel_types.py` | Fuel types. |
| `test_graph_calls.py` | How many Microsoft Graph calls a scan makes. |
| `test_history.py` | Change history. |
| `test_icons.py` | Provider icons. |
| `test_images.py` | Photos as invoices. |
| `test_image_needed.py` | `image-needed.sh`. |
| `test_import.py` | Importing from a folder. |
| `test_import_identical.py` | Recognising a file already imported. |
| `test_import_lease.py` | Lease forms during import. |
| `test_import_location.py` | Locations from charging invoices. |
| `test_import_merge.py` | Merging PDFs into one expense. |
| `test_import_remembered.py` | Remembering what was read. |
| `test_import_rows.py` | Import rows. |
| `test_import_service_date.py` | Service dates during import. |
| `test_import_setup_fee.py` | Setup fee invoices during import. |
| `test_invoice_watch.py` | Scheduled invoice scans. |
| `test_invoices.py` | Guessing an expense from a PDF. |
| `test_jobs.py` | The scheduler. |
| `test_jobs_page.py` | The Scheduled jobs page. |
| `test_km_pace.py` | Kilometre pace. |
| `test_learning.py` | Learning from corrections. |
| `test_lease.py` | Lease details. |
| `test_lease_form.py` | Reading lease forms. |
| `test_lease_workbook.py` | The lease workbook. |
| `test_linkt.py` | Reading Linkt histories. |
| `test_linkt_import.py` | Importing Linkt histories. |
| `test_listing.py` | The TeslaMate project listing. |
| `test_llm.py` | Reading with Gemini. |
| `test_llm_photo.py` | Reading photos with Gemini. |
| `test_local.py` | Invoices in the server's folder, through the app. |
| `test_local_folder.py` | The server folder storage itself. |
| `test_location.py` | Looking up locations. |
| `test_logging.py` | Log levels, and no secrets in logs. |
| `test_mailbox.py` | Importing from a mailbox. |
| `test_makefile.py` | Every `dev.sh` command has a `make` target. |
| `test_map_card.py` | Copying maps to an SD card. |
| `test_mapdownload.py` | Downloading maps. |
| `test_mapupdates.py` | Detecting new maps. |
| `test_merge_bot_pr.py` | Merging a workflow's own pull request. |
| `test_name_races.py` | Two people adding the same name. |
| `test_outbound_docs.py` | Every outside address in the code is in the firewall list. |
| `test_no_network.py` | The tests never reach the internet. |
| `test_notice_accept.py` | The Accept button on notices. |
| `test_notice_links.py` | Notices link to the right page. |
| `test_notification_choices.py` | Switching notices on and off. |
| `test_notifications.py` | What is notified, and when. |
| `test_notify.py` | Sending a notice. |
| `test_ntfy_settings.py` | ntfy settings. |
| `test_odometer_estimate.py` | Estimated odometer readings. |
| `test_odometer_link.py` | The Fill from TeslaMate button. |
| `test_onedrive.py` | OneDrive uploads. |
| `test_per_km.py` | Claiming by the kilometre. |
| `test_photo_tidy.py` | Straightening and cropping photos. |
| `test_postgres_versions.py` | Supported PostgreSQL versions. |
| `test_powertrain.py` | Categories that apply only to some cars. |
| `test_project_layout.py` | This page names every file. |
| `test_properties.py` | Property-based tests of the parsers. |
| `test_properties_routes.py` | Property-based tests of the routes. |
| `test_provider_check.py` | Checking lease figures against deductions. |
| `test_python_version.py` | The image and CI use one Python version. |
| `test_receipts.py` | Till receipts that aren't fuel. |
| `test_registration_gst.py` | GST on registration. |
| `test_release_prep.py` | `release_prep.sh`. |
| `test_reminder_frequency.py` | Next due dates from the frequency. |
| `test_reminder_history.py` | Past completions and suggested intervals. |
| `test_reminders.py` | Reminders against a real database. |
| `test_reminders_by_car.py` | Reminders grouped by car. |
| `test_reminders_logic.py` | What is due (no database). |
| `test_sale.py` | Selling a car. |
| `test_sbom_usage.py` | Which findings are in loaded packages. |
| `test_secretbox.py` | Encryption of saved secrets. |
| `test_service_date.py` | Service dates and further visits. |
| `test_service_migration.py` | Upgrading old service categories. |
| `test_services.py` | Service items. |
| `test_settings_pages.py` | The settings area. |
| `test_setup_fees.py` | Setup fees. |
| `test_ship.py` | `ship.sh`. |
| `test_sources.py` | Working with and without TeslaMate. |
| `test_statement_match.py` | Matching bank statements. |
| `test_statement_stations.py` | Choosing stations for statement payments. |
| `test_station_lookup.py` | Finding a receipt's station. |
| `test_suggest.py` | Address suggestions and the point of the one picked. |
| `test_station_relocate.py` | Moving fuel expenses to their station's point. |
| `test_stop_hook.py` | The Claude Code Stop hook. |
| `test_sweep.py` | `sweep.sh`. |
| `test_tax_years.py` | Tax brackets by year. |
| `test_tco_dashboard.py` | After-tax cost on the dashboard. |
| `test_tesla.py` | The Tesla sync. |
| `test_trips_dashboard.py` | The Trips and tolls dashboard. |
| `test_updates.py` | The footer's version and update link. |
| `test_upgrade.py` | Upgrading from the old schema name. |
| `test_upgrade_dev_db.py` | `upgrade-dev-db.sh`. |
| `test_upload_folders.py` | Invoice subfolders by category. |
| `test_validation.py` | Form validation. |
| `test_vendor_names.py` | Several names for one business. |
| `test_vex.py` | VEX statements. |
| `test_wheels.py` | Which wheels a cost was for. |
| `test_work_rules.py` | Compulsory wheels, no future work, further times and the list's done dates. |
| `test_workflows.py` | GitHub workflows act on the right branch. |
| `test_worktrees.py` | Each git worktree gets its own stack. |
| `test_yearly_savings.py` | Yearly lease savings. |

## `tests/e2e/`

The real app driven by Chromium (`make test-e2e`). CI runs these.

| File | What it is for |
|---|---|
| `__init__.py` | Makes the folder importable. |
| `conftest.py` | Serves the app locally and opens the browser. |
| `seed.py` | Invented data for these tests and the documentation screenshots. |
| `test_pages.py` | Every primary page opens cleanly. |
| `test_pages_more.py` | Cars, leases, FBT, imports, Tesla and reminders. |
| `test_workflows.py` | What an owner does: add, find, change, delete. |
| `test_tiles.py` | Nothing in the list's tiles is squashed, on the All and Claims pages. |
| `test_forms.py` | The Add and Edit forms. |
| `test_category_fields.py` | Each category shows only its own fields. |
| `test_scripts.py` | What the pages' scripts do. |
| `test_layout.py` | Layout on phones and desktops, light and dark. |
| `test_consistency.py` | Every page is centred and none scrolls sideways. |
| `test_local_folder.py` | The server's invoice folder. |
| `test_seed.py` | The demo seed on an empty database. |
| `test_screenshots.py` | Takes the documentation screenshots. |

## `tests/browser/`

Browser tests against a running developer stack (`make test-browser`). Not run by CI.

| File | What it is for |
|---|---|
| `run.py` | The tests. |
| `screenshots.py` | Demo stack screenshots (`make demo-screenshots`). |
| `Dockerfile` | The Playwright image they run in. |
| `requirements.txt` | The Playwright package, matching the image. |

## `tests/fixtures/`

Invented sample documents.

| File | What it is for |
|---|---|
| `acar-records.csv` | An aCar export. |
| `acar-two-vehicles.csv` | An aCar export with two cars. |
| `associate-lease-form.txt` | The text of a lease form. |
| `ato-ev-charging.html` | The ATO's home charging rate page. |
| `linkt-history.csv` | A Linkt history. |
| `schema-0.4.0-rc1.sql` | An old release's schema, for the upgrade test. Never edited. |

## `docs/`

The [documentation site](https://mattew124.github.io/garagebooks/), one page per file. `docs/images/` holds the screenshots, which are generated, not edited.

| File | What it is for |
|---|---|
| `releasing.md` | Version numbers and the steps from release candidate to stable. |
| `index.md` | Home page. |
| `project-layout.md` | This page. |
| `setup.md` | Installing. |
| `publishing.md` | Publishing with Traefik and Cloudflare. |
| `microsoft-account.md` | Registering the Microsoft app. |
| `onedrive.md` | OneDrive uploads. |
| `local-folder.md` | The invoice folder on the server. |
| `importing.md` | Importing invoices. |
| `reading-with-ai.md` | Reading documents with AI. |
| `mailbox.md` | Invoices by email. |
| `tesla.md` | Tesla invoices and service history. |
| `reminders.md` | Reminders. |
| `odometer-declarations.md` | Odometer declarations. |
| `notifications.md` | Notifications. |
| `scheduled-jobs.md` | Scheduled jobs. |
| `backup.md` | Backup and restore. |
| `dashboard.md` | What the dashboard counts. |
| `reference.md` | Reference details. |
| `leases.md` | Leases. |
| `lease-calculations.md` | How novated lease figures are calculated. |
| `claims-connector.md` | The claims connector protocol. |
| `development.md` | Developing and testing. |
| `workflow.md` | What runs from commit to release. |
| `roadmap.md` | Planned work. |
| `vulnerabilities.md` | VEX statements about the image. |
| `cbom.md` | The cryptographic bill of materials. |

## `docs/assets/`

| File | What it is for |
|---|---|
| `logo.png` | The logo. |
| `icon-32.png` | Favicon. |
| `icon-64.png` | The site's header icon. |
| `lease-calculator-example.xlsx` | Example lease workbook. |

## `changelog.d/`

One file per change, `+<topic>.<type>.md`, gathered into `CHANGELOG.md` at release and then removed.

| File | What it is for |
|---|---|
| `README.md` | The naming rules and entry types. |
| `template.md.jinja` | The layout of a release's entry. |

## `cbom/`

The [cryptographic bill of materials](cbom.md).

| File | What it is for |
|---|---|
| `config.json` | Settings for the CBOM tool. |
| `declared.json` | Reviewed declarations of cryptography that no scanner sees. |
| `baseline.json` | Findings the check accepts, each with a reason. |
| `probe.py` | Runs inside the image to report what only it knows. |
| `cbom.cdx.json` | The generated CBOM. |
| `kit.ref` | The pinned version of the CBOM tool. |

## `vex/`

| File | What it is for |
|---|---|
| `garagebooks.openvex.json` | What each serious image vulnerability means for GarageBooks. |

## `.github/`

| File | What it is for |
|---|---|
| `CONTRIBUTING.md` | How to set up, make a change and open a pull request. |
| `SECURITY.md` | How to report a vulnerability, and which versions are supported. |
| `dependabot.yml` | Automatic dependency updates. |
| `pull_request_template.md` | The pull request checklist. |
| `release.yml` | How release notes group pull requests. |
| `teslamate-listing.md` | Our entry for TeslaMate's projects page. |
| `teslamate-listing-pr.md` | The pull request text that proposes it. |

## `.github/ISSUE_TEMPLATE/`

| File | What it is for |
|---|---|
| `bug_report.md` | Bug report form. |
| `feature_request.md` | Feature request form. |
| `config.yml` | Issue chooser settings, pointing security reports to private advisories. |

## `.github/workflows/`

See [Development and release workflow](workflow.md).

| File | What it is for |
|---|---|
| `ci.yml` | Every check a pull request must pass. |
| `edge.yml` | Publishes an `edge` image from each green `main`. |
| `release.yml` | Publishes an image and release from a `v*` tag. |
| `codeql.yml` | CodeQL code scanning. |
| `security.yml` | Vulnerability scans, also weekly. |
| `sbom.yml` | Software bill of materials. |
| `cbom.yml` | Cryptographic bill of materials. |
| `scorecard.yml` | OpenSSF Scorecard. |
| `zap.yml` | OWASP ZAP scan of the running app. |
| `docs.yml` | Builds and publishes the documentation site. |
| `docs-sync.yml` | Run by hand before a release: updates the docs to match the code. |
| `docs-screenshots.yml` | Takes the documentation screenshots. |
| `teslamate-compat.yml` | Daily check against new TeslaMate releases. |

## `.zap/`

| File | What it is for |
|---|---|
| `rules.tsv` | Reviewed ZAP findings to ignore or fail on. |

## `.claude/`

Claude Code set-up for this project.

| File | What it is for |
|---|---|
| `settings.json` | Denied actions and hooks. |

## `.claude/hooks/`

| File | What it is for |
|---|---|
| `on-stop.sh` | A session can't finish while Ruff or vulture find something. |

## `.claude/commands/`

| File | What it is for |
|---|---|
| `docs-sync.md` | `/docs-sync`: fix documentation drift. |

## `.claude/skills/`

| File | What it is for |
|---|---|
| `worktree/SKILL.md` | Set up, use and clean up a worktree and its dev stack. |
| `release/SKILL.md` | Tag, test and publish a release. |
| `verify/SKILL.md` | Which checks to run for a change. |
| `test-stack/SKILL.md` | Bring up and check the main developer stack. |
| `test-stack/smoke.py` | Fetches every page linked from the home page. |
| `vex-triage/SKILL.md` | Assess image vulnerabilities and update VEX. |
