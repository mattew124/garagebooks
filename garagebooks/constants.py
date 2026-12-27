"""Fixed texts and settings the pages share."""

MESSAGES = {
    "saved": "Expense saved.",
    "updated": "Expense updated.",
    "deleted": "Expense deleted.",
    "notify_saved": "Notification settings saved.",
    "ai_saved": "Reading with AI saved.",
    "saved_uploaded": "Expense saved. The invoice was saved in the car's folder and linked.",
    "updated_uploaded": "Expense updated. The invoice was saved in the car's folder and linked.",
    "updated_replaced": "Expense updated. It now points to the new invoice; the previous file is still "
                        "where it was.",
    "saved_not_uploaded": "Expense saved, but the invoice PDF was not uploaded: nowhere is set up for this "
                          "car's invoices. Choose its folder on the Invoice storage page, then edit the expense "
                          "to upload it.",
    "updated_not_uploaded": "Expense updated, but the invoice PDF was not uploaded: nowhere is set up for "
                            "this car's invoices. Choose its folder on the Invoice storage page, then upload "
                            "it again.",
    "category": "Category added.",
    "car_added": "Car added.",
    "car_saved": "Car saved.",
    "car_deleted": "Car deleted.",
    "car_sold": "Sale saved.",
    "car_sold_early": "Sale saved. The sale date is before the car's first expense, so its figures may look odd.",
    "car_unsold": "Sale cleared.",
    "lease_added": "Lease added.",
    "lease_saved": "Lease saved.",
    "lease_added_not_uploaded": "Lease added. The PDF wasn't kept: choose a folder for this car on the Invoice storage page first.",
    "lease_saved_not_uploaded": "Lease saved. The PDF wasn't kept: choose a folder for this car on the Invoice storage page first.",
    "lease_deleted": "Lease deleted.",
    "depreciation_saved": "Depreciation saved.",
    "setup_fee_saved": "Setup fee saved.",
    "setup_fee_saved_not_uploaded": "Setup fee saved. The invoice wasn't kept: choose a folder for one of its cars on the Invoice storage page first.",
    "setup_fee_deleted": "Setup fee deleted.",
    "reminder_added": "Reminder added.",
    "reminder_saved": "Reminder saved.",
    "reminder_deleted": "Reminder deleted.",
    "reminder_resolved": "Reminder resolved.",
    "reminder_resolved_next": "Reminder resolved, and the next one is added.",
    "reminder_resolved_sold": "Reminder resolved. The car is sold, so no next one was added.",
    "reminder_resolved_exists": "Reminder resolved. The next one already exists, so no other was added.",
    "reminder_resolved_no_odometer": "Reminder resolved. No odometer is known to count the next one from, so it "
                                     "wasn't created: add it yourself.",
    "reminder_reopened": "Reminder reopened. The next one it had added was removed.",
    "reminder_reopened_kept": "Reminder reopened. The next one had been edited or resolved, so it was left as it is.",
    "categories_saved": "Changes saved.",
    "service_added": "Service item added.",
    "fuel_type_saved": "Fuel type saved.",
    "fuel_type_deleted": "Fuel type removed. Fill-ups that had it now have none.",
    "lease_made": "Made the lease from its form, and kept the form with it. Check its figures below.",
    "lease_document_kept": "Kept the file with the lease. It stays where it is, with its own name.",
    "service_deleted": "Service item removed. Expenses that had it keep their other items.",
    "settings": "Settings saved.",
    "declaration_template": "Form uploaded. Choose what fills each field, then save.",
    "declaration_folder": "Folder saved.",
    "declaration_marked": "Marked as sent.",
    "declaration_discarded": "Declaration discarded.",
    "send_connected": "Sending account connected.",
    "send_disconnected": "Sending account disconnected.",
    "folders": "Folders saved.",
    "connected": "OneDrive connected.",
    "credentials": "App registration saved. Now connect OneDrive or the mailbox.",
    "disconnected": "OneDrive disconnected.",
    "mail_connected": "Mailbox connected. Now choose a mailbox folder for each car.",
    "mail_disconnected": "Mailbox disconnected.",
    "imported": "Invoices imported.",
    "learned_deleted": "Removed.",
    "vendor_name_saved": "Saved.",
    "renewal_requested": "Renewal request sent to the provider. It pays the registration: check it has before it's due.",
    "claim_forgotten": "Claim record removed. The provider still has the claim, if one was made there.",
    "claims_refreshed": "Claim statuses refreshed.",
    "claims_synced": "Provider history synced.",
    "claims_sync_running": "A sync is already running.",
    "claims_signin": "Sign in to the provider first, then sync again.",
    "claims_schedule_saved": "Automatic sync saved.",
    "claims_code_saved": "Sign-in code settings saved.",
    "claims_none": "No claims are waiting on the provider: nothing to refresh.",
}

TOKEN_MARGIN_SECONDS = 120   # a kept access token is dropped this long before it expires
TAX_PEOPLE = ("employee", "associate")   # whose tax bracket Settings can take, by income year (the associate's only
                                         # shows once a car has an associate lease)
LEASE_FOLDER = "Lease"       # the subfolder of a car's folder that its lease documents are saved in
# Fields of an import row compared with what the owner submits, to learn from corrections.
LEARN_FIELDS = ("date", "category_id", "vendor", "amount", "odometer_km")
# The places invoices can be kept, as the pages name them. All are set up on the one Invoice storage
# page, each in its own card (templates/_storage_<kind>.html); another provider is another entry here,
# a store for it in storage.py and its card.
STORES = {
    "local": {"label": "the invoice folder", "title": "Folder on this server", "short": "server folder",
              "where": "the car's invoice folder",
              "choose_first": "Choose a folder for this car on the Invoice storage page first."},
    "onedrive": {"label": "OneDrive", "title": "OneDrive", "short": "OneDrive folder",
                 "where": "the car's OneDrive folder",
                 "choose_first": "Choose a OneDrive folder for this car on the Invoice storage page first."},
}
# Where invoices can be imported from: every storage, and an Outlook mailbox folder (outlook.py), which
# is only read. A car's mailbox folder is chosen on the same page but kept apart from its storage folder.
SOURCES = {**STORES, "mail": {
    "label": "Outlook", "title": "Outlook mailbox", "short": "mailbox folder", "where": "the car's mailbox folder",
    "choose_first": "Choose a mailbox folder for this car on the Invoice storage page first."}}
