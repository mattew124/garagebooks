# Reminders

Reminders keep track of what a car needs next: a tyre rotation every 10,000 km, a service every six
months, the registration. A reminder falls due on a date, on an odometer reading, or on whichever
comes first. Open **Reminders** in the header to see what is open, grouped by car: the car with the most urgent one comes first.

![The Reminders page, with open reminders and the form for a new one](images/reminders-page.png)

<!-- screenshot: reminders-page - The Reminders page: open reminders with their status, the add form and the resolved list -->

Nothing is sent to you. What is due is worked out each time you open a page (or the dashboard), so the
header's **Reminders** link shows how many are overdue or due soon, and the list of expenses carries a
short notice when something needs a look. Notifications are a later part of the
[roadmap](roadmap.md).

## Adding a reminder

Choose a car and say what it is for. With more than one car you can instead choose **all cars of a type** or **all
cars**: each gets its own reminder, counted from its own last expense and odometer. A group leaves out cars the service
item doesn't suit (no engine oil for an electric car), and cars that already have an open reminder with that title or
service item, and names them. A sold car is never added to, and resolving a repeating reminder
of a sold car adds no next one. A **Standard reminder** list offers common jobs: engine oil, oil
filter, engine air filter, spark plugs, timing belt, tyre rotation, wheel alignment, cabin air filter,
brake fluid, brake pads and discs check, coolant, wiper blades, 12 V battery check, scheduled service,
registration renewal and insurance renewal. Choosing one fills in the title, how often it repeats and the
first due date or odometer. The intervals are common ones: check them against the car's handbook. Engine
items are not offered for a battery electric car. You can change anything it fills in, or skip the list
and type your own.

<!-- screenshot: reminder-standard - The Add a reminder form with the Standard reminder list open -->

Then say **how often it repeats** (every so many months, kilometres or both). The next due is worked out
for you from when it was last done: the **Last done** boxes are filled from the car's latest expense for the
category or service item, and left empty they count from today and the odometer now. Type over the date or
reading it works out if you know better. With both a date and a reading, it falls due on whichever comes first.

