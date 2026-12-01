"""The pages, one module per area. Each has `register(app, ctx)`, which puts its routes straight on the app
(no blueprints, so every endpoint keeps its plain name for `url_for`)."""

from . import (acar_confirm, acar_import, api, cars, categories, claims, expenses, fbt, history, importing, invoice_files, leases,
               misc, onedrive_routes, reminders, service_items, settings, storage_kinds)

MODULES = (misc, expenses, categories, service_items, cars, leases, fbt, reminders, claims, history, onedrive_routes,
           invoice_files, importing, storage_kinds, acar_import, acar_confirm, settings, api)


def register_all(app, ctx):
    for module in MODULES:
        module.register(app, ctx)
