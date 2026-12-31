# Leases

If a car is paid for through a novated lease, GarageBooks can hold what the provider's package
confirmation says about it. This is the first part of the
[novated lease work on the roadmap](roadmap.md#novated-leases-and-salary-packaging): the later parts
(the FBT year, budgets against what was spent, kilometre pace) read from what you enter here.

!!! note "A record, not tax advice"
    GarageBooks records what your statement says and shows a few sums from it so that a typing mistake
    stands out. It doesn't work out tax, and nothing here replaces your provider or a tax adviser.
    No personal details are stored: no names, employer, payroll or bank numbers, and the form has no
    place for them.

Open **Cars** and choose **Lease** on a car. The page shows that car's current lease laid out the way a
provider's statement reads, in groups, with **Edit** and **Delete** (which asks first). Lease periods that
have ended, or have not started yet, are listed below it, each folded to one line: open one to see it. All figures on this page are invented.

<!-- screenshot: lease-page - A car's lease page: finance, payments, FBT, budgets and registration, with the worked-out figures -->

## What is recorded

Choose **Add a lease period**. The page starts with a **Documents** card, then the boxes below. Copy the
figures from the statement, or let the lease form fill them in. Leave a box empty when the statement
doesn't give it.

<!-- screenshot: lease-form-documents - The Add a lease page: the Documents card with the lease form and agreement PDFs, above the lease boxes -->

### Documents

- **Lease form PDF**: the provider's lease form or package confirmation. Choose it first, from the
  computer, by dropping it on the box, or from the car's OneDrive or invoice folder. The boxes are then
  filled in from it: provider, start, end, term, pay frequency, the pre-tax payment per pay, the FBT base
  value, whether the electric car exemption applies, the estimated km per year, and the yearly budgets when
  [budgets are turned on](#lease-budgets). Only the lease's own figures are read. Names, employer,
  payroll, bank and registration details are never read or stored. Check every box before saving.
- **Lease agreement PDF**: kept with the lease for reference. Nothing is read from it.

Chosen PDFs are saved in a **Lease** subfolder of the car's folder when the lease is saved, and linked from
the lease page. If no folder is chosen for the car, the lease still saves and says the PDF wasn't kept;
the lease form can still be read to fill in the boxes.

### The boxes

| Group | What you enter |
|---|---|
| Finance | Whether it is an associate lease, the salary packaging provider, the financier, start and end dates, the refinance date if there was one, the term in months, the car's cost (or financed amount), and the residual (balloon) as an amount or a percentage of the cost. For an associate lease, tick **First lease of this car** and depreciation starts from the FBT base value (up to the ATO's car limit); a renewal leaves it unticked and carries on from where the car's last lease ended. If the earlier lease isn't entered here, a renewal can give the car's **opening value for depreciation** instead. The car's cost is never used, and an associate lease doesn't keep one: **Car's cost or financed amount** is for working out a residual, so it is asked for other leases only. The figures from your MyTax Depreciation table (entered on the FBT year report) check each year and replace the calculated figure. The one-off setup fee and the day it was paid (blank: the lease start), if the lease had one: it is read from the lease form when the form states it, so check it. It is not paid through the provider, so no tax is saved on it, but an associate deducts it, and it is a cost in the yearly savings. |
| Payments | How often it is paid (weekly, fortnightly or monthly), the pre-tax and post-tax parts of each payment, and the provider's admin fee for each pay. The admin fee is one fee for the whole package: enter the full amount on each lease, and where two leases are active on the same pay it is counted once, shared between them. |
| Fringe benefits tax | The FBT base value, the valuation method (statutory formula or operating cost), the statutory percentage (20 unless your statement says otherwise), whether the car is exempt as an eligible electric car, the tax treatment (for example the employee contribution method) and the provider's estimated km per year. |
| Yearly budgets | Only when [budgets are turned on](#lease-budgets). The yearly budget for each running cost: lease payments, fuel or charging, insurance, registration and CTP, maintenance, tyres and other running costs. They take effect from the lease's start date. |
| Registration | When registration expires, and whether the provider renews it. |

The lease end is filled in from the start date and the term: the day before the same date that many
months on. Leave the term empty and it is worked out from the two dates.

Enter the residual as either an amount or a percentage: with the car's cost, the other is worked out.
If you enter both, they must agree.

**Associate lease.** Tick this for a car you own outright and lease to your employer through an associate.
There is no financier, so that box is not needed, and the residual (balloon) boxes and the ATO
minimum-residual check go away.

A car can have more than one lease period over time: a lease that is renewed every two years, say, or
one that is refinanced with a new one starting from that date. Add each period as its own lease, with its
own lease form and lease agreement. Their dates may not overlap, so a car has at most one current lease. Two cars in
the same package each get their own lease. Packaging is recorded per car.

## Figures worked out for you

These are shown on the lease page, read-only, from what you entered:

- **GST on the post-tax payment**: one eleventh of the post-tax part. The provider takes it from pre-tax salary, on
  top of the post-tax payment itself.
- **Total per pay**: what leaves a pay: the pre-tax part, that GST, the post-tax part and the admin fee together.
- **Pays per year**: 52 for weekly, 26 for fortnightly and 12 for monthly, and **yearly payments**,
  the total per pay times that.
- **Post-tax payment that cancels FBT** (under Fringe benefits tax): the statutory formula's taxable value (the FBT
  base value times the statutory percentage) as a post-tax payment for a full year and for one pay, beside what this
  lease pays. An eligible electric car shows nil. The operating cost method isn't worked out. Below it is the GST
  on that payment (one eleventh), which is taken from pre-tax salary on top of it.
- **Total of budgets** (when budgets are on): the running-cost pools' yearly budgets added together. The lease
  payment isn't a pool: the lease sets it and it doesn't change.
- **Residual** (not for an associate lease) as an amount and a percentage, held against the ATO's minimum for the term (65.625%,
  56.25%, 46.875%, 37.5% and 28.125% for 1 to 5 years, as on
  [Novated lease calculations](lease-calculations.md)). A residual below the minimum is flagged. The
  comparison is shown for terms of whole years only.
