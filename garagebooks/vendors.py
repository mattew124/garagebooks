"""One business under several names over the years: Woolworths Caltex, EG Club and Ampol are one, and so are Coles
Express and Shell. The names are a table (built in, and the owner's own: see schema.sql and Settings, Vendor names).

A vendor is only changed on a fuel receipt (a store's own name hides the franchise: "Liberty Exampleton" is a
Liberty), or when the whole name is one the list knows. A tyre shop called "Shell Cove Tyres" is left alone.
"""
import re

from . import db, invoices

HEADING_LINES = 8


def alias_map(conn):
    """{alias in lower case: the name it stands for}."""
    return {row["alias"]: row["vendor"] for row in db.vendor_aliases(conn)}


def _plain(name):
    return " ".join(re.sub(r"[^\w&' -]", " ", (name or "").lower()).replace("-", " ").split())


def _known(aliases):
    return {**{_plain(b): b for b in invoices.FUEL_BRANDS}, **{_plain(v): v for v in set(aliases.values())}, **aliases}


def from_heading(text, aliases):
    """The brand a fuel receipt's heading (its first lines) names, whether it is a brand or an old name
    ("EG Club"), as the business it is now; None when it names none the list knows."""
    head = _plain(" ".join([line for line in text.splitlines() if line.strip()][:HEADING_LINES]))
    for word, vendor in sorted(_known(aliases).items(), key=lambda item: len(item[0]), reverse=True):
        if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", head):
            return aliases.get(word, vendor)
    return None


def canonical(name, aliases, fuel=False):
    """The name `name` stands for, or `name` itself. With `fuel` (a fuel receipt) a brand or alias anywhere in the
    name counts, the longest first: "Liberty Exampleton" is "Liberty"."""
    plain = _plain(name)
    if not plain:
        return name
    if plain in aliases:
        return aliases[plain]
    if fuel:
        known = _known(aliases)
        for word in sorted(known, key=len, reverse=True):
            if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", plain):
                return known[word]
    return name