"Last done" and resolving a reminder with an expense go by when the work was done, not when it was invoiced (the
date claims and financing go by). On the Add or Edit form of a **Service** or **Tyres** expense (or another per-wheel category; no other kind asks), **Service date** and **Service time** say when
(a date alone means noon); leave them empty and the invoice's date and time are used. Work can't be dated in the future (a registration or insurance can). Tyres, and Brakes on a service, must say which
wheels were done. While some wheels are still to do, work done in parts has a row
for each further time under **Also done on**, with its own **Fill from TeslaMate**: four tyres bought, two fitted on the service date (tick those wheels on
the expense) and the other two on a later day (add that day, tick the wheels, and enter the odometer then if you
know it; left blank, it is filled from TeslaMate's reading for that time when the car has one). A reminder counts from the latest time, with its odometer reading. The expense's page also lists, for a per-wheel category (Tyres) or item (Brakes), when each wheel was last done and the odometer then, from the expenses and further times together.

The expense list shows the date the work was done, and each further time, under the invoice date. The odometer follows the work too: setting the service date or time re-reads TeslaMate's odometer on the form (unless you typed one), **Fill from TeslaMate** uses them, and the estimated odometer shown beside an expense with none is for that moment.

Leave **How often** empty and the reminder is a **one-off**: the page then asks for its due date, odometer reading
or both, and nothing follows it when it is resolved.

### Suggested reminders

Where you have an expense for a service item (engine oil, oil filter, engine air filter, cabin air filter and so on)
or for insurance or registration, the **Reminders** page offers a **Suggested reminders** card at the top with the standard
interval for each, counted from that expense: engine oil and oil filter every 12 months or 15,000 km, the engine air
filter every 24 months or 30,000 km. Change the months or km beside any of them first (leave one empty to go by the
other alone). They are ticked; untick any, then **Add ticked reminders**. Nothing is
made without you pressing that. An item that already has an open reminder, one an electric car can't use, and a
sold car's are not offered. Saving an expense with service items ticked goes straight to the same card.

<!-- screenshot: reminders-suggested - The Suggested reminders card with its interval boxes -->

| Field | What it does |
|---|---|
| Category | Optional. When you save an expense in this category, the reminder is offered for resolving, already ticked. |
| Service item | Optional, for a reminder about one thing a service covers ("Cabin air filter every 2 years or 20,000 km"). When you save an expense with that item ticked, the reminder is offered for resolving, already ticked; a repeating reminder keeps its item. A reminder with an item is ticked by the item, not by its category. |
| Last done: on this date / at this odometer reading | Optional. Where the next due is counted from. |
| On this date / At this odometer reading | When it is due: worked out from how often and the last time, or typed in for a one-off. At least one is needed. |
| Warn me this many days / km before | The lead time: how early it counts as **due soon**. It starts at 30 days and 1,000 km; change it for each reminder. |
| Every (months) / Every (km) | How often it repeats; the next one is added when it is resolved. Leave both empty for a one-off. |
| Notes | Anything worth remembering, such as the part number. |

An error is shown beside the field it is about, and what you typed is kept.

## Infotainment map updates

For a Škoda with its VIN entered on the **Cars** page, the Reminders page has an **Infotainment map updates**
card. Press **Check for map updates** and GarageBooks asks [Škoda's update portal](https://updateportal.skoda-auto.com/)
which maps it offers for that car, then asks again each week. A release it hasn't seen on the car becomes a reminder
due that day, so your [notifications](notifications.md) tell you about it. The first check makes one for the maps
offered now: if the car already has them, resolve it.

- Checking **sends the car's VIN to Škoda**, so it is off until you switch it on. **Turn off weekly check** switches it off.
- The card lists what the portal says about each map: the version (compare it with the one your car shows), the
  region, the week it is valid from, the download size, the SD card size and the package name.
- GarageBooks can't see which maps the car has installed.
- Some VINs have no maps on the portal; the card says so.
- Only Škoda is supported so far. The portal has no public interface, so if its page changes the card says it
  couldn't be read.

### Downloading a map

**Download to the maps folder** fetches the package over 16 connections at once, because one connection to Škoda's
server is slow. It runs on the server, so you can close the page; while it is open, the percentage updates by itself. If it stops, press
Download again and it carries on. A file already in the folder is never written over. Downloading accepts Škoda's
legal terms, shown on its portal. Unzip the package onto an empty SD card as Škoda's manual describes.

The maps folder is usually a NAS share. Set it up once:

1. Mount the share on the Docker host, for an SMB share with a line like this in `/etc/fstab`, then
   `sudo systemctl daemon-reload` and `sudo mount /mnt/nas/maps`:

    ```
    //nas.example/maps /mnt/nas/maps cifs credentials=/etc/samba/creds-nas,uid=10001,gid=10001,_netdev,nofail,x-systemd.automount 0 0
    ```

2. Make the marker file on the mounted share: `touch /mnt/nas/maps/.garagebooks-maps`. A folder without it is taken
   for a share that didn't mount, and nothing is written there.
3. Set `MAPS_HOST_DIR=/mnt/nas/maps` in `.env`.
4. Start with the maps file added: `docker compose -f docker-compose.yml -f docker-compose.maps.yml up -d`.

### Copying to an SD card on the server

A container can't see an SD card, so a small helper on the server does this. It unzips the downloaded map straight
onto the card, so nothing is copied twice. Plug a card reader into the server (in a virtual machine, pass the reader
through to it), then install the helper once, from a checkout of GarageBooks:

```bash
sudo apt install 7zip exfatprogs
sudo install -m 755 scripts/map_card.py /usr/local/sbin/map_card.py
```

Save this as `/etc/systemd/system/map-card.service`, with your maps folder:

```ini
[Unit]
Description=Copy maps to an SD card for GarageBooks

[Service]
ExecStart=/usr/local/sbin/map_card.py watch /mnt/nas/maps
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now map-card
```

While it runs, a downloaded map has a **Copy to SD card** button. Press it, then plug the card in (or the other way
round). The card must be at least 32 GB, partitioned **MBR** (not GPT) and formatted exFAT or FAT32. To format one, run
this yourself on the server; it erases the card and asks you to type `yes` first:

```bash
sudo map_card.py format
```

The copy itself never formats a card. An earlier map on the card
is deleted first; a card holding anything else is left untouched, and the page says so. When the page says it is safe to remove, it is.

To be told by your own means, add `--hook /path/to/command` to the `ExecStart` line: the helper runs it as
`command event file message` when a new map arrives (`new-map`) and when a copy ends (`done`, `failed`).

With [notifications](notifications.md) set up, a finished download sends one with a **Copy to SD card** button that
opens this page.

<!-- screenshot: reminders-map-updates - The Infotainment map updates card, with a car switched on -->

## What the statuses mean

Each reminder shows a word as well as a colour:

| Status | When |
|---|---|
| **Overdue** | Past its date, or at or over its odometer reading. |
| **Due soon** | Within its lead time of the date or the reading (a reminder due today is due soon until the day is over). |
| **Upcoming** | Neither is close yet. |
| **Odometer unknown** | It is due by odometer, but no odometer is known for the car. It is listed with the due-soon ones and counted in the header: it is never treated as "not due". With a date as well, the date decides, and the page says the odometer is unknown. |
| **Provider renews** | A registration the lease provider renews: for your information, not counted in the header. |
| **Next lease loaded** | A lease end whose next lease is already entered: for your information, not counted in the header (see [below](#registration-and-lease-end)). |
| **Resolved** | Done. Resolved reminders are kept. |

The page shows the car's current odometer and where it came from. That is TeslaMate's, when it tracks
the car and can be read, or else the odometer on your latest expense. TeslaMate isn't needed: with none, enter the odometer on your expenses
and odometer reminders work the same.

## Resolving a reminder

Resolving never creates an expense. For a job you did yourself for nothing, such as rotating the tyres or checking
their pressures, resolve it with "No expense": the date and odometer are recorded and no cost is counted.

Resolve a reminder by linking the expense that did the job. There are two ways:

- **From the reminder**: choose **Resolve**, then pick one of the car's recent expenses. If there isn't
  one, choose "No expense", and give the date and, if you like, the odometer.
- **From the expense**: after you save an expense for a car that has open reminders, the next page
  offers them, with those in the same category as the expense already ticked. Editing an expense
  has the same link, **Resolve a reminder with this expense**.

A resolved reminder stays in the **Resolved** list, newest first, with the expense that did it. If you
resolved one by mistake, **Reopen** it.

An open reminder that has been done before says so: open **Done … times before** for each date, odometer reading
and expense. That covers the ones it repeated from, any of the same car's with the same title, and the car's earlier
expenses with its service item ticked (or, with no item, in its category), even from before you added the reminder.

### Repeating reminders

When you resolve a repeating reminder, the next one is created for you:

- its **date** is the day it was done plus the months you chose, in calendar months (31 October plus
  six months is 30 April: it never runs past the end of the month);
- its **odometer reading** is the odometer when it was done plus the distance you chose. That is the
  expense's odometer, else the best known on that date, else the previous
  reading it was due at;
- the title, category, lead times, repeat and notes carry over.

If no odometer is known to count from, the reminder says so and the next one is not created: add it
yourself. Reopening a reminder removes the next one it created, unless you have edited or resolved that
one since, in which case it is left alone and the page says so.

## Registration and lease end

If a car has a [lease](leases.md), two reminders appear by themselves: **Registration expires**, from the
lease's registration date, and **Lease ends**, with a lead time of 90 days. They are read from the lease
each time, so change the date on the lease and they follow; they disappear when the lease does. They
can't be resolved or deleted here, and link to the lease page. When the provider renews the registration
(the lease's "The provider renews it" box), **Registration expires** is for your information only and
is not counted in the header.

They come from the car's current lease: the one that hasn't ended yet, judged on the app's own day (`APP_TZ`),
so a lease that ended yesterday is gone this morning. When the next lease of the same car is already entered
(it starts no later than a week after this one ends), **Lease ends** is for your information only: it shows
**Next lease loaded**, says when the next lease starts ("next lease already loaded (starts 21 Nov 2026)"), is
never due soon or overdue, is not sent as a [notification](notifications.md) and is not counted in the header.

<!-- screenshot: reminders-next-lease-loaded - The Reminders page with a lease end whose next lease is already loaded -->

## On the dashboard

The Grafana dashboard has a **Reminders** table for the selected car: the title, due date and
reading, days and kilometres left, and the status. See [What the dashboard counts](dashboard.md#reminders).

<!-- screenshot: reminders-dashboard - The Reminders table on the dashboard -->

## Being told

A reminder can be pushed to your phone when it comes due soon and again when it is overdue: set up
[notifications](notifications.md) under Settings → Notifications.

## Upgrading

The app adds the reminders table and view itself when it starts. If you use the restricted database
role (`SKIP_MIGRATE=1`), run `scripts/provision-db.sh` again first.
