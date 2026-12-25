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


def without_names(text, aliases):
    """`text` in lower case and plain words, less the brands and old names the list knows: what a bank's description
    says besides who it was ("7-eleven 1234 Exampleton" -> "1234 exampleton")."""
    plain = _plain(text)
    for word in sorted(_known(aliases), key=len, reverse=True):
        plain = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", " ", plain)
    return " ".join(plain.split())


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


_STATE_OR_POSTCODE = re.compile(r"^(?:qld|nsw|vic|tas|sa|wa|nt|act|\d{4})$", re.I)


def without_suburb(name, place):
    """`name` without the suburb of the station's address `place` ("12 Example Road, Exampleton, QLD 4000") on its end:
    a receipt's "Example Fuel Exampleton" is the business "Example Fuel", so its fill-ups group with the others.
    A name that is nothing but the suburb, or with no address to know the suburb from, is left as it is."""
    parts = [part.strip() for part in (place or "").split(",")[1:]]
    suburb = [w for w in (parts[0].split() if parts else []) if not _STATE_OR_POSTCODE.match(w)]
    words = (name or "").split()
    while len(words) > 1 and _STATE_OR_POSTCODE.match(words[-1]):
        words.pop()
    if suburb and len(words) > len(suburb) and [w.lower() for w in words[-len(suburb):]] == [w.lower() for w in suburb]:
        words = words[:-len(suburb)]
    return " ".join(words) if words else name


def station_names(vendor, aliases, limit=8):
    """The names a petrol station of `vendor` may be on the map under: its own, its business's and the business's old
    names (EG Australia became Ampol), the own name first. [] for no vendor."""
    if not (vendor or "").strip():
        return []
    group = canonical(vendor, aliases, fuel=True)
    olds = sorted(alias for alias, name in aliases.items() if name == group)
    named = {}
    for name in (vendor, group, *olds):
        named.setdefault(name.lower(), name)
    return list(named.values())[:limit]
