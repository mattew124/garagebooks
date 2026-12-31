# GarageBooks

Track what your Tesla costs to own.
Record every expense (purchase, insurance, registration, tyres, servicing) in a small web app, and see
the total cost of ownership in TeslaMate's own Grafana, alongside the charging costs TeslaMate
already tracks.

!!! warning "Vibe coded"

    This project was written with an AI coding assistant (Claude Code), directed
    and tested by a person, not hand-written or audited line by line. It has tests, runs in a
    read-only, non-root container and only writes inside its own `garagebooks` schema, but treat it as
    you would any young, unreviewed software: back up your TeslaMate database before first use, and
    read the code before you trust it with anything you care about.

New here? Start with [Setup](setup.md).

## Finding your way around

The header holds the links to the everyday pages and stays on one line. **Settings** opens the settings area, with
its pages listed down the left: General, Categories, Invoice files, Invoice storage, Learned corrections, Vendor names, Tax, Tesla
invoices and service history, Notifications, Reading with AI and Scheduled jobs. On a phone the header shows **Cars**,
**Reminders** (with the number needing attention), **+ Add** and a menu button for the rest, and the settings list
folds behind a button at the top of the page.

<!-- screenshot: header-phone-menu - The header on a phone with the menu button open, and the settings sidebar on a wide screen -->

## The dashboard