- **Days remaining** until the lease ends (or how long ago it ended).

## The FBT year

Fringe benefits tax is counted over its own year, **1 April to 31 March** (the income tax year is 1 July
to 30 June). You never pick a year: each expense's date, in the app's time zone, decides the FBT year it
falls in, and its income tax year too. A year is named by the year it starts in, so 1 April 2025 to
31 March 2026 is **FBT 2025–26**.

Choose **Costs, taxable value and contributions by FBT year** on a car's lease page. It opens the current
FBT year, with links to the previous and next years that have a lease or an expense. It shows:

- **Days held**: the days the car was held under a lease in that year, out of the days in it (365, or 366
  when the year holds 29 February). Both the first and last day count. A lease that starts or ends part-way
  counts only its part of the year, and a refinanced car with two leases in one year adds each lease's days.
- **Taxable value** under the statutory formula: the lease's FBT base value × its statutory percentage ×
  days held ÷ days in the FBT year. The base value and percentage are the ones entered on the lease, never
  fixed in the app. It is rounded to the cent once, at the end. It is nil for an exempt electric car. For
  the operating cost method the page says the statutory figure doesn't apply and that GarageBooks doesn't
  work that method out: use the figure on your provider's statement.
- **Contribution required**: the post-tax contribution that brings FBT to nil under the employee
  contribution method equals the taxable value (nil for an exempt electric car). Against it, the
  contributions **made so far**, **expected by the end of the year**, and the **shortfall or excess**.
  They are the lease's post-tax payment times the pays in the part of the year the car was held. The app
  counts pay dates from the lease's start date, stepping by its pay frequency (weekly, fortnightly, or the
  same day each month), so your provider's own pay dates may differ a little.
- **Running costs by pool** (with budgets on; with them off, **Running costs** lists the year's expenses by
  category instead): the year's expenses grouped by their category's budget pool. A category in no
  pool has its own **Not in a pool** line, so nothing is hidden. Purchases are left out and listed apart.
  For a car TeslaMate tracks, TeslaMate's charging cost for the year is added to **Fuel or charging**. If
  TeslaMate can't be read, that pool and the total say *unavailable* with the reason instead of a smaller
  figure.
