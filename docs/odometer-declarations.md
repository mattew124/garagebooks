# Odometer declarations

Some salary packaging providers ask for a signed odometer declaration every few weeks: their own PDF form, with the
reading at the start and end of the period. GarageBooks fills the form in, signs it, keeps a copy in OneDrive and
emails it. It is off until you set it up, under **Settings → Odometer declarations**.

<!-- screenshot: declarations-settings - The Odometer declarations settings page -->

## What you need

* **The provider's PDF form**, with form fields (an *AcroForm*), up to 2 MB.
* **A car whose odometer GarageBooks knows**: from [TeslaMate](reference.md#teslamate-version), or from readings you
  enter. A reading entered by hand counts only if it is newer than the last declaration: an old one says nothing
  about the distance since.
* **The last declaration you made yourself** (date and odometer), so the first one carries on from it. Without it
  nothing is sent: GarageBooks never invents a starting point.
* For email, a [Microsoft app registration](microsoft-account.md), and for signing and the sign-ins,
  `GARAGEBOOKS_ENCRYPTION_KEY` (see [Turning it on](onedrive.md#turning-it-on)).

## Setting it up

1. **Upload the form.** Every field is listed with what the blank form already holds.
2. **Choose what fills each field**: kept as in the template (the default), fixed text, the opening or closing date
   or odometer, the date signed, or your provider account id. Tick boxes and option buttons stay as the form has
   them. At least the closing date and closing odometer must be filled. Uploading a new version of the form keeps
   your choices for fields of the same name.
3. **Choose the signature field** from the form's signature fields, or none.
4. Fill in the car, how often, the time of day, the email, and the last declaration, then **Save**.
5. Under **Sending account**, **Connect sending account**. It is a sign-in of its own, which asks only to send mail
   (`Mail.Send`), and can be a different Microsoft account from OneDrive's and the mailbox's.
6. Optionally choose a OneDrive folder for copies (OneDrive connected on the Invoice storage page).
7. Press **Preview** and check the PDF. Preview saves, files and sends nothing.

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

## The provider account id

With a [claims connector](claims-connector.md#get-v1account-optional) that offers it, the id is fetched and shown
with when it was fetched. Otherwise, or to use a different one, type it in. A field of the blank form that already
holds the id is set to it for you.

## Never sent twice

Each declaration is recorded, with its PDFs, before anything leaves GarageBooks, and only one can be unfinished at a
time.

| Status | Meaning |
|---|---|
| Prepared, filed | Not sent yet. The next run carries on, without filing a second copy. |
| Not sent: will be tried again | Something failed before the email left, or Microsoft refused it. |
| **Delivery not known** | The send was under way and no clear answer came back. It is **never** sent again by itself. Look in the sending account's Sent Items, then **Mark sent** or **Discard**. |
| Sent | Done. With email off: filed. |
| Discarded | Set aside by you. The next one is made as if it had not been. |

While a declaration is unfinished, no other is made. The History list keeps each PDF exactly as it was made.

## Notifications

With [notifications](notifications.md) set up you are told when one is sent (file names, kilometres, closing
odometer), when one can't be made or sent, and when the sending sign-in stops working, which is checked once a day
while nothing is due.