The **Cost of Ownership** dashboard in Grafana: total cost of ownership, purchase vs running vs
charging, cost per km, per day and per month, monthly spend by category, cumulative cost, and a
table of every expense with a link to its invoice. [What the dashboard counts](dashboard.md) explains
each figure. A car that runs on fuel also gets a [Fuel dashboard](dashboard.md#fuel-dashboard).

![The Cost of Ownership dashboard in Grafana](images/dashboard.png)

## The expense list

Every expense, with its category colour, the total and a link to the invoice. Sort by any column,
either way (click a heading, or use **Sort by** and **Order**), and switch between rows and tiles with
the toggle beside the filter. In rows, drag the edge of a column heading to make that column wider or
narrower (double-click it for the usual widths); your widths are remembered in the browser. Refunds
and rebates show in green, and the app follows your device's light or dark setting.

Click a row or tile (or the vendor's name) to open the expense for viewing: every figure on one page, with
the invoice, attached documents and claim, and an **Edit** button. **Edit** in the row still goes straight to the form.
The menu starts with **Cars** and **Reminders**, which stay in the bar on a phone; the rest is behind the menu button.

![The expense list as rows on a desktop, with category colours and the total](images/expense-list-rows.png)

![The expense list as tiles, with the sort and layout controls](images/expense-list-tiles.png)

## Cars

![The Cars page, listing each car with its details](images/cars-page.png)

The **Cars** page lists your cars. The ones TeslaMate tracks are added by themselves and follow
TeslaMate's name until you rename them here. Any other car, electric or not, is added by hand, with
its type, make and model; TeslaMate isn't needed at all. The name is optional: a car with none is called
by its make and model. The purchase price, date bought and odometer at purchase are edited on the car's
card too. They are kept as one expense in a purchase category, so the price counts once; a car with
several purchase expenses is edited in the expense list. Each car shows its latest odometer: TeslaMate's,
or else the odometer on its latest expense. A car's model year can be typed as it is written, such as MY19, and
is shown that way. The page also says whether TeslaMate is connected, not
configured, or unavailable and why.

<!-- screenshot: cars-page - The Cars page, with a TeslaMate car and a car added by hand -->

A car paid for through a novated lease has a **Lease** link: the details from the provider's
statement, its yearly budgets (when [budgets are turned on](leases.md#lease-budgets)) and a few checks on them. See [Leases](leases.md).

### Selling a car

When you sell a car, open **Sold this car?** on its card and enter the date it sold and what it sold
for (0 if it was given away), and the final odometer, then **Save sale**. The final odometer is required
for a car TeslaMate doesn't track, and optional for one it does (leave it empty to use TeslaMate's). The card then reads *Sold 12 Mar 2026 for $31,000.00*.
**Clear sale** takes it back if you entered it by mistake. The date can't be in the future; a date
before the car's first expense is accepted, with a warning.

A sold car is not removed. Its total cost of ownership is the purchase price plus running costs and
charging, **less the sale price**; the time owned, and so every per-day and per-month figure, stops at
the sale date; and the distance stops at the final odometer, or the last odometer known on or before the sale date. You can still add
an expense to a sold car (a late bill, say), but it goes after your other cars in the Add form's car
list, marked *(sold)*. The dashboard names the car *(sold)* in its **Car** box and shows a **Sold**
tile. See [What the dashboard counts](dashboard.md).

<!-- screenshot: cars-sold - A car marked as sold on the Cars page, with its sale date and price -->

## Reminders

The **Reminders** page keeps track of what a car needs next: service that falls due on a date, an
odometer reading or whichever comes first, repeating ones such as a tyre rotation every 10,000 km, and
the registration and lease end from a car's lease. Resolve one by linking the expense that did the
job. See [Reminders](reminders.md).

## Adding an expense

Category, date, time, amount, odometer, vendor, notes and the invoice. The odometer can be filled in
from TeslaMate's own position data for the chosen date and time: the **Fill from TeslaMate** button
appears only for a car that TeslaMate tracks, and only while TeslaMate is connected. Any other car has an
**Estimate from recent readings** button, which works the odometer out from the readings entered on the car and on
its other expenses near that date (see [Estimated odometer](importing.md#estimated-odometer)); it says so when there
aren't enough to go on, and the figure it puts in the box is yours to check. The amount field works out sums
(`120.50+89.95`, `400/3`) when you leave it, press Enter or save, and has keys for the operators.
On an expense you have already saved, an invoice shows as a link (with **Download** for one in the invoice
folder), and **Replace the invoice** opens the file box and the OneDrive or folder picker; the link itself isn't a
text field to retype, a new import is how it changes. A receipt or invoice chosen there is read as on the Add page,
but only fills fields that are still empty (litres, price per litre, odometer, vendor, location); where it disagrees
with what the expense has, a button offers the receipt's figure and nothing is changed until you press it.
Editing an expense, then saving or cancelling, returns you to the category and order you were
looking at.

![The form for adding an expense](images/expense-form.png)

The categories an expense can go in are kept under **Settings → Categories**:

![The Categories page, with each category and its colour](images/categories-page.png)

<!-- screenshot: amount-calculator - The amount field with a sum typed in and its result -->

### Fuel

You can say which **fuel type** was bought (Unleaded 91, Premium 95 and 98, E10, Diesel and LPG to begin with). Edit that list under
**Categories**, in **Fuel types**: add, rename or delete (a deleted type leaves its fill-ups without one). A receipt that names the
grade on its pump line fills it in (and, with Gemini on, it is asked when the text doesn't say). When a receipt gives any two
of the amount, the litres and the price per litre, the Add page works out the third. The type shows beside the litres in the list and in the Fuel dashboard's table.

An expense in a category that **Records litres** (**Fuel** to begin with; change it with the tick on the
**Categories** page) also asks, before the odometer, for the litres and an optional **$/L** (price per litre), whether it was a **partial fill**, and whether you **missed
recording a fuel-up** since the last one. As soon as the car, date and odometer are in, the form shows the
distance travelled since the last fuel-up, whatever kind of fill either was. Once the litres are in, it
shows L/100 km of the tank. The expense list shows the same under the amount and the odometer.

- L/100 km is worked out when a fill-up **fills the tank**: the litres put in since the tank was last full
  (partial fills in between are counted in), divided by the distance since then.
- A **partial fill** shows its distance at once, and its litres count towards the next full tank.
- A fuel-up you **missed** still shows its distance, but that tank has no L/100 km (its litres aren't all
  known). The next tank is measured as usual.
- The first full fill-up has nothing to measure from, so L/100 km starts at the second.
- The odometer is needed for any of it: add it to each fill-up.

**From the receipt.** Choose a scan, photo or PDF of a service station's receipt on the Add page and it fills in the
date and time, the fuel category, the station's brand, the amount you paid, the litres and the pump's price per
litre. While it reads, a box under the file says so and counts the seconds, and **Save** waits for it; then the
box lists what it filled in. A scan is read with OCR, usually in a few seconds, and OCR makes mistakes: the litres
and price are only filled in when they multiply out to an amount printed on the receipt, otherwise they're left
blank for you to type. When a receipt prints no total, the amount is the one its card payment lines agree on.
What the rules can't read can be asked of an LLM, if you turn that on: see
[Reading documents with AI](reading-with-ai.md). Check everything before saving. The receipt has no odometer, so enter that yourself. Importing receipts from storage
doesn't record litres: add them by editing.

**Photos.** The invoice box takes a photo as well as a PDF: JPEG, PNG, WebP, or HEIC (what an iPhone saves), chosen
with the button or dropped on the box. On a phone or tablet, **Take a photo** opens the camera. The app turns the
photo upright, cuts away the table around the paper, straightens it, and makes a one-page PDF, so the invoice is saved
in your OneDrive or invoice folder as a PDF, named like any other. The form shows that page before you save. If part
of the invoice is missing or it is turned wrongly, tick **Keep the photo as taken**. The photo itself isn't kept.
A sheet photographed at a slant is squared up. This and the cropping need a darker background than the paper, with all
four corners in the picture and nothing over the edges. A sheet that is already a rectangle, such as a receipt with
crooked torn ends, is only cut out and levelled by its printed lines, never pulled square, so its text isn't tilted. A photo that can't
be uploaded (a dropped connection) says so on the form, so you can choose it again. Receipts from a till other than a pump (a car wash, parking, a tyre or parts shop, a card terminal's
slip) are read the same way: the sale's own date, never an expiry or a next-service date, and the amount paid,
never the subtotal, the GST, the cash handed over or the change. Importing invoices from a storage folder or from
Outlook stays PDF-only: save a photo as a PDF there, or add it on the Add page instead.

**$/L** is optional. Enter the pump's price, before any discount: it's the price the list's
figures and the Fuel dashboard's price chart then show for that fill-up (without it, they show amount ÷ litres).
Leave the litres blank and they're worked out from the amount and the price. After a discount that gives too few
litres, so enter the litres from the receipt instead.

**Location** is optional, on every expense: type a place or an address (*Exampleton, QLD*, or a street address).
[Addresses are suggested](reference.md#address-lookup) as you type; picking one saves its map point. Otherwise, when
you save, it is found on [OpenStreetMap](https://www.openstreetmap.org/copyright) so it can be drawn on a map (the Fuel
dashboard's heat map uses the fill-ups that have one); if it isn't found, the expense is still saved with the place as
typed. When you choose a fuel receipt, the station's address on it is filled in for you. Tesla charging sessions have
their site as the location. Coordinates pasted from a map app are kept as they are. See
[Address lookup](reference.md#address-lookup).

Fuel entered before litres existed keeps counting in the totals; add the litres by editing it. The
[Fuel dashboard](dashboard.md#fuel-dashboard) charts all of this.

<!-- screenshot: fuel-form - The expense form for a fuel fill-up, with the distance since the last fuel-up and L/100 km shown -->

### Payment calculator

When a payment is made of several parts, open **Payment calculator** under the amount field to
work out what it really cost. A $100 gift card bought for $95, plus $42.50 in cash, covers a $142.50
invoice for a true cost of $137.50.

1. Add a part for each payment. Enter its face value, then choose how it cost you: **an amount paid**
   (the $95 you paid for the gift card), **a percentage off** (5% off), or **the full value (cash)**.
2. The calculator shows the invoice total covered, the true cost and the saving. Empty parts are
   ignored. A part that doesn't make sense, such as a discount over 100%, is outlined and stops the
   total until you fix or remove it.
3. Press **Use this amount** to put the true cost in the amount field, then save as usual.

Working is in whole cents and rounds to the nearest cent. The parts are not saved or sent anywhere:
only the amount you use is recorded, and the face value is not kept.

<!-- screenshot: payment-calculator - The Payment calculator open under the amount field, with a discounted gift card and a cash part -->

Choosing the invoice (a PDF or a photo) fills in what can be read from it. With
[OneDrive uploads](onedrive.md) on, the PDF goes into that car's OneDrive folder (choose it, or drop
it onto the invoice box) and the link is filled in for you. Or keep them on your own
server: with an [invoice folder](local-folder.md) mounted (a NAS share, say), the app saves the PDFs
there, per car and category, and shows them itself behind your login. Invoices already in either can be
[imported](importing.md) in bulk.

Starter categories: Initial purchase, Insurance, Registration, Tyres, Service, Charging and Fuel. What a service
covered (filters, fluids, wipers, brakes, a wheel alignment...) is a list of **service items** chosen on each Service
expense, not a category each. Add more categories on the **Categories** page (new ones count as running costs).

Each category and service item has a **For** choice on the Categories page: all cars, cars that plug in (battery
electric and plug-in hybrid), or cars with an engine (petrol or diesel, plug-in hybrid and hybrid). Fuel, and service
items such as oil, oil filter, fuel filter, air filter and timing belt, start as engine only, and Charging as plug-in
only. The Add and Edit form and the import page offer only what suits the car's kind (set on the **Cars** page), and
refuse the rest if it is sent anyway. An expense saved before keeps what it has, and still shows.

## Change history

The **History** page lists every add, edit and delete of an expense or category, newest first: when,
who, and what changed (for an edit, each changed field as old → new; for an add or delete, the whole
row). Filter it by car, by expenses or categories, or by kind of change. It is read-only: if
something was changed or deleted by mistake, enter the old values again. See
[Reference](reference.md#change-history) for how it is recorded.

<!-- screenshot: change-history - The History page, listing an add, an edit and a delete -->

## How it fits together

The expenses live in their own `garagebooks` schema inside the TeslaMate database, so Grafana joins
them to TeslaMate's charging costs and odometer with no second datasource.

```
 browser ──► proxy + forward-auth ──► GarageBooks (Flask/gunicorn) ──► TeslaMate Postgres
                                                                       ▲   schema `garagebooks`
                                     Grafana (TeslaMate datasource) ───┘   + public.* (read-only)
```

The app has no login of its own, so it must sit behind a forward-auth gate: see [Setup](setup.md).

## Notices

This project is an unofficial community tool and is not affiliated with, endorsed by, or supported by the official TeslaMate project. It reads data from a [TeslaMate](https://github.com/teslamate-org/teslamate) database. Not affiliated with Tesla, Inc.

OneDrive is a trademark of Microsoft Corporation and Grafana is a trademark of Grafana Labs. This
project is not affiliated with or endorsed by either. The OneDrive and Grafana logos are fetched at
runtime from [selfh.st/icons](https://selfh.st/icons)
([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)); they are not part of this repository.


## Vendor names

A business that has changed its name over the years is still one vendor. **Settings → Vendor names** lists the names
that are treated as the same: Woolworths Caltex, Caltex Woolworths, EG Ampol, EG Club, EG Australia, EG Group, EG Fuel and Caltex are
**Ampol**; Liberty Oil and Liberty Fuel are **Liberty**; Coles Express, Shell Coles Express, Coles Shell and Reddy Express are **Shell**. Add your own (for a
station's local name, say) with the business it is; a name you add replaces a built-in one for the same name.

- **On the Add page** a fuel receipt's vendor is the business it has become: a receipt headed "EG Club" gives Ampol, and
  a station called "Liberty Exampleton" gives Liberty, because the franchise is what groups your spending. You can still
  change the vendor before saving.
- **On the dashboard** *Fuel by vendor* adds the old names to the business. Expenses you have saved keep the vendor
  they were saved with, so nothing is rewritten.
- A name has to match the whole vendor (capitals and spacing aside), except on a fuel receipt, where it may be inside
  the station's own name. A tyre shop called "Shell Cove Tyres" is left alone.

![The Vendor names page of Settings, with the built-in groups](images/vendor-names.png)