- Each pool's **yearly budget** in force, pro-rated by the days held, for reference. This release doesn't track
  what each pool has paid out.

- **After tax**: the year's running costs on the invoices and what they cost after tax (TeslaMate's charging
  counted as paid personally), and the year's after-tax cost of running the car. The breakdown by pool or
  category, and every year side by side, are on the [dashboard](dashboard.md#cost-after-tax). For an electric or
  plug-in hybrid car claiming that year in cents per km it adds the
  [reimbursement](#cost-after-tax): the km driven, the ATO's rate used, the reimbursement and the tax saved on it.
  With no tax bracket chosen under Settings → Tax it says so and shows no after-tax figure.

- **Associate lease, for the household** (an associate lease only): for the income years the FBT year runs
  across, the payments the associate receives, their depreciation, their extra tax (net of the small business
  income tax offset), the tax you save on the pre-tax payments, and what the lease costs or saves the household.
  It needs the associate's tax bracket under Settings → Tax and the car's value (the lease form's **Value for
  depreciation**, or its cost). The arithmetic is on
  [Novated lease calculations](lease-calculations.md#in-garagebooks-an-associate-lease-after-tax).
  The table also shows the provider's fee and the GST on the post-tax contribution (taken from pre-tax salary) and
  your setup fee (see Setup fees below). Under **Depreciation from your tax return** enter the figure your tax return (MyTax)
  shows for an income year: it replaces the calculated one and the next year starts from the value less it
  (blank goes back to the calculation).

With a claims connector set up, the lease page also links to **Check against the provider's deductions**. It asks the
provider for the salary it really took and shows the latest pay beside the lease form (the post-tax contribution,
the GST on it, the pre-tax lease payment and the admin fee, with any difference), the totals by income year, and
**lease form and real figures**: each income year's figures from the lease form alone beside those using what was taken.

What was taken is kept (by each claims sync and by this page), and the yearly figures on the FBT year report and the
dashboard use it for the pays it covers, with the lease form for the pays before and after. The lease form itself is
never changed: if a per-pay figure differs, correct the form so that the pays still to come are right.

These are the statement's figures worked through the published formula. They are not tax advice, and no
personal details are stored.

<!-- screenshot: fbt-report - The FBT year report for a car: days held, taxable value, contributions and running costs by pool -->
<!-- screenshot: fbt-associate - The Associate lease part of the FBT year report: depreciation, the associate's extra tax and the household figure -->

## Setup fees

<!-- screenshot: setup-fees-page - The Setup fees page: the form for a fee, its invoice and the leases it covers -->

The one-off fee the financier charges when an associate lease is set up is **your** cost and deduction, not the
associate's, and one invoice can cover several cars. Open **Setup fees** from the lease page: enter the date, the
amount, the leases it covers and, if you like, upload the invoice (it is saved in the Lease folder of the first car
with storage). The leases are guessed from the date (those beginning within 60 days of it, else those active on it) and
you can change them. An invoice for a setup, establishment or documentation fee found by the OneDrive, Outlook or
folder import is offered as a setup fee, never as an expense, with the same guess: check the leases ticked, then
confirm. Each lease takes an equal share, counted in the income year of the fee's date. No tax is saved through the
provider; the saving shown is the fee times your tax rate.

The provider's admin fee is one fee for the whole package: it covers every active lease in it, is counted once per pay
and is shared between them.

## Cost after tax

A packaged expense costs less than its invoice: the GST is claimed back and the rest comes from pre-tax
salary. GarageBooks can show both figures, from two things you enter once. Nothing here is tax advice, and it
never asks for a salary.

1. Under **Settings → Tax**, the **Cost after tax** table has one row per income year (1 July to 30 June). For each,
   choose the **tax bracket** your taxable income falls in (as the ATO lists them, such as
   `$45,001 – $135,000 (30%)`) and your **Medicare levy** status (*Not exempt*, *Half exempt* or *Exempt*). An
   expense's rate is its income year's bracket plus the levy (2%, 1% or nothing). A year left on *Same as the year
   before* uses the latest earlier year's choice, and the table says which. Once a car has an associate lease,
   the table also asks for the **Associate's** bracket and levy status in the same way. With no year chosen no after-tax
   figure is shown anywhere: the pages say so and link to Settings → Tax. Only the bracket is kept, never a salary.
2. On the **Categories** page, tick **GST only partly applies** for a category where only part of an invoice carries
   GST. Registration starts ticked (its CTP insurance part has GST, the rest has none). For such a category the GST isn't
   assumed to be 1/11: enter the GST the invoice states on the expense (the form and the expense list remind you), and
   with none entered no GST is counted. Anything else is taken to carry GST at 1/11 of the invoice.

Then, for a car with a lease:

- Every expense dated within a lease is treated as paid from the package (the GST claimed back, the rest from
  pre-tax salary), whatever its category, except a purchase. There is no choice to make on the form. An expense
  that was given *Paid from* a choice before keeps showing it on its Edit page, so it can be set back to *Automatic*.
  The lease's budgets are only a record: they don't change what an expense costs after tax.
- The expense list shows a packaged expense's cost after tax in small type beside its amount, and an
  after-tax total beside the invoice total. A car with no lease, or no tax bracket chosen, shows nothing extra.
- The FBT year report has an **After tax** part, and the dashboard has two panels below the others (see
  [the dashboard](dashboard.md#cost-after-tax)).

For a battery electric or plug-in hybrid car, the FBT year report has **Home charging in this FBT year**: choose
whether that year is claimed at **actual costs** or in **cents per km** (the ATO's rate, where your provider offers
it). A year with no choice follows the year before; until you choose it is actual costs. For a cents-per-km year the
report shows the reimbursement (the km driven in the days held, times the rate) and the tax saved on it. The ATO's
rates by FBT year are listed under **Settings → Tax**, with where each came from and when it was last checked: the
`ato_rates` [scheduled job](scheduled-jobs.md) reads them from the ATO each week, so there is nothing to type. The
distance needs the odometer, so with no reading it says *not known* rather than counting it as nothing.

Cents per km means home charging is **claimed per kilometre**, with [odometer declarations](odometer-declarations.md):
that car's charging expenses on the lease's days in that year are not offered for claiming and count as paid
personally (see [the calculations](lease-calculations.md)). A plug-in hybrid's petrol is claimed as usual, and only
its electric kilometres are reimbursed: enter its petrol use in hybrid mode on the same page.

The formulas, their simplifications and a worked example are on
[Novated lease calculations](lease-calculations.md#cost-after-tax-l5).

<!-- screenshot: settings-after-tax - The Settings page: the tax bracket and Medicare levy for each income year, and the ATO's cents-per-km rates by FBT year -->
<!-- screenshot: list-after-tax - The expense list, with a packaged expense's cost after tax beside its amount and the after-tax total -->
<!-- screenshot: fbt-after-tax - The After tax part of the FBT year report, with the home charging reimbursement -->

## Kilometre pace

When a lease has an **Estimated km per year**, the FBT year report has a **Kilometre pace** section for each lease
held in the year shown, and the car's lease page has a short version for the current FBT year. When a lease ends
part-way through an FBT year and the next one starts, the report shows each lease's part and then **the FBT year in
total**: both parts added up, so the year expects the whole year's distance. The lease page's short version counts
the whole FBT year too, and says so (*both leases held in it*); with one lease that started during the year, it says
the figures run from the lease's start. They work out:

- the **odometer at the start** (1 April, or the lease's start if later) and the **km expected by the end**
  (31 March, or the lease's end if earlier): the estimate × days held ÷ days in the FBT year;
- the **odometer needed at the end** (the start reading plus the km expected) and the **km per day needed** for
  the whole period;
- what a provider's statement can't show: the **km driven so far**, the **km per day actually driven**, how far
  the car is **ahead of or behind** the pro-rata pace today, and the **km per day needed from today** to land on
  the estimate.

A year that is over counts the whole period, to its end date. A year that hasn't started shows only what is
expected. The odometer is TeslaMate's where it is available, otherwise your latest reading (an expense's odometer
counts) on or before the moment: the start of the first day held, and now (or the end of the last day held).
A figure that needs an odometer that isn't known says **not known**, with the reason (TeslaMate's figures are
held back, or no reading is on or before that date), never 0. A lease with no estimate says so, with a link to
edit it. The same figures are on the dashboard's [Kilometre pace](dashboard.md#kilometre-pace) panel. See
[Lease calculations](lease-calculations.md#kilometre-pace-l4) for the arithmetic.

<!-- screenshot: km-pace - The Kilometre pace section of the FBT year report -->
<!-- screenshot: km-pace-two-leases - The Kilometre pace section of an FBT year with two leases: each lease, then the FBT year in total -->

## Lease budgets

Budgets are optional and off by default. They suit a salary-packaged car whose provider sets a yearly
budget for each running cost. Turn on **Track lease budgets** in **Settings** to add the yearly budgets to a
car's lease, a budget pool to each category, and the budgets to the FBT year report. While it is off, the
lease pages, the Categories page and the FBT year report leave budgets out, and the FBT report lists
running costs by category. Budgets already entered are kept, and come back when you turn it on.

The provider changes budgets during a lease. With a [claims connector](claims-connector.md) that offers them, each
claims sync brings the current lease's budgets up to date: a changed budget is added from the day it is seen, so
earlier figures stay as they were. A pool with no budget yet takes it from the start of the provider's budget year
(or the lease, if later). The lease page shows the budgets in force today and when they last changed. The lease's
edit form still holds what was entered when it began. Without a connector, budgets are only what you enter.

## Categories and budget pools

With budgets on, each category belongs to at most one of the provider's budget pools, so a later release can set what
you spend against what was budgeted. The standard categories start with sensible pools (Insurance to
insurance, Registration to registration and CTP, the tyre categories to tyres, the filters to
maintenance, Charging and Fuel to fuel or charging, Initial purchase to none). Change a category's pool
on the **Categories** page (shown only while budgets are on); your choice is kept when the app is upgraded.

<!-- screenshot: category-pools - The Categories page, with the lease budget pool beside each category -->

## Claiming an expense

**New expenses are offered for claiming.** After you add an expense, or import invoices, the list opens with
**Ready to claim** and a link to each expense (or, for more than three, a link to the Claims page filtered to those
ready) that can be claimed. The link only opens the Claim page: nothing is sent to the provider until you press
**Submit claim** there. An expense that can't be claimed (no pool, a refund, no lease for its date) isn't mentioned.
An invoice accepted from a [notification](notifications.md) has no screen to offer on, so it gets the **Expense ready
to claim** notice instead, once the provider's history has been looked at.

Running costs that the provider reimburses (fuel or charging, tyres, maintenance, insurance,
registration and other costs, but not the lease payments themselves) are claimed back from the
provider. If you run a [claims connector](claims-connector.md) for your provider, GarageBooks can send
the claim for you: an expense with a **Claim** link beside it, because it is in one of those pools,
is more than $0, falls inside a lease of the car and has not been claimed yet.

1. Choose **Claim** (on the list, the **Claims** page or the expense's Edit page). The page asks the
   connector what it would claim and shows the provider's own summary, the amount, the GST and the
   amount without GST. This can take up to a minute. The GST and the period stored on the expense are
   filled in for you.
2. If the provider needs more, such as a description or the dates of an insurance policy, the page
   shows those boxes with the provider's own labels. Fill them in and choose **Check again**. You can
   also type the GST included in the amount, or leave it empty and let the provider work it out.
3. If the provider has signed you out, the page offers **Sign in**, and a box for the code it sends you. Choose
   whether the code comes by **SMS** or **Email**. For email, give a word to look for in the sender or subject
   (`smart` if left empty); with the [mailbox](mailbox.md) connected, the code is read from its Inbox and sent
   for you, and otherwise you type it. If it isn't connected, the **Connect your mailbox** link beside the box opens its setup in a
   new tab. When you come back, the page notices that it is connected; there is no need to reload.
4. A warning, such as one saying the invoice was already claimed, is shown in red and **Submit claim**
   is withheld. Otherwise choose **Submit claim**. This sends a real claim to the provider.
5. You return to the list with a message giving the provider's reference. The expense now shows a small
   badge with that reference and its status, and its Edit page shows the details.

The invoice sent is the PDF kept in the car's folder on the server. An expense whose invoice is only a
link (OneDrive, say) has to have the file attached first: Edit it and choose the PDF. The file can't be
larger than 10 MB.

<!-- screenshot: claim-page - The Claim page: what will be claimed, the amounts and the Submit claim button -->

<!-- screenshot: claims-page - The Claims page: the provider status, the expense list with where each expense stands on claiming, and the provider history lined up with them -->

**Claims** in the header is the ledger. At the top it says whether the provider is signed in (with **Sign in**
when it isn't) and when its history was last synced. Below is the expense list of the **All** page, less what was
never claimed and can't be (its category has no claimable pool, it is a refund or costs nothing, no lease covers its
date, or charging under a per-kilometre lease), with the
same filters (category, car, dates, sort) and a **Claims** filter, and an extra **Claim** column saying where each
expense stands: claimed (with its reference, status, approved amount and paid date, and whether the provider has
**reimbursed it in full**, part paid it, or is still to pay) or ready to claim. **Provider history** is what the
provider's own transaction list says, with the expense each payment belongs to (through its claim, so part
payments work), or **No matching expense**. The one exception is a car's per-kilometre charging
reimbursement, which has no expense. **Sync provider history** fetches the claims and transactions through the
connector and keeps a copy in the database. The provider's site is slow, so it runs in the background (the page shows
it and updates itself), and after the first sync it only fetches what is new (**Full resync** goes back to your first
expense). **Refresh claim statuses** asks the provider about each claim that
isn't yet marked paid. A claimed expense can't be deleted by mistake: remove its claim record first (Edit, then
**Remove claim record**), which doesn't cancel the claim at the provider.

### Asking the provider to pay a registration

Some providers will pay a registration for you instead of paying you back. Claiming a **Registration** expense asks
**Who pays this registration?**:

- **Ask the provider to pay it** sends a renewal request: the unpaid renewal notice, its card payment reference,
  BPAY biller code and BPAY reference, the GST on the CTP insurance, and anything else the provider asks for, such
  as a driver licence number. The references and GST start filled in from the expense; check them against the
  notice. Read the provider's declaration, tick **I accept the declaration above**, then choose **Send renewal
  request**. The licence number is sent each time and never saved.
- **Claim it back (I have paid it)** is the ordinary claim, for a registration you have already paid.

The lease's **The provider renews it** tick (Registration, on the lease's form) chooses which one the page starts on.
After a request the expense shows **Renewal requested**. When the provider's history shows its payment (about the
same amount, within 90 days of the expense's date), a sync matches it to the expense. Whether the registration gets
paid is up to the provider: check before it is due. This needs a connector that has the
[renewal calls](claims-connector.md#registration-renewal-requests).

<!-- screenshot: claim-renewal - The Claim page for a registration: who pays it, the notice's figures, the declaration and the Send renewal request button -->

## Reminders for registration and the end of the lease

The registration date and the lease's end date become [reminders](reminders.md#registration-and-lease-end)
by themselves. Change a date here and the reminder follows; delete the lease and they go.

## Upgrading

The app adds its lease tables and the new column on categories itself when it starts. If you use the
restricted database role (`SKIP_MIGRATE=1`), run `scripts/provision-db.sh` again first: this release also adds the
`garagebooks.fbt_year(date)` function, which the dashboard and the app share, and the cost-after-tax columns, the
`garagebooks.ev_charging_rate` table and the `garagebooks.expense_after_tax(tz)` function. The tax rate by income
year adds the `garagebooks.tax_bracket` and `garagebooks.tax_choice` tables and the `income_year`,
`tax_table_year`, `tax_position` and `marginal_rate` functions. A marginal rate entered in an earlier release
becomes, for every income year up to the current one, the bracket whose rate plus the 2% levy is nearest it
(30% for 32, say): check the table under Settings → Tax after upgrading.
