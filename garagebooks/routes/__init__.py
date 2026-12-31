"""The pages, one module per area. Each has `register(app, ctx)`, which puts its routes straight on the app
(no blueprints, so every endpoint keeps its plain name for `url_for`)."""

from . import (acar_confirm, acar_import, api, cars, categories, claims, claims_auto, declarations, expenses, fbt, history, fuel_types, importing, invoice_files, leases,
               linkt_import, misc, new_invoices, onedrive_routes, place_suggest, reminders, service_items, settings, setup_fees, statement_match, statement_stations, storage_kinds,
               tesla_routes, vendor_names)

MODULES = (misc, expenses, categories, service_items, fuel_types, cars, leases, setup_fees, fbt, reminders, claims, claims_auto, declarations, history, onedrive_routes,
           invoice_files, importing, new_invoices, storage_kinds, acar_import, acar_confirm, linkt_import, statement_match, statement_stations, settings, tesla_routes, vendor_names, place_suggest, api)


def register_all(app, ctx):
    for module in MODULES:
        module.register(app, ctx)
