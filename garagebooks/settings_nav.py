"""The settings area's pages, in the order its sidebar lists them. A new settings page is one `Page` here and a
template that extends `settings_base.html`: the sidebar, and the header's Settings link, follow from this list."""

from typing import NamedTuple


class Page(NamedTuple):
    group: str              # the sidebar heading it sits under ("" = above the first heading)
    label: str
    endpoint: str           # the page itself
    also: tuple = ()        # endpoint prefixes that belong to it (its form posts and sub-pages)


PAGES = (
    Page("", "General", "settings"),
    Page("Expenses", "Categories", "categories", ("categories_", "service_item", "fuel_type")),
    Page("Expenses", "Invoice files", "settings_invoices"),
    Page("Expenses", "Invoice storage", "storage_page", ("storage", "onedrive", "local")),
    Page("Expenses", "Learned corrections", "learned_page", ("learned",)),
    Page("Expenses", "Vendor names", "vendor_names_page", ("vendor_name",)),
    Page("Expenses", "Tax", "settings_tax"),
    Page("Connections", "Tesla invoices and service history", "tesla_page", ("tesla",)),
    Page("Connections", "Linkt toll import", "linkt_import_page", ("linkt_",)),
    Page("Connections", "Bank statement check", "statement_page", ("statement_",)),
    Page("Connections", "Odometer declarations", "declarations_page", ("declarations_",)),
    Page("Connections", "Notifications", "settings_notifications", ("notifications_",)),
    Page("Connections", "Reading with AI", "settings_ai", ("ai_",)),
    Page("System", "Scheduled jobs", "settings_jobs"),
)


def current(endpoint):
    """The settings page `endpoint` belongs to, or None when it isn't part of the settings area."""
    exact = [p for p in PAGES if p.endpoint == endpoint]
    return next(iter(exact or [p for p in PAGES if p.also and (endpoint or "").startswith(p.also)]), None)
