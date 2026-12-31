# Notifications

GarageBooks can push a notice to your phone when something needs you. You give it an address
(ntfy, an Apprise API, or a Home Assistant webhook) under **Settings → Notifications**, and a
[scheduled job](scheduled-jobs.md) sends the notices. With no address set, nothing is sent.

## What you are told, and when

| Notice | When | Sent again? |
|---|---|---|
| **A reminder is due soon** | The first time a [reminder](reminders.md) comes inside its lead time (by date or by odometer). | No: once. |
| **A reminder is overdue** | The first time it passes its date or odometer reading. | No: once. |
| **Registration expires** and **Lease ends** | The same two reminders that a car's [lease](leases.md) creates. A registration the provider renews for you is not sent, nor the end of a lease whose next lease is already entered. | As for any reminder. |
| **Microsoft client secret expires** | 30 days and again 7 days before the expiry date you entered on the Invoice storage page. | No: once for each. |
| **Microsoft client secret has expired** | Once the date has passed. | No: once. |
| **OneDrive sign-in lost** | When the app finds that Microsoft no longer accepts the saved sign-in. | Once each time it is lost. |
| **New invoice** | When the `mail` job finds a new email in a car's [mailbox folder](mailbox.md), or the `onedrive_folders` job a new PDF in a car's [OneDrive folder](onedrive.md). See [New invoices](#new-invoices). | No: once for each invoice. |
| **Emails waiting to import** | Only while **New invoice found** is unticked. When the `mail` job finds emails in a car's [mailbox folder](mailbox.md) that are not yet imported or skipped. | Once for each newest email: a new one arriving is told again. |
| **Expense ready to claim** | Only with a [claims connector](claims-connector.md). A new expense you can claim from the provider, once the provider's history has been looked at since you saved it and shows no claim for it. The `claims_watch` job does the looking, so the notice can follow a few minutes after you save. The button opens the Claim page; nothing is sent until you press **Submit claim**. | No: once for each expense, and only for one saved in the last 30 days. |
| **Mailbox sign-in lost** | When Microsoft no longer accepts the saved mailbox sign-in. | Once each time it is lost. |
| **TeslaMate is newer than tested** | Only if you tick it under Settings → Notifications (off by default). When the TeslaMate database moves past the release GarageBooks was tested with, so its figures are [held back](reference.md#teslamate-version). | Once for each new TeslaMate migration. |
| **Odometer declaration sent** | When an [odometer declaration](odometer-declarations.md) has been emailed (or filed, with email off): the file names, the kilometres and the closing odometer. | No: once for each. |
| **Odometer declaration in trouble** | When one can't be made or sent, or may not have been delivered, and when the sending sign-in stops working. | No: once for each. |
| **Map downloaded** | When a [map download](reminders.md#copying-to-an-sd-card-on-the-server) finishes. With the app's address set in Settings, the notice opens the Reminders page (ntfy shows a **Copy to SD card** button; other services add the link to the message). | Once for each download. |

Each notice names the car, the reminder and what it is due on. A reminder with an odometer reading that
isn't known (TeslaMate absent or held back, and no reading entered by hand) is told on its date alone:
the odometer is never guessed.

**Told again when it changes.** Changing a reminder's due date or odometer reading makes it a new event,
so it is told again when it next comes due. Resolving a reminder forgets what was said about it, so one
you reopen is told again. What has been sent is kept for a year, then forgotten.

**A burst is spread out.** At most 10 notices go in one pass (the job runs every 15 minutes). The rest
follow on the next passes. A notice counts as sent only once the service accepted it, so one that failed
is tried again.

**How the sign-in loss is noticed.** Whenever the app uses OneDrive and Microsoft refuses the saved
sign-in, it notes the time. Because you may not use OneDrive for days, the job also asks Microsoft once a
day (a normal token refresh, which also keeps the sign-in from going stale) while the app is signed in.
Connecting again clears it.

## New invoices

Each time the `mail` job (every 30 minutes) or the `onedrive_folders` job (every hour) finds a file or email in a car's
folder that has no expense yet and wasn't skipped, it reads it the way the import page does, and you are told once:

- the title names the vendor, the amount and the car: *New invoice: Example Tyres Pty Ltd $200.00 (Test car)*;
- the message gives the date, category, vendor and amount read, where it came from and the file's name, and what
  couldn't be read;
- **Accept** imports it as the notice says, at once: you have read the details and they are right. It is saved as
  any import is (an emailed PDF is copied into the car's invoice storage), and the expense list opens saying
  *Imported 1 invoice*. Accept is only offered when the date, category and amount were all read;
- **Open**, and tapping the notice itself, opens the car's import page with that invoice alone, filled in as read,
  with a link to the PDF or email: check it, correct it, and press **Import ticked**.

An invoice whose category doesn't suit the car (charging in a petrol car's folder, fuel in an electric car's) is told as
*Invoice in the wrong car's folder?*, with Open only, since it may belong to another car.

Accept never imports anything it can't be sure of. If the invoice looks like an expense already saved, doesn't look
like an invoice, needs you to tick which wheels were done (tyres), or has been imported or skipped since, it opens the invoice to check instead, saying why, and saves
nothing. Pressing it twice imports once. Its link holds a secret that only the notice has, so a link from anywhere
else can't import anything, and opening it shows a page that sends itself: a link preview imports nothing. In ntfy
these are two buttons; other services get both addresses as the last lines of the message. Both need the app's
address set in Settings.

### Accept without opening the browser

By default Accept opens the app, so you may have to sign in first. With ntfy the tap itself can do it: tick **Accept a new
invoice straight from its notice** under Settings → Notifications.

1. Pressing **Accept** makes the ntfy app post to the topic the notice came from. Nothing opens.
2. GarageBooks keeps a connection open to that topic, so it hears the tap at once, and imports the invoice on the server.
3. The notice changes to *Imported: …* with a link to the expense, or to *Not imported: …* with the reason and a link to
   the invoice. The same checks apply as above.

It works away from home wherever the ntfy app itself reaches your server: the Android app uses the client certificate you
added for that server for its buttons too. GarageBooks itself need not be reachable.

#### Turning it on

You need ntfy server 2.16 and Android app 1.22.2 or later.

1. Let the access token's user read the topic as well as write to it. On a server open to everyone there is nothing to
   do. On your own server, put your names at the top of this script and run it on the machine that runs ntfy:

    ```bash title="allow-accept.sh"
    #!/usr/bin/env bash
    # Let GarageBooks read its ntfy topics as well as write to them, so it hears Accept.
    set -euo pipefail

    NTFY="docker exec ntfy ntfy"    # "ntfy" is the container's name; without Docker, use: NTFY="sudo ntfy"
    NTFY_USER="garagebooks"         # the ntfy user your access token belongs to
    TOPICS="garagebooks"            # its topics, with spaces between them

    for topic in $TOPICS; do
        $NTFY access "$NTFY_USER" "$topic" read-write
    done
    $NTFY access "$NTFY_USER"       # shows what it may do now
    ```

    It can be run again safely. To undo it, change `read-write` to `write-only` and untick the box.

2. Under **Settings → Notifications**, tick **Accept a new invoice straight from its notice** and save. The app reads the
   topic once to check, and saves nothing if it is refused.

!!! warning "Who can accept"
    The ntfy app adds no login to a button, so the button holds the access token, and the secret of that one invoice.
    Anyone who can read the topic can accept an invoice; on an open server that is anyone who knows its name. Use a token
    made for GarageBooks whose user reaches only this topic. A login written in the server's address
    (`https://user:password@…`) can't be used for this: a password is never put in a notice.

Each tap is answered once, and after a failure that may pass the notice offers Accept again. ntfy keeps messages for 12
hours by default: a tap made while the app is down is answered when it is back, within that time. Only notices sent after
you tick the box have the new button. The app listens wherever its scheduled jobs run (`SCHEDULER`).

**What a folder already holds is not told.** The first time a car's folder is looked at, and again when you choose
another folder, what is in it is only noted: those files wait on the import page as before. Only what arrives after
that is told. Lease forms and agreements, and files that don't look like an invoice (a brochure), are not told.

**Not a flood.** At most 10 new files are read in one run of each job; the rest are read on the next. One imported
or skipped before the notice goes isn't told, and one not told within 14 days (notices off, say) is left to the
import page.

While **New invoice found** is ticked, **Emails waiting to import** is not sent: each new email is told itself.

!!! note "Not yet"
    One more notice is planned with the feature it reports on: **a lease budget heading for a shortfall** (L3).
    It is not sent yet. See the [roadmap](roadmap.md). A car's folder on the server is not watched yet.

## Links in a notice

Each notice links to the page where you deal with it, once the app's address is set in Settings. In ntfy,
tap the notice or its button. Other services get the address as the last line of the message.

| Notice | Opens |
|---|---|
| Reminders, registration and lease end | Reminders |
| Map downloaded | Reminders, at the map updates |
| Odometer declarations | The Claims page |
| New invoice | **Accept**: imports it, then the expense list (or [opens nothing](#accept-without-opening-the-browser)); **Open** (and the tap): that car's import page, for that invoice alone |
| Emails waiting to import | That car's mailbox import page |
| Microsoft client secret and sign-ins | Invoice storage |
| TeslaMate newer than tested | The front page |
| Test notice and new topic | Settings → Notifications |

## Choosing what is sent

**Settings → Notifications** lists every kind of notice under **What to send**: untick one to stop it. Below it are
the reminders that will notify you and what has been sent lately. If something else on your server also alerts you,
such as the [SD card helper](reminders.md#copying-to-an-sd-card-on-the-server) with `--hook`, untick **Map
downloaded** so you get one alert, not two.

## Setting it up

Open **Settings → Notifications**, choose the format, fill in its boxes and press **Save
notifications**. Then press **Send a test notice** to check it arrives.

<!-- screenshot: settings-notifications - The Notifications page of Settings, with an address saved and the test notice sent -->

!!! warning "The topic and the token are secrets"
    On an open server, anyone who has an ntfy topic name can read it and post to it, and anyone who has a
    webhook id can trigger it. You can see what you type, but once saved only the server's host is shown,
    and the address is never written to the log, the change history or an error message. A blank box keeps
    what is saved; **Remove the saved address and token** clears it.

    The address is stored in the `garagebooks` schema, unencrypted, so a database backup holds it. The
    access token is encrypted with `GARAGEBOOKS_ENCRYPTION_KEY` (the [OneDrive](onedrive.md) key), which
    must be set to save one, and be the same for the worker container.

The address must start with `http://` or `https://`. Because you choose it, and the app is only
reachable by you, an address on your own network (a self-hosted ntfy) works. Redirects are not followed:
use the final address.

### ntfy

Format: **ntfy**.

- **ntfy server**: ntfy.sh or your own, such as `https://ntfy.example`.
- **Topic**: letters, digits, `_` and `-`, such as `garagebooks`. On a public server pick one that is hard
  to guess.
- **Access token**: needed if your server denies anonymous publishing. It is sent as a Bearer token. A
  token for a user who may only write to this one topic (and read it, for
  [Accept without opening the browser](#accept-without-opening-the-browser)) is the safest.

ntfy makes a topic the first time something is published to it. **Save and create topic** saves the three
and publishes that first message; then subscribe to the topic in the ntfy app. Changing the server drops
the saved token, so it is never sent anywhere new.

Each notice has a priority and emoji tag by how urgent it is:

| Level | ntfy priority | Tag | Notices |
|---|---|---|---|
| Information | `min` | ✅ `white_check_mark` | New invoice, emails waiting to import, a declaration sent |
| Warning | `default` | ⚠️ `warning` | Due soon, client secret expiring, TeslaMate newer than tested |
| Error | `high` | 🚨 `rotating_light` | Overdue, client secret expired, a sign-in lost, a declaration in trouble |

A scheduled notice that finds the server unreachable or failing is tried three times, two seconds apart,
and again on the next pass. A title with characters outside plain ASCII (a car called "Zoë's") is encoded
as ntfy documents.

### An Apprise API

Format: **JSON**. Use the address of a configuration on your Apprise API server.

```text
https://apprise.example/notify/your-key
```

The notice is posted as JSON with `title` and `body`, which the Apprise API's `/notify` endpoint reads.

### A Home Assistant webhook

Format: **JSON**. Make an automation with a **Webhook** trigger and use its address.

```text
https://homeassistant.example/api/webhook/your-webhook-id
```

The notice is posted as JSON with `title` and `message` (and `body`, the same text). In the automation,
read them as `trigger.json.title` and `trigger.json.message`, for example to pass them to a
`notify` action.

## The test button

**Send a test notice** sends one notice now, to the address saved (save first if you have just changed
it), and says on the page how it went: sent, or in words why not (for example *the service answered HTTP
403*, or *could not be reached*). Neither ever includes the address.

## Seeing what the job did

The notices are sent by the `notifications` scheduled job, which runs every 15 minutes in the app or in
the [worker container](reference.md), wherever `SCHEDULER` puts the jobs. Its last run (when, and
*3 sent*, *nothing new*, *off*, or why it failed) is shown with the other jobs under Settings → Scheduled jobs.
With `SCHEDULER=off` no notices are sent.

## Upgrading

The app adds the table and columns it needs itself. If you use the restricted database role
(`scripts/provision-db.sh`), run that script again so the role can use the new `notification`, `invoice_watch` and
`found_invoice` tables.
(The `notify_token` and `notify_accept` columns need nothing more: the role already has the `setting` table.)
