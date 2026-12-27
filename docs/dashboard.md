# What the dashboard counts

The **Cost of Ownership** dashboard sits in Grafana's **GarageBooks** folder (see step 6 of
[Setup](setup.md)). Its links go to the app (**Add / edit expenses**), to the other GarageBooks
dashboards (the [Fuel dashboard](#fuel-dashboard), once there is one) and back to TeslaMate's own dashboards.

It shows only what belongs to the chosen **Car**. The energy tile is named for what the car uses (*Charging*,
*Fuel*, or *Charging and fuel* for a plug-in hybrid), and the **Category** box lists only the categories
that car can have: charging isn't offered for a petrol car, nor fuel for an electric one (unless it has
expenses in that category).

![The Cost of Ownership dashboard in Grafana, with headline figures, the category pie, monthly bars, the cumulative chart and the expense table](images/dashboard.png)

## The figures

All of them come from the `garagebooks.ownership` view (`garagebooks/schema.sql`), one row per car:

| Figure | Definition |
|---|---|
| Total cost | purchase + running expenses + charging, less the sale price once the car is sold (see [Selling a car](#selling-a-car)) |
| Charging | TeslaMate's `charging_processes.cost` for a car it tracks, plus expenses in a charging or fuel category (**Charging**, **Fuel**) |
| Distance | latest odometer (for a sold car, the highest known on or before the sale date) − odometer on the purchase expense (else the lowest odometer known). The odometer is TeslaMate's, or the odometer on an expense (or the final odometer of a sold car) |
| Cost per km — all-in | total cost ÷ distance |
| Cost per km — running | (running + charging) ÷ distance, excludes the purchase price |
| Per day and per month | running (or total) cost, or distance, ÷ the time since purchase, or until the sale date for a sold car (at least one day, or one month) |

With no TeslaMate, the dashboard is written without TeslaMate's parts and counts what you entered.
When TeslaMate is there but its figures are held back (an untested version, or tables that can't be
read), a note at the top gives the reason, and the totals that need TeslaMate say *unavailable* for a
car it tracks instead of showing a figure with the charging missing. See
[Without TeslaMate](reference.md#without-teslamate).

The headline panels are all-time. The charts, pie and table follow the dashboard's time range, which
starts at your earliest data. Grafana has no "all time", so the app works the start out each time it
starts; a back-dated expense older than that needs the range widened by hand.

## Fuel dashboard

A second dashboard, **Fuel**, sits beside it in the **GarageBooks** folder, modelled on TeslaMate's Charges
dashboard. The app writes it once a car runs on fuel (anything but a battery electric car) or has a fill-up
recorded, and the Cost of Ownership dashboard links to it from then. Its **Car** box lists those cars. It
follows the dashboard's time range, and reads the `garagebooks.fuel_fill` view (one row per fill-up with
litres, see `garagebooks/schema.sql`), so the figures are the ones the app shows. It needs no TeslaMate.

| Panel | What it shows |
|---|---|
| Fuel cost, Litres, Fill-ups | what fuel cost, the litres put in and how many fill-ups, in the time range |
| Average price per litre | money spent ÷ litres (so after any discounts) |
| Average L/100 km, Best, Worst, Last | over the **measured tanks**: those that fill the tank, measured from the last full one, with no missed fuel-up. The average is all the litres ÷ all the distance, so a short tank counts for less |
| Distance measured, Fuel cost per 100 km | the distance those tanks covered, and what they cost per 100 km |
| L/100 km per fill-up, Average L/100 km per week, month or year | economy over time |
| Price per litre, Fuel cost and Litres per week, month or year | each fill-up's pump price where you entered it, else amount ÷ litres; and what you spent and filled |
| Distance between fill-ups | the distance since the previous fuel-up, partial or not |
| Fuel by vendor | a pie of each vendor's share of the fuel cost in the time range; fill-ups with no vendor are "Unknown", and a business's old names are added to it (see [Vendor names](index.md#vendor-names)) |
| Fill-ups | each one with its vendor, fuel type, litres, price, odometer, distance, L/100 km, and whether it was partial or a fuel-up was missed, with an **Open expense** link to the expense in GarageBooks |
| Where fuel was bought | a heat map, like TeslaMate's charging heat map, of the fill-ups with a [location](index.md#fuel) (read from the receipt, or entered), weighted by litres, with a dot for each. The map tiles come from Grafana's default basemap, which your browser fetches |

The **Cost shown** choice at the top of the dashboard (beside Car and Period) switches Fuel cost, Fuel cost per week, month or
year, Fuel by vendor and the table's Amount between **Invoice** (what the invoices say, the default) and **After tax**: for a car
paid from pre-tax salary, the GST claimed back and the rest from pre-tax pay, at the rate set under Settings. An expense with no tax
rate set is counted at its invoice amount. For a car that isn't paid that way the two are the same.

<!-- screenshot: dashboard-fuel - The Fuel dashboard in Grafana, with the stats, L/100 km per fill-up and the fill-ups table -->

## Selling a car

Record the sale on the Cars page (see [Cars](index.md#selling-a-car)). For a sold car:

- **Total cost**, **TCO per month**, **TCO per day** and **Cost per km, all-in** are net of the sale
  price: purchase + running + charging − sale price. The sale price comes off only while a purchase
  category is ticked in the **Category** box, because it is what you got back of the purchase price.
  Running-only figures are not affected.
- **Time owned** and every per-day and per-month figure divide by the time from purchase to the sale
  date, not to today, so they stop growing once the car has gone.
- **Distance** stops at the sale: the highest odometer known on or before the sale date, whether
  TeslaMate's, the odometer on an expense, or the final odometer you entered with the sale. A reading or drive after the sale is ignored.
- The **Sold** tile reads *Sold 12 Mar 2026 · $31,000*. It is on the dashboard only once a car has been sold. The
  **Car** box adds *(sold)* after the car's name.
- Charging or expenses dated after the sale still count: they are real costs.

<!-- screenshot: dashboard-sold - The dashboard for a sold car, with the Sold tile and (sold) in the Car box -->

## Running costs per FBT year

Below the cumulative chart, bars show running costs for each FBT year (1 April to 31 March), labelled like
**FBT 2025–26** and stacked by category, with charging from TeslaMate included where there is a TeslaMate.
The year comes from each expense's date in the dashboard's time zone, so nothing is picked and it follows
the time range: a year cut off by the range shows only the part inside it. The purchase price is left
out. The same rule is in the database as `garagebooks.fbt_year(date)` (the year a date's FBT year starts
in), for queries of your own. The per-car report is described under [Leases](leases.md#the-fbt-year).

<!-- screenshot: dashboard-fbt - The Running costs per FBT year panel on the dashboard -->

## Cost after tax

A row of panels below the others shows what the running costs come to after tax, beside the invoices.
They are on the dashboard only once a **tax bracket** is chosen for some income year in Settings and some car has a lease;
saving either rewrites the dashboard, so they appear and go by themselves. An expense paid from the package
has its GST claimed back and the rest comes from pre-tax salary; one paid personally costs its invoice. The
rules, the simplifications and a worked example are on
[Novated lease calculations](lease-calculations.md#cost-after-tax-l5). It is not tax advice.

- **Running costs after tax** gives, for the selected car, the running and charging costs on the invoices and
  what they cost after tax, all-time and following the **Category** box. TeslaMate's charging, where there is a
  TeslaMate, counts as paid personally. It shows a dash while a packaged expense can't be worked out.
- **After tax by FBT year** lists each FBT year with the same two figures and the difference. It ignores the
  time range, so the years are whole.
- **After tax by category and FBT year** breaks each FBT year down by category: the invoices, what they cost
  after tax and how many were paid from the package. (The FBT year report in GarageBooks shows only the year's
  totals and the home charging reimbursement, and points here for the breakdown.)

For a lease claimed by the kilometre, the after-tax panels and the yearly savings take in the tax saved on the home
charging reimbursement (and show nothing where the odometer isn't known). The existing total cost of ownership figures
are unchanged: these panels sit beside them.

<!-- screenshot: dashboard-after-tax - The Running costs after tax and After tax by FBT year panels -->

## After-tax cost of ownership

A row below the cost-after-tax panels puts the whole after-tax cost of a car together, by **income year**
(1 July to 30 June, the year tax is worked out in), with the same rule for when it is shown:

- **After-tax cost by income year**: stacked bars of the running costs after tax and what the lease costs the
  household after tax. For a lease through a financier that is the payments less the tax you save on them. For
  an [associate lease](lease-calculations.md#in-garagebooks-an-associate-lease-after-tax) the payments stay in
  the household, so it is the associate's extra tax (on the payments less depreciation, net of the small
  business income tax offset) less the tax you save. Below zero is a saving.
- **Savings and costs by income year**: where a lease's yearly cost comes from. Above zero: the pre-tax payments,
  the post-tax contribution (set by the car's value, so it is shown here and is never an expense), the provider's
  fee, the GST on the contribution, your one-off setup fee (your own deduction, shared between the leases it covers) and, for an associate lease, the
  associate's extra tax. Below zero: the payments the associate receives and the tax you save. They add up to the household cost.
  The depreciation is the calculated figure unless you entered the one from your tax return on the FBT year report.
- **Household cost after tax**: the same, all years together, with the lease payments and your tax saved.
- **Lease after tax by income year**: per year, the payments, your tax saved, the associate's depreciation and
  extra tax, and the household figure.

A figure that needs a bracket not chosen (yours or the associate's) is left blank, never 0. The purchase is left
out. The panels read `garagebooks.after_tax_by_income_year(tz)`, built on `expense_after_tax()` and
`lease_income_year()`, the same definitions the app uses.

<!-- screenshot: dashboard-after-tax-tco - The After-tax cost of ownership row: cost by income year, the household total and the lease table -->

## Reminders

The **Reminders** table, above the expenses, lists what is open for the selected car, most urgent
first: the title, due date and due odometer reading, **Days left**, **Km left** and **Status**
(Overdue, Due soon, Upcoming, Odometer unknown, or Provider renews for a registration the lease provider
looks after, or Next lease loaded for a lease end whose next lease is already entered). The rules are the same as in the app: see [Reminders](reminders.md#what-the-statuses-mean).
It needs no TeslaMate table, so it is there with or without TeslaMate. The odometer it counts from is the
car's latest known one (the same as **Distance** above). With none known, a reminder due by odometer says
*Odometer unknown* and its **Km left** is empty. A reminder due today or later is *Due soon* inside its lead time; the days
left count from today in the dashboard's time zone. It shows open reminders only, whatever the time range,
and includes the registration and lease end from the car's [lease](leases.md).

## Kilometre pace

The **Kilometre pace** table, at the bottom of the dashboard, shows the selected car's current FBT year against
its estimated km per year. When a lease ends during the year and the next one starts, both leases are added up, each
with its own days and estimate (see [Lease calculations](lease-calculations.md#kilometre-pace-l4)). The figures are: **Expected km** (pro rata for the days held), **Odometer at start** and
**Odometer needed at end**, **Km per day needed**, **Driven so far**, **Km per day driven**, **Ahead (+) or behind (-)** the
pro-rata pace and **Km per day needed from today**. They are the same figures as the
[FBT year report](leases.md#kilometre-pace) works out. The table is empty when no lease held in the current FBT year has an estimate, and
the panel is left out of the dashboard altogether until a lease has an estimate. A figure that needs an odometer that isn't
known is empty, not 0.

The odometer comes from the database function `garagebooks.odometer_at(car, moment)`: TeslaMate's last position at or before
the moment for a car it tracks, else your latest reading or an expense's odometer. The panel reads none of TeslaMate's tables itself, so it
works with TeslaMate present, absent or held back (when its figures are held back, only the readings you entered are used).

<!-- screenshot: dashboard-km-pace - The Kilometre pace panel on the dashboard -->

## Service items in your own panels

The items chosen on Service expenses are in the `garagebooks.expense_service` view: one row per expense and item,
with `expense_id`, `car_id`, `occurred_at`, `amount`, `vendor`, `odometer_km`, `item_id` and `item`. A table panel
such as `SELECT occurred_at, item, vendor FROM garagebooks.expense_service ORDER BY occurred_at DESC` lists
when each item was last done. The shipped dashboard doesn't use it yet.

## Rebates and refunds

A rebate or refund (a state EV rebate, an insurance refund for ending a policy early) is an expense
with a negative amount, such as `-3000`. It lowers the category's total and everything built on it,
so the cost figures are net of what you got back. The pie can't show a negative slice, so a category
whose total ends up below zero is left out of it.

## The boxes at the top

- **Car** picks the car.
- **Category** limits the headline cost figures (totals, per km, per day, per month) to the categories
  you pick. Charging counts as a category of its own. Distance and **Time owned** (shown as years and
  months) are not affected, and neither are the charts, pie and table.
- **Period** groups the running-cost bars and the cumulative chart by week, month or year.

## Colours and number formats

Charging and each starter category keep the same fixed, clearly different colour in the pie and the
bars (a colour-blind-safe set). Categories you add yourself take Grafana's default colours; to pin
one, add a colour override for that series name in the panel.

Currency is in dollars and distance in km. Digits are grouped, and the decimal mark chosen, by the
browser's language, so `$1,362.00` for English (Australia) and `$1.362,00` for German. Decimals are
fixed, so $1.30 a day keeps its zero.

## Trips and tolls

Tolls are running costs, so they are already in the main dashboard's totals, charts by category and cost per km. Once a
toll is saved, a second dashboard, **Trips and tolls**, appears beside it (under **GarageBooks dashboards**). It shows
the toll cost, number of tolls, distance driven and toll cost per 100 km; a map of the route TeslaMate recorded with a
marker where each toll was charged; the days with tolls; the cost by road; and every toll. It opens on the last 30 days.

Without TeslaMate, or for a car it doesn't track, there is no route or distance. A toll has a marker only if its place is
known (see [Importing tolls from Linkt](importing.md#importing-tolls-from-linkt)). The dashboard is GarageBooks' own: it
sits alongside TeslaMate's trip dashboard and doesn't change it.

<!-- screenshot: trips-dashboard - The Trips and tolls dashboard: the route with a marker at each toll -->
