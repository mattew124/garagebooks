# Tesla invoices and service history

GarageBooks can ask Tesla's [Fleet API](https://developer.tesla.com/docs/fleet-api) for two things, read-only:

- **Charging invoices.** Each charging session Tesla billed (Superchargers, mostly) is downloaded with its invoice PDF.
  The invoice is kept in the car's [invoice folder](onedrive.md) and attached to an expense for that charge, and the
  cost of the matching [TeslaMate](reference.md#teslamate-version) charge is set to the invoiced amount.
- **Service history.** Each finished service visit becomes an expense in the **Service** category, with the work Tesla
  recorded as its notes and the matching service items ticked.

Nothing is sent to a car, and Tesla's account is never written to.

<!-- screenshot: tesla-page - The Tesla invoices and service history page with an app saved and Tesla connected, showing what has been brought in -->

## Finding what was brought in

The **Charging sessions** line on the Tesla page has a **View the expenses** link: the All expenses page, showing only
what the sync created (charging sessions and service visits). A charging expense that matched a TeslaMate charge has a
**Charge** link beside its invoice (and on its edit page), which opens that charge in TeslaMate's *Charge Details* dashboard. It uses the Grafana
address saved in Settings (everything before `/d/`), so it works where TeslaMate's own dashboards are on that Grafana.

## What happens to a charge

Each run starts by asking Tesla which vehicles are on the account and matching each to a car by VIN. A vehicle goes to
the car that already has its VIN, otherwise to the car TeslaMate has that VIN for (`cars.vin`), and the car is given
the VIN. If Tesla refuses the matching request (it can answer 412 for an app that isn't registered), the run carries on, matching cars by the VINs TeslaMate has, and says so beside
the result. Nothing is matched by name or model. For a car TeslaMate tracks, the VIN stored on the car must equal
TeslaMate's, or the car is skipped (the reason goes in the application log), so an invoice is never matched to the wrong car. A
vehicle that matches no car is reported in the job's message on the Jobs page and the Tesla invoices and service history page: add its VIN on the Cars page. Then, for each matched car, the
`tesla_charging` job (hourly) reads the charging history and, for each session it hasn't seen:

1. downloads the invoice PDF and keeps it in the car's invoice folder, if the car has one (without a folder the
   expense is still made, without the file);
2. adds an expense in the **Charging** category (the amount is the invoice's *Total Amount*, which includes the GST: Tesla's fee table leaves it out, so it is the fees' `netDue`, what was owed after any credit, only where the invoice can't be read) with the vendor Tesla, the session's time, invoice, the address the invoice gives for the site as the Location (the site's name where it gives none) and its kWh in the notes. An expense you already
   entered for the same amount within a day gets the invoice instead of a twin;
3. if the car is tracked by TeslaMate and **Set the cost in TeslaMate** is on, finds TeslaMate's charge that started
   within 20 minutes of Tesla's, and sets its cost to the invoiced amount. TeslaMate's charge then carries the cost, so
   the expense **drops to 0.00**, keeps the invoice, links to that charge and says in its notes what was invoiced.
   The charging totals count the money once.

A session TeslaMate hasn't logged yet is matched on later runs for two weeks, and counts at its invoiced amount until
then. Two charges equally close to the session are not guessed between: nothing is written. A car TeslaMate doesn't
track keeps the expense at the invoiced amount. A session with nothing to pay makes no expense.

**Does TeslaMate agree with the invoice?** A charging expense says so under its amount and on its edit page:
*Invoice $24.50 AUD · TeslaMate $24.50 ✓*, or *TeslaMate $22.27 ≠ invoice* in red when TeslaMate's cost for the
charge isn't the invoice's. (An expense matched to a TeslaMate charge is held at $0, so the figures are what to look at.)

A charge brought in by an earlier version has the fees' figure (before GST) and only the site's name. The sync never
changes a charge it has already brought in. Instead the Tesla page offers **Check them against their invoices** while
any are unchecked: one press reads each invoice once and corrects the amount (on the expense, or in its note when
TeslaMate holds the cost), the Location, and TeslaMate's cost, but only where it is still what the sync wrote. A figure or
Location you changed is left as it is. A corrected expense says *corrected from $22.27 (GST added)*, and the page
counts them under **Corrected for GST**.

