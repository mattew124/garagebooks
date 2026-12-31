# Odometer declarations

Some salary packaging providers ask for a signed odometer declaration every few weeks: their own PDF form, with the
reading at the start and end of the period. GarageBooks fills the form in, signs it, keeps a copy in OneDrive and
emails it. They are how home charging **claimed per kilometre** is claimed. It is off until you set it up, under
**Settings → Claims**; preview, sending now and the history are on the **Claims** page.

<!-- screenshot: claim-settings - Settings, Claims: the sync, the declaration form and what fills each field -->

## What you need

* **A battery electric or plug-in hybrid car whose home charging is claimed in [cents per km](#actual-costs-or-cents-per-km)**
  for the FBT year, on a lease. Declarations can't be turned on without one, and only the days claimed that way are
  declared.
* **The provider's PDF form**, with form fields (an *AcroForm*), up to 2 MB: fetched by the
  [claims connector](claims-connector.md#post-v1form-optional) from the address you give, or uploaded.
* **A car whose odometer GarageBooks knows**: from [TeslaMate](reference.md#teslamate-version), or from readings you
  enter. A reading entered by hand counts only if it is newer than the last declaration: an old one says nothing
  about the distance since.
* **Where to start from**: the last form in the car's [declarations folder](#each-cars-folder), or, when there is
  none, the date and odometer of the last declaration you made yourself. Without either nothing is sent: GarageBooks
  never invents a starting point.
* For email, a [Microsoft app registration](microsoft-account.md), and for signing and the sign-ins,
  `GARAGEBOOKS_ENCRYPTION_KEY` (see [Turning it on](onedrive.md#turning-it-on)).

## Actual costs or cents per km

How a car's home charging is claimed is chosen **for each FBT year**, on the car's [FBT year report](leases.md), under
*Home charging in this FBT year*: **actual costs** or **cents per km**. A year with no choice of its own follows the
year before, and until you choose it is actual costs. Cents per km means that year's charging expenses aren't claimed
(see [the calculations](lease-calculations.md#cost-after-tax-l5)). A period that runs from one kind of year into the
other declares only the cents-per-km days.

For a plug-in hybrid, also enter its petrol use in hybrid mode (L/100 km) there. Petrol is still claimed as usual.

## Setting it up

1. **Get the form.** Give its **Form address** and save, then **Fetch latest form**; or upload the PDF. **View the
   form** shows it.
2. **Choose what fills each field.** Each field is listed by the words printed beside it, with its own name small and
   what the blank form holds. Choose: kept as in the template (the default), fixed text, the opening or closing date
   or odometer, the date signed, or one of the [provider's values](claims-connector.md#get-v1profile-optional) (a
   member number, say: whatever the connector offers). Tick boxes and option buttons can be left as the form has them,
   cleared, or one option ticked. At least the closing date and closing odometer must be filled.

    A field never chosen may come with a **suggestion** (the form already holds one of the provider's values, or the
    words beside it match a value's name). It is marked, and applies only once you save.
3. **Choose the signature field** from the form's signature fields, or none. The signer's name starts as the
   provider's given name and surname, where the connector gives them.
4. **Tick the cars** the declarations are for. The other settings (how often, the time of day, the form, the email,
   signing and file names) are shared by them; each car has its own folder, readings, due date, history and email.
5. Fill in how often, the time of day and the email, then **Save**.
6. **Send from** is the connected mailbox unless you choose a different account:

    * **The connected mailbox** (the [Invoice storage](mailbox.md) sign-in). Ticking **Also allow sending from this
      mailbox** when you connect it asks for `Mail.Send` there and then. For a mailbox already connected without it,
      press **Allow sending from** (your address) under Sending account: Microsoft asks only to approve the extra
      permission, for that same account.
    * **A different Microsoft account:** **Connect sending account** under Sending account. That sign-in asks only to
      send mail (`Mail.Send`). **Connect again** later is for the same account.
7. On the **Claims** page press **Preview** for a car and check the PDF. Preview saves, files and sends nothing.

## Each car's folder

A car's folder is where each PDF is filed, and where the last one is read from. A newly ticked car takes the
**Charging Submissions** folder inside its OneDrive [invoice folder](onedrive.md) when there is one. When there isn't,
the settings page offers to create it; it is never created without you asking. **Choose folder** picks any other
folder, starting in the car's own. The car's invoice folder itself can't be the declarations folder. With no folder,
nothing is filed and the next declaration carries on from the last one GarageBooks sent.

The next declaration carries on from whichever is newer: the last one GarageBooks sent, or the newest form in the
folder. The closing date and odometer are read from the form's fields (the ones you chose for them), or else from a
file name like `260401 - 12345 Form.pdf` or `260410 - 31 Mar (12345).pdf`. Files with *rejected* in their name, and
GarageBooks' own that were never sent, are ignored. The settings page shows which file, date and reading it found.
If the folder can't be read, nothing is sent: GarageBooks doesn't guess.

Declarations are not invoices. Nothing in a declarations folder, and no PDF anywhere (an email attachment too) with
the same form fields as your form, is offered for import or reported as a new invoice.

## The form, each time

With a form address saved, the form is fetched again before each declaration and preview. When the connector can't
give it (not reachable, not signed in), the stored copy is used and the page, or the job's result, says so. If the new
form's fields differ from the ones you made your choices for, **nothing is sent**: you are notified, and saving the
choices again (under Settings → Claims) lets it go.

## When one is sent

With **Send declarations by itself** ticked, the `declarations` [job](scheduled-jobs.md) runs every hour. Each time it
checks whether any car's declaration is due, retries one that didn't go, and once a day checks that the sending
sign-in still works. A car's next one is due the number of days you set after its last closing date, at your time of
day (the app's time zone, `APP_TZ`); the first run at or after that moment sends it. The Claims page and the job's
result say when each car's next one is due. **Send now** sends one at any time, after showing you the dates, readings
and recipient.

The next declaration starts where the last one ended. The odometer is in whole kilometres, and a closing reading that
is unknown or lower than the opening one stops that car's declaration, with a [notification](notifications.md) saying
why. The other cars' go as usual.

### File names

The names are patterns with `{closing_date}`, `{opening_date}`, `{run_date}`, `{closing_odo}` and `{opening_odo}`. A
date takes a format after a colon, made of `yyyy`, `yy`, `mmm`, `mm`, `m`, `dd` and `d` with spaces, dots, underscores
or hyphens: `{closing_date:yyyymmdd}`, `{closing_date:yymmdd}`, `{closing_date:d mmm yyyy}`. Python's `%` codes work
too. The page shows an example of the name the saved pattern gives.

### The tax-year split

A period that crosses the split date (31 March unless you change its month and day, or turn it off) becomes one PDF
for each side of it, all in one email. The reading on the date is the odometer at 11:59 pm that day, and the next part
starts the day after with that reading. A gap of several years gives one PDF for each.

## Signing

The first time it signs, GarageBooks makes a self-signed certificate (ECDSA P-384, SHA-384) in the signer's name and
keeps its private key encrypted with `GARAGEBOOKS_ENCRYPTION_KEY`. The form is filled, the signature field made
read-only, and the signature added last, so any later change to the file shows. A self-signed certificate shows that
the file is unchanged, not who you are: a PDF reader will say it doesn't know the signer.

The visible stamp is your text, with `{signer}` and `{time}` filled in. With **None** as the signature field the
signature is invisible.

## What was claimed, and what was paid

The Claims page sets each sent declaration's kilometres against the ATO's home charging rate of their FBT year (a
period across 31 March is cut there), and each year's expected reimbursement beside the provider's per-kilometre
payments from the [synced history](claims-connector.md). An unknown odometer or rate shows as *not known*. A plug-in
hybrid is paid for its electric kilometres only, so its figure is worked out for the year's declarations together (see
[the calculations](lease-calculations.md#cost-after-tax-l5)).

## Never sent twice

Each declaration is recorded, with its PDFs, before anything leaves GarageBooks, and each car can have only one
unfinished at a time.

| Status | Meaning |
|---|---|
| Prepared, filed | Not sent yet. The next run carries on, without filing a second copy. |
| Not sent: will be tried again | Something failed before the email left, or Microsoft refused it. |
| **Delivery not known** | The send was under way and no clear answer came back. It is **never** sent again by itself. Look in the sending account's Sent Items, then **Mark sent** or **Discard** on the Claims page. |
| Sent | Done. With email off: filed. |
| Discarded | Set aside by you. The next one is made as if it had not been. |

While a car has a declaration unfinished, no other is made for it. The History list keeps each PDF exactly as it was made.

## Notifications

With [notifications](notifications.md) set up you are told when one is sent (file names, kilometres, closing
odometer), when one can't be made or sent, and when the sending sign-in stops working, which is checked once a day
while nothing is due.
