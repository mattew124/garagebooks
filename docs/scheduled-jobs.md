# Scheduled jobs

Some work has to happen on a timetable, whether or not anyone has the app open. GarageBooks has a
small scheduler for it. It needs nothing to set up: by default it runs inside the app, and you can
move it to a container of its own.

## The jobs

| Job | Runs | What it does |
| --- | --- | --- |
| `teslamate` | every hour | Looks at TeslaMate again: adds its new cars, and holds its figures back or lets them through (see [TeslaMate version](reference.md#teslamate-version)). With no TeslaMate it records that, and nothing else. |
| `dashboard` | every 6 hours | Rewrites the Grafana dashboard file, so its time range and panels follow the data. |
| `ato_rates` | every 7 days | Reads the income tax brackets and the home charging rate for an electric car from the ATO's pages (see [Live rates from the ATO](lease-calculations.md#live-rates-from-the-ato)). If a page can't be read (an install with no internet) or has changed shape, it fails and keeps the rates it has. |
| `onedrive_folders` | every hour | Brings the app's listing of your [OneDrive](onedrive.md) folders and PDFs up to date; the first one lists the whole drive and takes a few minutes if it is large. Then reads each new PDF in a car's OneDrive folder for a [New invoice notice](notifications.md#new-invoices). Says *no OneDrive connected* until OneDrive is. |
| `mail` | every 30 minutes | Looks in each car's [mailbox folder](mailbox.md) and counts the emails not yet imported, for the Invoice storage page and a notice, and reads each new one for a [New invoice notice](notifications.md#new-invoices). It only reads. Says *no mailbox connected* until the mailbox is. |
| `tesla_charging` | every hour | Brings in new Tesla charging sessions with their invoices, adds each as a charging expense and sets the matching TeslaMate charge's cost (see [Tesla invoices](tesla.md)). Says *no Tesla connected* until Tesla is. |
| `claims_session` | every hour | Keeps the [claims connector](claims-connector.md#get-v1session-and-put-v1session-optional)'s saved provider sign-in, encrypted, and gives it back if the connector loses it, so a restart doesn't need another emailed code. Does nothing while claims aren't set up or no encryption key is set. |
| `claims_schedule` | every hour, acts only when something is due | Does the [claims provider's automatic sync](claims-connector.md#automatic-sync): payments and deductions, and the status of claims not yet finalised, as set under Settings → Claims. Signs in first when needed. |
| `declarations` | every hour, acts only when something is due | Checks whether any car's [odometer declaration](odometer-declarations.md) is due (and if so makes, signs, files and emails it), retries one that didn't go, and once a day checks the sending sign-in. Says when each car's next one is due, or *off* until turned on. |
| `claims_watch` | every 20 minutes | Fetches the [claims connector](claims-connector.md)'s history when an expense saved lately could be claimed and the history hasn't been looked at since, so the *Expense ready to claim* notice is only sent for one the provider doesn't already hold. Says *nothing new to look for*, or that the provider isn't signed in, and leaves the provider alone then. Does nothing while claims aren't set up. |
| `places` | every 10 minutes | Finds the map point of expenses saved with a Location but no point yet (an import, say) on OpenStreetMap, a few at a time and never faster than a request a second (see [Address lookup](reference.md#address-lookup)). Does nothing if `ADDRESS_LOOKUP=0`. |
| `map_updates` | every 7 days | Asks Škoda's update portal about each car switched on for [map updates](reminders.md#infotainment-map-updates), and adds a reminder for a new release. It sends the car's VIN to Škoda; with no car switched on it sends nothing. |
| `tesla_service` | every 12 hours | Brings in Tesla's finished service visits as Service expenses. Says *no Tesla connected* until Tesla is. |
| `notifications` | every 15 minutes | Sends the [notices](notifications.md) you asked for: a reminder coming due, the Microsoft client secret nearing its expiry, the OneDrive or mailbox sign-in lost. Does nothing, and says *off*, until an address is set on the Settings page. |

A job that was missed (the app was stopped for a day) runs once when something is running again, not
once for every time it was missed. A new job runs the first time the scheduler looks, within a
minute of the app starting.

## Where they run

Set `SCHEDULER` in `.env` and restart:

| Value | Meaning |
| --- | --- |
| `app` | The default. A background thread in the app container runs the jobs. |
| `worker` | The app runs none. A second container from the same image does (below), so the web process stays light. |
| `off` | Nobody runs them. The dashboard is then only rewritten when the app starts, and nothing looks at TeslaMate again between restarts. |

Anything else is reported in the log and treated as `app`.

## Running the worker container

The worker is in `docker-compose.yml` under a compose profile, so it does not start unless you ask.
Set `SCHEDULER=worker` in `.env` (so the app leaves the jobs to it), then start both:

```bash
docker compose --profile worker up -d
```

The worker is the same image started with `python3 -m garagebooks worker`. It listens on no port,
has the same read-only filesystem and dropped capabilities as the app, reads the same `.env`, and
writes the dashboard into the same `dashboards` volume. If you use
[`docker-compose.invoices.yml`](local-folder.md), it gets the invoice folder too. It stops promptly
when told to (`docker stop`, `docker compose down`) and the restart policy starts it again if it
dies.

If you set `SCHEDULER=worker` but never start the worker, nothing runs the jobs: the Settings page
says so (each job stays at *Not run yet*, or its last run gets older).

To go back, remove `SCHEDULER` from `.env` (or set it to `app`), then `docker compose up -d`. A
worker container left over is stopped with `docker compose --profile worker down`.

## How processes share the work

Each job has one row in the `garagebooks.job` table: when it last started and finished, and how it
went. Before running a job, a process claims it with a single `UPDATE` that only succeeds if the job is
due, so when several processes look at once (the app's two web workers, or the app and a worker
container) exactly one of them runs it. The others skip it. You can therefore run more than one
process without the jobs running twice.

A job's own changes are saved only if it finishes. If it fails, they are undone.

## Where to see them

**Settings → Scheduled jobs** lists each job: what it does, how often, when it last
ran (in your timezone), how it went, and when it is next due. The section also says where the jobs
run. It is read-only.

<!-- screenshot: settings-scheduled-jobs - The Scheduled jobs section of the Settings page, showing both jobs after a run -->

| Shown | Meaning |
| --- | --- |
| Not run yet | The scheduler has not got to it. |
| OK | The last run finished. A few words say what it did. |
| Failed | The last run failed, with the reason. |
| Running, or interrupted | It started and never reported finishing: it is running now, or the container stopped part-way. It is run again at its next turn. |

## When a job fails

The failure is recorded and shown on Settings, the log has the details (`docker compose logs
garagebooks`, or the worker's), and the other jobs carry on. A failed job is not retried at once: it
waits for its next turn, so a fault does not turn into a loop.

## Restricted database role

If you use the least-privilege role from `scripts/provision-db.sh` with `SKIP_MIGRATE=1`, run the script
again after upgrading: the scheduler needs the grant on the `garagebooks.job` table that this
version adds.

## Fuel station points

Fill-ups saved before a station's own point was searched for sit on the middle of their street, which can be a
kilometre from the pumps. **Settings, Scheduled jobs, Fuel station points** has a button, **Move fill-ups to their
station**, that fixes them 25 at a time: each fill-up with an address is looked up as a petrol station on its street
(under its vendor's name, then its business's name, then its old names from **Vendor names**), and moved only if
OpenStreetMap knows that station. A fill-up it can't find keeps its point. The page says how many it moved and, if
there are more, the button goes on with the next 25. It never asks faster than a request a second.