!!! note "This is the one thing GarageBooks writes to TeslaMate"
    Only the `cost` column of a charge it matched, and only with **Set the cost in TeslaMate** on (the default).
    On the app's restricted database role (`scripts/provision-db.sh`), the role is granted `UPDATE (cost)` on
    `charging_processes` and nothing more. Turn the setting off and the app writes nothing to TeslaMate; the expense
    then keeps the invoiced amount, so check TeslaMate isn't also costing those charges (a cost per kWh on a geofence)
    or they count twice.

## What happens to a service visit

The `tesla_service` job (every 12 hours) reads each car's `service_history`, then each new visit's detail. The expense
is dated when the visit completed, its vendor is the service location's name, and its amount is the final invoice's total (0.00 for warranty or goodwill work,
which says *no charge* in its notes). The work items' descriptions go in the notes, and service items whose names
appear in them are ticked. Tesla gives no invoice PDF for a visit, so none is attached. Each visit is added once:
editing or deleting its expense doesn't bring it back.

## Setting it up

1. Set `GARAGEBOOKS_ENCRYPTION_KEY` (the same key [OneDrive](onedrive.md#turning-it-on) uses) and restart. Tesla's client
   secret and refresh token are encrypted with it.
2. Register an app at [developer.tesla.com](https://developer.tesla.com/). Choose **Authorization Code and
   Machine-to-Machine**, tick the **Vehicle Charging Management** and **Vehicle Information** scopes, and add the
   redirect address the page shows (`https://your-host/…/tesla/callback`) as an allowed redirect URI, and its host as
   an allowed origin. Don't put "Tesla" in the app's name.
3. Open **Settings → Tesla invoices and service history** and do its three steps: paste the Client ID and secret and
   choose your region (**NA** includes Australia); **register the app** (below); then **Connect Tesla** and sign in with
   the Tesla account that owns the car. Press **Sync now** to bring everything in at once.

The sign-in redirect needs the app to be reachable from your browser at that address, but Tesla never calls it: the
browser does. The app has no login of its own, so it stays behind your forward-auth as before.

### Registering the app

Until the app is registered, Tesla can answer some requests (the vehicle list, for one) with **412 Precondition Failed** ("Unregistered account"), while the charging history and invoices still work.
Each app registers once per region. Registering needs a public key that Tesla can fetch from the internet:

1. Make a key pair (P-256, which Tesla calls `secp256r1`). The app only ever needs the public half:

    ```bash
    openssl ecparam -name prime256v1 -genkey -noout -out tesla-private.pem
    openssl ec -in tesla-private.pem -pubout -out com.tesla.3p.public-key.pem
    ```

2. Serve `com.tesla.3p.public-key.pem` at
   `https://<your domain>/.well-known/appspecific/com.tesla.3p.public-key.pem`, and keep it there. This one file must be
   public: Tesla fetches it without signing in, so it can't sit behind your forward-auth. Serve only that file, not the
   app. The domain must be lowercase and share its root with an allowed origin of your Tesla app (`app.example.com`
   works for an allowed origin of `www.example.com`).
3. On the page, enter that domain and press **Register**. If Tesla can't fetch the key it says so, and the page shows
   its reason.

The private key is only for sending commands to a car, which GarageBooks never does: keep it safe, or discard it.

Tesla's endpoint pages list `vehicle_charging_cmds` for the charging history and invoice endpoints and `vehicle_device_data` for service history, matching its scope table, which puts charging history and billed amounts under **Vehicle Charging Management**
(`vehicle_charging_cmds`) and service history under **Vehicle Information** (`vehicle_device_data`), so the app asks for
both, and for a refresh token (`offline_access`). If Tesla answers 403, check the app has both scopes at
developer.tesla.com, then connect again. Tesla's refresh tokens are single use and expire after three months, which
the hourly job keeps renewing; if the app is off for longer, connect again.

Service history is read as Tesla documents it: from page 1, 50 visits a page (`per_page`), following
`pagination.next` (the next page number) until it is null, and keeping each visit once, since one that completes during
a read can show on two pages. After the first sync only pages back to the last visit seen are read.

## Acknowledgements

Finding the charging history and invoice endpoints, and how a session's fees and invoices are laid out, owes
everything to [tesla_invoice_downloader](https://github.com/deece/tesla_invoice_downloader) by Alastair D'Silva
(deece), a GPLv3 command-line tool that downloads Tesla charging invoices. GarageBooks uses none of its code: the
client here is written afresh against the Fleet API, so this project stays MIT licensed. If you only want the invoice
PDFs in a folder, use his tool.
