# Odometer declarations

Some salary packaging providers ask for a signed odometer declaration every few weeks: their own PDF form, with the
reading at the start and end of the period. GarageBooks fills the form in, signs it, keeps a copy in OneDrive and
emails it. They are how home charging **claimed per kilometre** is claimed. It is off until you set it up, under
**Settings → Claims**; preview, sending now and the history are on the **Claims** page.

<!-- screenshot: claim-settings - Settings, Claims: the sync, the declaration form and what fills each field -->

## What you need

* **A lease for the car with [home charging reimbursed at the ATO's cents-per-km rate](leases.md#cost-after-tax)**
  ticked. Declarations can't be turned on without one, and one isn't made for dates no such lease covers.
* **The provider's PDF form**, with form fields (an *AcroForm*), up to 2 MB: fetched by the
  [claims connector](claims-connector.md#post-v1form-optional) from the address you give, or uploaded.
* **A car whose odometer GarageBooks knows**: from [TeslaMate](reference.md#teslamate-version), or from readings you
  enter. A reading entered by hand counts only if it is newer than the last declaration: an old one says nothing
  about the distance since.
* **The last declaration you made yourself** (date and odometer), so the first one carries on from it. Without it
  nothing is sent: GarageBooks never invents a starting point.
* For email, a [Microsoft app registration](microsoft-account.md), and for signing and the sign-ins,
  `GARAGEBOOKS_ENCRYPTION_KEY` (see [Turning it on](onedrive.md#turning-it-on)).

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
3. **Choose the signature field** from the form's signature fields, or none.
4. Fill in the car, how often, the time of day, the email, and the last declaration, then **Save**.
5. **Send from** is the connected mailbox unless you choose a different account:

    * **The connected mailbox** (the [Invoice storage](mailbox.md) sign-in): its sign-in then asks for `Mail.Send`
      as well as `Mail.Read`, so **connect the mailbox again** once. The page says when that is still needed.
    * **A different Microsoft account:** **Connect sending account** under Sending account. That sign-in asks only to
      send mail (`Mail.Send`).
6. Optionally choose a OneDrive folder for copies (OneDrive connected on the Invoice storage page).
7. On the **Claims** page press **Preview** and check the PDF. Preview saves, files and sends nothing.

## The form, each time

With a form address saved, the form is fetched again before each declaration and preview. When the connector can't
give it (not reachable, not signed in), the stored copy is used and the page, or the job's result, says so. If the new
form's fields differ from the ones you made your choices for, **nothing is sent**: you are notified, and saving the
choices again (under Settings → Claims) lets it go.

## When one is sent

With **Send declarations by itself** ticked, the `declarations` [job](scheduled-jobs.md) looks every hour. One is due
when the number of days you set has passed since the last declaration's closing date, and it goes at the first look
after your time of day (the app's time zone, `APP_TZ`). **Send now** sends one at any time, after showing you the
dates, readings and recipient.

The next declaration starts where the last one ended. The odometer is in whole kilometres, and a closing reading that
is unknown or lower than the opening one stops the declaration, with a [notification](notifications.md) saying why.

### The tax-year split

A period that crosses the split date (31 March unless you change it or turn it off) becomes one PDF for each side of
it, all in one email. The reading on the date is the odometer at 11:59 pm that day, and the next part starts the day
after with that reading. A gap of several years gives one PDF for each.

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
payments from the [synced history](claims-connector.md). An unknown odometer or rate shows as *not known*.

## Never sent twice

Each declaration is recorded, with its PDFs, before anything leaves GarageBooks, and only one can be unfinished at a
time.

| Status | Meaning |
|---|---|
| Prepared, filed | Not sent yet. The next run carries on, without filing a second copy. |
| Not sent: will be tried again | Something failed before the email left, or Microsoft refused it. |
| **Delivery not known** | The send was under way and no clear answer came back. It is **never** sent again by itself. Look in the sending account's Sent Items, then **Mark sent** or **Discard** on the Claims page. |
| Sent | Done. With email off: filed. |
| Discarded | Set aside by you. The next one is made as if it had not been. |

While a declaration is unfinished, no other is made. The History list keeps each PDF exactly as it was made.

## Notifications

With [notifications](notifications.md) set up you are told when one is sent (file names, kilometres, closing
odometer), when one can't be made or sent, and when the sending sign-in stops working, which is checked once a day
while nothing is due.
