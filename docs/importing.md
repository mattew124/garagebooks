# Importing invoices

Invoices already in a car's folder (and its subfolders) can be turned into expenses in bulk, whether
that folder is in OneDrive or is the [invoice folder on the server](local-folder.md): on the
**Invoice storage** page, press **Import existing invoices** beside the car. Invoices and refunds that arrive
by email are imported on the same page from a car's Outlook mailbox folder: see [Invoices by email](mailbox.md).

The page opens at once and shows its progress (looking in the folder, then "Reading 3 of 10" with the
file's name) while it reads every PDF that isn't yet linked to an expense. It guesses each one's date,
category, vendor, amount and odometer, and shows them in a table to check, correct and untick. **Nothing is saved until you press Import**, and a
file already linked to an expense never appears again. Tick **Skip** on files that never need
importing (a brochure, say) and they stop being offered; **Offer them again** at the foot of the page
brings them back. When you press Import with some files left unticked, the page asks whether to
skip those too; choose Cancel to leave them for next time. **Tick all** and **Untick all** above the table do that
for every row's Import box, or for every row's Skip box (Tick all for Import leaves rows set to Skip alone; ticking Skip
unticks that row's Import).

On a phone the table of this page, and of the [aCar import](#importing-from-acar), is shown as one card for each cost,
whichever of **Rows** or **Tiles** you chose for the expense list.

![The import table, with its guesses to check, correct and untick](images/import-preview.png)

## How it guesses

The guesses come from **the PDF itself first**, because file names are often arbitrary: its text
(`Invoice Date`, a `Total` line, `Odometer`, the company or trading name, and which category it is about:
named in its heading, or mentioned most). The folder you filed it in comes next for the category, and the
file name is only the fallback for what the PDF doesn't say: a leading or trailing `yymmdd` date, a category
name, and the vendor in `Tyres - Tyre Shop`. A file name the PDF contradicts (it says Tyres, the PDF is a
registration notice) isn't used for the vendor. Scanned PDFs with no text are read
by OCR, which is slower and rougher. When a `Total due` line offers several amounts (a registration renewal for 6 or 12 months), **Settings → Invoice files →
When an invoice offers several amounts** picks the largest (the default), the smallest, or leaves it blank for
you. An amount is never guessed without a clear total, and
rows missing a date, category or amount start unticked. The image includes `poppler-utils` and
`tesseract-ocr` for this; without them the app still runs and simply proposes less.

For a charging category, the **Location** is the full address a Tesla invoice prints under *Charging Location*
(street, suburb, state and postcode). Where the PDF has none, the file name is used when it says where
(`240110 Charging - Exampleton, QLD.pdf`). The amount is the invoice's *Total Amount*, which includes the GST. Its place on the map is found afterwards by the
background **places** job, so the import never waits on OpenStreetMap.

A blank odometer is filled from TeslaMate's last position before the invoice date. Each row can also
be **renamed** where it is (in OneDrive, or in the folder on the server) to the [file name template](onedrive.md#file-names), built from the values
you confirm; a name already taken leaves the file as it is, and the expense is still imported.

The same reading works on a single invoice: on **+ Add**, choosing the invoice (a PDF, or a photo of one: JPEG, PNG, WebP or HEIC) fills in the date,
amount, vendor, category (when the file name or a learned vendor says) and odometer it can read,
without touching anything you've already typed. Only the Add and Edit pages take photos: importing from a
storage folder or Outlook reads PDFs only.

## Skipping, notes and periods

A file that has no amount **and** nothing that reads as an invoice, receipt, notice or policy (no
`invoice`, `receipt`, `total`, `amount due`, `premium`, `renewal` or `policy` wording, in the text or the
file name) starts with **Skip** ticked and **Import** unticked, with a note saying so: untick Skip to import it
anyway. A file that does look like an invoice but is missing a field stays as before, unticked and not skipped.
A scan with no readable text is never skipped by default, because nobody can tell what it is.

Each row has a **Notes** field, saved to the expense's notes. It is filled in where it can be read easily: what an
insurance endorsement changes (`Change of address`, `Additional premium`, `Refund of premium`, `Policy
change`), a `Refund`, or the months a registration covers (`12 months registration`). Edit it freely.

Insurance and registration cover a stretch of time, so their rows (and the Add and Edit form, and the list) show
a **period**: the start and end dates, read from `Period of insurance: from … to …`, `Registration period`,
`Registration expiry date` (with the months, when the notice gives them) or `Policy start` and `Policy end`. When
a notice offers 6 and 12 months, Settings → Invoice files → When an invoice offers several amounts decides which one is read, as it does for the amount.
Which categories have a period is the **Has a period** tick on the **Categories** page (Insurance and
Registration are ticked to begin with), so a category you add, such as roadside assistance, can have one too.
A period can't end before it starts. Only a category with a period shows the fields: if a PDF in another category
names one, it stays out of sight and isn't saved, and appears if you change the row to a category that has a period.
(An expense that already has a period still shows it when you edit it.)

<!-- screenshot: import-row-period - An import row for an insurance policy, with its notes and period -->

## Lease forms and agreements

A PDF that is an associate lease form (it states its lease start and end dates or is titled an associate lease)
or a lease agreement isn't an invoice, so the import doesn't offer it as an expense. Its row says what it is.
If the car has a lease starting on the date the form states, the row is ticked to **keep the file with that
lease** as its lease form (an agreement goes to the car's lease when it has just one); the lease page then links
to it. If there is no such lease yet, the row is ticked to **make the lease from the form** (from the dates, payment,
FBT base value, kilometres and budgets it states, as the Add a lease page reads them) and keep the form with it; the lease
page opens afterwards so you can check the figures. When the form doesn't state enough to make a lease (no payment, say) or its dates overlap another
lease of the car, the row says why and offers **Add a lease from this**, which opens the Add a lease page
where you choose the file to fill in the boxes. A lease that already has that document isn't offered it again.
Such a file is never renamed or moved: its row has no rename option. For an invoice, the **Rename** box
starts unticked, so nothing is renamed unless you tick it.

<!-- screenshot: import-lease-row - An import row for an associate lease form, ticked to keep it with the lease it matches -->

## Several PDFs in one expense

An invoice and its service report, or a receipt and its photos, are one expense. On the import page, choose **Attach
to** on the extra PDF's row and pick the row they belong to (rows are listed by number and file name; the row above is
marked). Pressing Import then creates one expense for the main row, with its PDF as the invoice, and keeps the others
as **Attached documents** of that expense. The attached row is imported and skipped with the main row, not on its own,
so the main row must be ticked. Attaching a row to one that is itself attached follows the chain to the main row.

**Attach to** also lists expenses you have already saved that look like the same thing: the same amount (as for
[possible duplicates](#possible-duplicates)), or the same vendor within 14 days (charging and fuel aside). Choosing one
ticks the row, and Import puts the file on that expense: as its invoice if it has none, and otherwise as an attached
document. This works the same for the folder, OneDrive and mailbox imports.

The expense's **Edit** page lists its attached documents with links, and **Remove** forgets one (the file stays
where it is, and the import offers it again). Attached files count as known, so they are never offered for import
again; deleting the expense deletes the list of its documents, never the files.

<!-- screenshot: import-attach - An import row with the Attach to choice, and the Attached documents list on the Edit page -->

## The car's details, and a folder for a new car

Importing the **initial purchase** invoice (any category of the purchase kind) offers to fill in the car's details:
VIN, year built, model year and body type, read from labels such as `VIN` or `Vehicle identification number`,
`Year of manufacture` or `Build date` (year built), `Model year` or a plain `Year` (model year) and `Body type`. The
row shows the values in a **Fill in the car's details from this invoice** box, ticked to begin with: correct them or untick
it. Only details the car has no value for are offered and filled in; nothing it already has is replaced, and the
name, make and model (which a TeslaMate car takes from TeslaMate) are never touched. The Cars page edits the same fields.

A car that isn't in the list yet: on the **Invoice storage** page, **Folder for a new car** browses for its folder
(in OneDrive or on the server) and opens the import of that folder. The car is made when you press Import, from the
purchase invoice you ticked (its make and model name it, and its details are filled in; with neither, it is named
after the folder, and its type starts as battery electric: change it on the Cars page). With no purchase invoice
ticked, a dialog asks for the car's name, type and details first, and nothing is saved until you complete it. The folder
becomes the car's invoice folder. None of this needs TeslaMate.

<!-- screenshot: import-new-car-dialog - The dialog that asks for a new car's details when no purchase invoice is ticked -->

## A registration's GST and payment references

GST on a registration is only on its CTP insurance part, so it isn't a tenth of the total. When a **Registration**
notice states its GST (the `incl GST of $x` figures on the CTP breakdown's `Total CTP insurance premium` line, on the notice's last page, or else a `GST` line with a dollar figure; the larger or smaller of two on one line, as the Settings → Invoice files
choice for several amounts says), the row shows it in **GST in the amount** and the expense stores it. A stored GST
replaces the category's GST rule in the [cost after tax](leases.md): the amount less that GST is what the after-tax cost
is worked out on. Registration starts as **GST only partly applies** on the Categories page, so with no GST read or entered
no GST is counted.

The notice's **card payment reference** (the `Ref:` under `Enter Payment Reference Number`), **BPAY biller code** and **BPAY reference** are kept with the expense, in a
**Payment references** section of the Edit form that starts closed. Only categories in the **registration** budget pool
(Registration, as installed) have the section or keep references: changing an expense to another category drops them. They are never shown in the expense list or tiles,
on the dashboard, or in the change history's displayed values. When you
[claim the expense](leases.md), the claim page starts with the stored GST in its GST field (empty it to leave the GST
to the provider).

## Service items

An expense in the **Service** category records what the service covered: tick the items (fuel filter, oil filter,
engine oil, tyre rotation, windscreen washer fluid, windscreen wipers, brakes, brake fluid, timing belt, air filter,
coolant, cabin air filter) on its import row, or on the Add and Edit form. On an import row, the items whose names
appear in the PDF (whole words, any case) are ticked for you, but only those that suit the car: a car that doesn't have an engine gets the *Cabin air filter* where the PDF says just "air filter", for you to change if it was another kind. A row with items ticked and no category read is given Service. An invoice that says when the work was done ("Date of service", "Service date", "Date completed", "Work completed on") fills the row's **Done on** date (shown for Service and Tyres rows, with a time beside it) when it isn't the invoice date. Setting the date or time re-reads TeslaMate's odometer for that moment, unless you typed the reading or it was read from the document, and the odometer from TeslaMate is then for that day. The items only show while the category is Service, and are
dropped if you change the category. The Service category is in the maintenance lease budget pool to begin with.

The list is yours: **Categories → Service items** adds, renames and deletes items (a small **×** on its row deletes one; deleting one takes it off the
expenses that had it; renaming keeps it on them). Missing one while importing? **Add an item…** on the row opens a
dialog; the new item is added to every row's list and ticked on the row you were in, and nothing else on the
page changes.

**Which wheels.** For an item done wheel by wheel (brakes), four small ticks (**FL FR RL RR**: front left and right,
rear left and right) appear under it once it is ticked. An expense in **Tyres** has the same four under its category.
They must be ticked (an import row without them says so and isn't saved), and the expense list reads them back as "Brakes (rear)" or "front left, rear right". Which items ask
is the **Per wheel** tick on the Categories page; Brakes starts with it, and so does a new item whose name says brakes,
a wheel bearing, stud or repair, or a shock or strut (not brake fluid, alignment or rotation). From aCar, *Brakes, Rear*
or *Front* ticks that pair, and *Tire A* to *D* together tick all four; aCar doesn't say which wheel a single letter is.

<!-- screenshot: wheel-ticks - The Add form with Brakes ticked and the four wheel ticks under it -->

<!-- screenshot: categories-page - The Categories page: every category and service item in one form with one Save button, and the small x that deletes a service item -->

<!-- screenshot: import-service-items - An import row in the Service category, with its service items and the Add an item dialog -->

## Possible duplicates

Possible duplicates are flagged. Saving a new expense (the Add form) that has the same car and exactly
the same amount as one within 14 days either side (for insurance and registration: within 45 days and 1% of the amount, since a bill is dated when issued in one place and when paid in another) asks first: it lists the match with a link to open it, and
**Save anyway** saves the new one regardless. The question comes before anything is uploaded or saved, and the
server asks again if the page's own check was skipped.

The import preview does the same per file, with one difference. When the matching expense **has no invoice yet**
(one you entered by hand, or [imported from aCar](#importing-from-acar), say), the row's **Attach to** starts on that
expense, so no second one is made. Attaching puts the file on the expense, fills its odometer and vendor only if they
are blank, and changes nothing else (category, amount and date stay, and an invoice already on an expense is never
replaced). The **Rename** option still renames the file from the expense's own values. Choose **Its own expense** to
keep both. When the match already has an invoice, the row is flagged and left unticked.

Each possible duplicate also says **what to do with it**, by comparing the file with the saved expense (date, amount,
category and vendor; a blank vendor matches any):

| It says | When | What the row starts as |
|---|---|---|
| **Exact match, so safe to skip** | Everything matches, the expense already has an invoice, and the file adds nothing | **Skip** ticked, so the file isn't offered again (untick it to import anyway) |
| **Attach this file to it** | The expense has no invoice yet | **Attach to** that expense, ticked (any difference is listed) |
| **Attach this file as an extra document** | Everything matches and the expense has an invoice, but the file also fills a blank odometer or vendor | **Attach to** that expense, ticked |
| **Open it to compare** | Something differs (the row says what), or the file's date, amount or category couldn't be read, so it can't be called exact | Unticked, for you to decide: attach if it is the same bill, or import it on its own |

## Charging receipts and TeslaMate's charge

A charging receipt that isn't Tesla's (AmpCharge, a home charger, say) is linked to TeslaMate's charge when it is
saved, so its row shows a **Charge ↗** link to that charge in Grafana, as a Tesla invoice's does. A receipt gives a
day, not a minute, so the link is made when TeslaMate has **exactly one** charge for that car on that day (in your
time zone) that no other expense is linked to. With none, or several, no link is made and the expense is saved as
usual: a wrong link is worse than none. The same applies to an expense added by hand in an electric-charging
category. Only the link is made: the amount stays as you saved it, and TeslaMate's own cost for the charge is never
changed (only the [Tesla invoice sync](tesla.md) does that, for Tesla's own invoices). The link needs TeslaMate and
the Grafana address in Settings.

## The same PDF under another name or source

The import also recognises a PDF by its **content**. The app keeps a SHA-384 hash of each PDF it reads on the import page
and of each it stores (an upload on the Add form, an email's PDF copied into the car's storage), linked to the expense the
file went to (imported, attached or uploaded with). A file whose bytes match one of that car's expenses is the same
document, whatever its name, folder, link or where it came from (OneDrive, the mailbox, the invoice folder), so its row
says **Identical file already imported**, links the expense and starts with **Skip** ticked. Untick Skip to import it
anyway. This is exact, with no date or amount guessing, and it is checked before the [possible
duplicates](#possible-duplicates) above. A file is only known once the app has read it, so PDFs imported before this
was added are not recognised. Deleting the expense forgets its files, so they are offered again like any other.

## Files you have seen before

What the import reads of a file or email (its text, after OCR if it was a scan, and an email's sender, date and body) is
kept in the database. A file offered again in a later session (one you un-skipped, or one that wasn't imported) isn't
downloaded and read again. Only the reading is kept, never the proposal: the date, category, vendor and duplicates are
worked out again each time, from what you have learned and what is saved now, so a change to how the import understands
a document shows at once. A file is read again when its size changes, when it was read with an older reading method
(after an update that improves OCR or photo reading), or when nothing could be read from it last time. The kept text is
in your own database only.

<!-- screenshot: duplicate-warning - The question asked before saving a possible duplicate -->

## The vendor

A **registration** notice's vendor is the authority that issues it (for example `Department of Transport and Main Roads`),
not the CTP insurer the notice also names.

The vendor is the name the document trades under: a line such as `Example Insurer Limited ABN … trading as
Brand Cover` gives `Brand Cover`, not the legal company (only when the words before "trading as" read as a
company name, so a footnote about someone else's insurer doesn't count). A vendor in the file name
(`261030 - Wheel Alignment - Tesla.pdf`) still comes first, and without a trading name the company named at the
start of a line is used.

## Learning from your corrections

The importer learns from your corrections. When you change or fill in a date, amount or
odometer, it re-reads that PDF and finds your value in the text: the label printed beside it
(for example `Annual premium` or `Date of issue`) is remembered, never the value itself. It also
remembers which category you gave each vendor's invoices. A label or vendor is used for later
guesses once you've confirmed it twice; a learned label that finds two different values in one
PDF leaves the field blank rather than guessing. Nothing is learned if your value isn't in the
PDF text. **Import page → See and remove what it has learned** lists everything and lets you
delete it. This stores only short labels and vendor names, in the `garagebooks` schema.

<!-- screenshot: learned-page - The page listing what the importer has learned -->

# Importing from aCar

Costs you kept in the Android app **aCar** can be brought in from its CSV export: on the **Cars** page,
press **Import costs from aCar**, choose the car they belong to (or **Create a new car from this file**) and the **Records** CSV that aCar wrote
(a file named like `aCar-records-….csv`; the statistics and trip exports aren't it). You can choose the file with the button or drop it onto the box, as on the Add page.

<!-- screenshot: acar-import - The aCar import page: the file, the car and the preview table -->

The next page lists every cost to check, correct and untick, the same way the invoice import does, and
**nothing is saved until you press Import**. What comes across:

- **Services, expenses and purchases** (aCar's *Event Records*), with the vendor from *Place Name*. A refund
  stays negative. A *Purchased* record becomes the car's **Initial purchase**.
- **Fill-ups**, as **Fuel**, with their litres and price per litre (see below). Untick **Include fill-ups** on the first
  page to leave them out.

- **Records with no cost** (a note, a free fill-up) come across at $0.00, so the odometer reading and the note aren't lost.
- **The sale** (aCar's *Sold*) is recorded on the car: date, price and final odometer. It is unticked if the car
  already has a sale, because importing it replaces that one.

Only **trips** are left out (the preview counts them). Odometer readings in miles are converted to kilometres,
and an odometer of 0 (aCar's "none entered") is left blank.

**Litres and price per litre.** A fill-up brings its litres, **$/L**, **Partial fill** and aCar's note of a missed
fuel-up, shown on its row to check and correct. They are saved as if typed on the Add page, so the expense list and the
[Fuel dashboard](dashboard.md) work out L/100 km for your history. A volume in US or UK gallons is converted to litres,
and its price to a price per litre. For any other unit (a gallon that doesn't say which, say) the row asks you to enter
the litres. aCar's own figures also stay in the notes.

Litres go on whichever category **Records litres** (*Fuel* to begin with, even if you've renamed it). A car that takes
no fuel gets the cost without litres: the figures are still in the notes.

**Merging into expenses you already have.** When a cost has the same car and amount as an expense within 14 days (45 days and 1% for insurance and registration), the row
offers **Add the odometer reading to** that expense (**Add the odometer reading and litres to** for a fill-up), and
does so by default where the expense has no odometer (typically one imported from an invoice PDF) or, for a fill-up, no
litres (one entered before litres were recorded). A merge fills in the odometer, the vendor, and the litres and price
per litre, each only if blank, and a service's items if none are ticked. It changes nothing else: the category, amount,
date, invoice link and any figure already there stay as they are. Litres go only on a category that records them, and
**Partial fill** and the missed fuel-up come only with the litres. Choose **Add as a new expense** to keep both instead.

Round amounts repeat, so a saved expense is merged into by one row at most, the closest in time. A fill-up is taken to
be a different one, and left ticked, if the saved expense's litres differ, or, where it has none, its odometer is more
than 5 km away.

**Every cost gets a category,** so all of them can be imported without sorting any out by hand:

- Insurance, Registration and Initial purchase go to the categories of those names, and a tyre purchase (aCar's
  *New Tires* or *Tire A* to *D*) to **Tyres**.
- Services, and a key's battery, go to **Service**.
- Anything else goes to a category named like aCar's sub-type (Toll, say) if you have one, and otherwise to your
  **catch-all**: the category called *Expenses*, *Other*, *Miscellaneous*, *General* or *Accessories*. With none of
  those, the import makes **Expenses** when you press Import.

**Service items.** Each of a service's sub-types is ticked as a [service item](setup.md). aCar's American spellings
match (*Tire Rotation* is Tyre rotation, *Windshield Wipers* is Windscreen wipers). A sub-type with no item yet is
shown as **(new)** and listed above the table; it is made when you press Import, only if a row that has it is
imported, and the message afterwards names the new items.

**Adding a category while you check.** Choose **New category…** in any row's list: it is saved, chosen on that row and
offered on all the others, and nothing typed on the page is lost. Categories and service items made in another tab
also appear when you come back to the page. The invoice import works the same way.

**If something is wrong** when you press Import, nothing is saved, and the page comes back with a list of the problems
at the top. Each is a link to its row; the row is outlined, and has links to the next error and back to the list.

Anything aCar had in a record's sub-types, its payment method and its own notes go into the expense's notes.

**Creating the car.** aCar's export describes the vehicle, so the import can make the car for you: choose
**Create a new car from this file** and the preview opens with a **New car** card holding the name, type, make, model,
model year, body type and VIN from the file, ready to check and correct. The type is guessed from aCar's engine text
(*GAS* and *DIESEL* are petrol or diesel, *HYBRID* a hybrid, *PLUG-IN* a plug-in hybrid, *ELECTRIC* battery electric;
blank is petrol or diesel), and it decides which categories are offered, so Fuel isn't offered for an electric car.
The car is made when you press Import, along with its costs and its sale: if any row or car detail is wrong, nothing is
made. The licence plate isn't read.

If the file holds more than one vehicle, the app asks which one first. Dates are read by the pattern aCar writes in
the file (`d/M/yyyy` or `M/d/yyyy`, say), and times are taken as your local time ([`APP_TZ`](setup.md)).

Where an expense matches but has nothing to add, the row is flagged as a [possible duplicate](#possible-duplicates)
and left unticked, so importing the same file twice doesn't double up. One import takes up to 1,000 costs: leave the
fill-ups out or import one vehicle at a time for more.

# Importing tolls from Linkt

The tolls on a **Linkt** account (its Queensland, New South Wales and Victorian toll roads) can be brought in from the CSV of its account history. On the Linkt website, open
**History** and download it as a CSV file. Then open
**Settings → Linkt toll import** and choose the file (with the button, or by dropping it onto the box). There is no
car to choose first: each toll is matched to a car by its date, tag and plate.

<!-- screenshot: linkt-import - The Linkt import page: the file, the car and the preview table -->

The next page lists every toll to check, correct and untick, and **nothing is saved until you press Import**. What
comes across:

- **Trips** are tolls. The date and time are when the trip started, the **road** is the vendor (*Logan Motorway*,
  *Legacy Way*), and the row says which gantry or trip it was. A trip over several gantries (a tunnel and a motorway,
  say) is one row, with the time it ended in its notes.
- **Adjustments** are Linkt's own fees and credits, with *Linkt* as the vendor: a card surcharge is a small cost,
  and a refunded fee (**Video Matching Fee - Credit**, say) is a negative amount, like any refund.
- **Payments** (a top-up by direct debit or card) and account changes are left out, because they are money moved to
  the account and not a cost. The page says how many.

Every row goes in a category called **Tolls**. If you have one, it is chosen; if not, the page says so, and the
category is made when you press Import. Change the category on any row, or choose **New category…**, as on the other
import pages.

**Which car each toll is for.** A history doesn't say, and a household can have more than one Linkt account and more
than one car, so each toll is matched to the cars owned on its date: bought on or before it (the car's purchase on the
**Cars** page) and not sold before it (its sale date). Enter those dates: a car with no purchase date counts as owned
from the start.

- **One car owned that day:** the toll is for it. A car of the household that isn't in GarageBooks yet can't be told
  apart, so add every car (or change the **Car** in the row) before importing its tolls.
- **More than one:** a **Which car?** page asks, once for each tag or plate, before the table is shown. You can also say
  it is a car that isn't here yet, or not to import those tolls. Fees and credits carry no tag or plate, so they are
  asked about each time.
- **Next time:** Import remembers the car of every tag and plate it saved, so it isn't asked again. A car can have
  several: a replaced tag, or new plates after moving interstate, are asked about once and then also remembered. A tag
  moved to your next car works too, because only cars owned on the day are considered.

<!-- screenshot: linkt-which-car - The Which car? page: one question for each tag or plate -->

Change the car in a row's **Car** list if a match is wrong; importing the corrected row replaces what was remembered.

**A toll from before any car you have here** (or after the last was sold) is left unticked, and the page says how many and
over which dates. If it was a car that isn't in GarageBooks yet, a **New car** card appears above the table: give it a
name, or its make and model, and tick the tolls to import. The car is made when you press Import, and only if a ticked toll
is for it. A car with no purchase date counts as owned from the start, so enter the purchase date on the Cars page for
this to work as described.

**Odometer.** For a car TeslaMate tracks, each toll takes TeslaMate's reading at that time (shown greyed in the box; type
over it to change it). For any other car the page shows an **estimate** from the readings near that date, which is never
saved: see [Estimated odometer](#estimated-odometer).

**Where the toll was.** Linkt's file has no coordinates. For a TeslaMate car they are where TeslaMate recorded the car at
that minute (approximate: at motorway speed a minute is well over a kilometre). Another car's toll takes the spot already
recorded for the same gantry, if there is one. They appear on the [Trips and tolls dashboard](dashboard.md#trips-and-tolls).
Tolls already imported without these are given them if you import the file again with those rows ticked.

**Importing the same file twice doesn't double up.** A toll with the same car (the one for its date) and amount within a day of an expense you
already have is flagged as a [possible duplicate](#possible-duplicates) and left unticked, and one that is saved
exactly as it is (same car, category, time and amount) is skipped. One import takes up to 1,000 rows: download a
shorter period from Linkt for more.

## Checking a bank statement

<!-- screenshot: statement-check - The bank statement check: payments not recorded, those already recorded and their cars -->

**Settings → Bank statement check** takes a CSV of bank or card transactions and shows which expense, and which car,
each payment is. Its main use is to give your fuel expenses the **vendor and location** a receipt would have: a bank's
description names the retailer and often the suburb. Each line needs a date (day first), a description and an amount;
files with or without a heading row, with debit and credit columns or a running balance, are read. The file isn't kept.

- A payment matches an expense of **exactly the same amount dated within three days** of it, since a card payment
  reaches the account after it is made. Each expense matches one payment at most.
- **Already recorded** lists each payment with its expense and car. Where the expense has no vendor, the retailer is
  offered (an old name becomes its current one: see [vendor names](#the-vendor)); where it has no location, the suburb
  is offered, with the state your other locations end with. Edit either, and tick the rows to fill in. What an expense
  already has is never changed, and a location without a map point is looked up in the background. **Tick all** and
  **Untick all** set every box in the table.
- **Fuel payments not recorded** (the bank calls it fuel, or the description names a fuel retailer) can be added as
  fill-ups. None is ticked to start with, because a statement often holds fuel for a car that isn't here. The car is
  the one with an engine you owned on that day, or where there is more than one, the one with a fill-up nearest the
  date: check it. A row shows the fill-up it might be when there is one: the same amount up to two weeks away, within $1
  on nearly the same day, or any fill-up within three days that no other payment matched (what is left to pay after a
  gift card looks like a fill-up of its own).
- Gift card purchases, charging, money in and other spending are listed but not offered.

- **Petrol stations** (a button under the table) groups the matched payments by retailer and suburb, so a retailer you
  fill up at often is one row. Each row lists the petrol stations OpenStreetMap has in that suburb, with a link to each
  on the map, and the likely one (by the retailer's name, including its old names) is chosen for you. If the station isn't
  listed, **Choose on map** opens a map to click its spot. **Set the points** then gives every matched expense in
  that group that has no street address its map point, in one go. A station choice is only a point: it doesn't change a
  vendor or location.

  Only the suburb is sent to OpenStreetMap's search (about one request a second, which is its limit for everyone: it has no
  account or token to raise it, so the lookups for a long statement take a minute or two, one suburb at a time, and are
  kept for the rest of the session). The map's pictures are loaded by your browser from OpenStreetMap's tile servers, on
  this page only. The map library is Leaflet 1.9.4, included unmodified in `garagebooks/static/leaflet/`.

Nothing is saved until you press **Save ticked** (or **Set the points**). An added fill-up has the bank's date, no litres and no odometer: edit
it to add them. Because its litres aren't known, the car's next fill-up with litres is marked as following a missed one,
so fuel economy isn't worked out across the gap (untick it on that expense if you then enter the litres).

## Estimated odometer

An expense of **any category** with no odometer, on a car TeslaMate doesn't track, shows **≈ … km estimated** in the
expense list and on its page, worked out from the readings near its date (those entered on the car or on any expense).
Between two readings it is in proportion to the time. Up to 90 days past the last one (or before the first) it carries on
at the pace of the readings there, if two at least 14 days apart give one; otherwise nothing is shown. An estimate is
never saved, so it doesn't count towards cost per km, reminders or another estimate, and it improves as you add readings.
