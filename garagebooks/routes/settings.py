"""The settings area's own pages: general, invoice files, tax, jobs, notifications and reading with AI."""

import os

from urllib.parse import urlsplit

from flask import (redirect, render_template, request,
                   url_for)

from .. import ato, db, jobs, lease, llm, mapcard, notices, notify, places, tax, validation, vendors
from ..constants import MESSAGES, TAX_PEOPLE
from .registry import Routes
from .reminders import open_items
from .common import name_example, today_here

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


def parse_fields(parsers):
    """The posted fields, each through its parser: what to save (or show back) and what was refused."""
    values, errors = {}, {}
    for field, (parse, blank) in parsers.items():
        values[field] = request.form.get(field, blank)
        try:
            values[field] = parse(values[field])
        except ValueError as exc:
            errors[field] = str(exc)
    return values, errors


def save_and_return(ctx, endpoint, changes):
    with ctx.connect() as conn:
        db.save_settings(conn, **changes)
    return saved(ctx, endpoint)


def saved(ctx, endpoint):
    ctx.refresh_dashboard()         # its links, budgets and cost-after-tax panels follow the settings
    ctx.log.info("settings saved")
    return redirect(url_for(endpoint, msg="settings"), 303)


def page(template, errors=None, status=None, **context):
    return render_template(template, errors=errors or {}, message=MESSAGES.get(request.args.get("msg", "")),
                           **context), status or (400 if errors else 200)


@routes.route("/settings", methods=["GET", "POST"])
def settings(ctx):
    if request.method == "POST":
        values, errors = parse_fields({"app_url": (validation.parse_url_setting, ""),
                                       "grafana_url": (validation.parse_url_setting, "")})
        values["lease_budgets"] = bool(request.form.get("lease_budgets"))
        if not errors:
            return save_and_return(ctx, "settings", values)
    else:
        errors = {}
        with ctx.connect() as conn:
            values = db.get_settings(conn)
    return page("settings.html", errors, values=values)


@routes.route("/settings/invoices", methods=["GET", "POST"])
def settings_invoices(ctx):
    if request.method == "POST":
        values, errors = parse_fields({"invoice_date_format": (validation.parse_date_pattern, ""),
                                       "invoice_name_format": (validation.parse_name_format, ""),
                                       "multi_amount": (validation.parse_multi_amount, "max")})
        if not errors:
            # The fields show the defaults as real text, so saving them unchanged means "default".
            for field, default in (("invoice_date_format", validation.DEFAULT_DATE_PATTERN),
                                   ("invoice_name_format", validation.DEFAULT_NAME_FORMAT)):
                if values[field] == default:
                    values[field] = None
            return save_and_return(ctx, "settings_invoices", values)
    else:
        errors = {}
        with ctx.connect() as conn:
            values = db.get_settings(conn)
    return page("settings_invoices.html", errors, values=values, aliases=validation.NAME_ALIASES,
                date_default=validation.DEFAULT_DATE_PATTERN, name_default=validation.DEFAULT_NAME_FORMAT,
                multi_choices=validation.MULTI_AMOUNT_CHOICES, example=name_example(values))


@routes.route("/settings/tax", methods=["GET", "POST"])
def settings_tax(ctx):
    errors, tax_values, today = {}, {}, today_here(ctx)
    with ctx.connect() as conn:
        rows = db.tax_brackets(conn)
        if request.method == "POST":
            changes, tax_values, errors = tax.parse_choices(request.form, rows, today, TAX_PEOPLE)
    if request.method == "POST" and not errors:
        with ctx.connect() as conn:
            for (person, year), (lower, medicare) in changes.items():
                db.set_tax_choice(conn, person, year, lower, medicare)
        return saved(ctx, "settings_tax")
    with ctx.connect() as conn:
        years = tax.settings_years(rows, today)
        people = TAX_PEOPLE if db.any_associate_lease(conn) else TAX_PEOPLE[:1]
        tax_rows = tax.settings_rows(rows, db.tax_choices(conn), {p: db.tax_positions(conn, p, years) for p in people},
                                     today, people)
        ev_rates = db.ev_charging_table(conn)
    return page("settings_tax.html", errors, ev_rates=ev_rates, ev_source=ato.URLS["ev_charging"], tax_rows=tax_rows,
                tax_people={p: tax.PEOPLE[p] for p in people}, tax_values=tax_values, medicare=tax.MEDICARE,
                tax_field=tax.field, fbt_label=lease.fbt_label)


@routes.get("/settings/jobs")
def settings_jobs(ctx):
    with ctx.connect() as conn:
        job_list = ctx.scheduler.status(conn)
    return page("settings_jobs.html", job_list=job_list, jobs_mode=ctx.jobs_mode, stations=None)


@routes.post("/settings/jobs/stations")
def settings_jobs_stations(ctx):
    """Move saved fill-ups to their petrol station's own point, `places.BATCH` at a time (see places.relocate_stations)."""
    after = request.form.get("after_id", type=int, default=0)
    with ctx.connect() as conn:
        done = places.relocate_stations(conn, ctx.stations, vendors.alias_map(conn), max(after, 0))
        job_list = ctx.scheduler.status(conn)
    message = (f"{done['moved']} moved to their petrol station, {done['same']} already there, {done['not_found']} not found."
               + (" More are left: run it again." if done["more"] else " That was the last."))
    return render_template("settings_jobs.html", errors={}, message=message, job_list=job_list, jobs_mode=ctx.jobs_mode,
                           stations=done)


@routes.get("/settings/notifications")
def settings_notifications(ctx):
    return render_notifications(ctx)


def render_notifications(ctx, errors=None, fmt=None, test=None):
    """The Notifications page. The address is a secret: the page is only told its host."""
    with ctx.connect() as conn:
        address, saved_format = db.get_notify(conn)
        teslamate = db.get_notify_teslamate(conn)
        has_token = bool(db.get_notify_token(conn))
        accept = db.get_notify_accept(conn)
        off = db.get_notify_off(conn) | (set() if teslamate else {"teslamate"})
        recent = db.recent_notices(conn)
        coming = open_items(ctx, conn)
    folder = os.environ.get("MAPS_DIR", "").strip()
    return page("settings_notifications.html", status=400 if errors else 200,
                notify={"host": notify.host_of(address) if address else None, "errors": errors or {},
                        "format": fmt or saved_format, "formats": notify.FORMATS, "test": test, "teslamate": teslamate,
                        "accept": accept, "has_token": has_token, "can_encrypt": ctx.secret_box is not None,
                        "sent": request.form if errors else {}},
                kinds=notices.KINDS, off=off, recent=recent, coming=coming,
                card_helper=bool(folder) and mapcard.helper_running(folder))


@routes.get("/settings/ai")
def settings_ai(ctx):
    return render_ai(ctx)


def render_ai(ctx, **card):
    """The Reading with AI page. `card` is what its form sent or its test found (see ai_card)."""
    with ctx.connect() as conn:
        ai = ai_card(ctx, db.get_llm(conn), **card)
    return page("settings_ai.html", status=400 if ai["errors"] else 200, ai=ai)


def ai_card(ctx, saved, errors=None, sent=None, test=None):
    """What the AI card shows: the saved provider and model (or what a refused form sent), whether a key is saved,
    and a test's outcome. Never the key."""
    shown = sent or saved
    return {"available": ctx.secret_box is not None, "providers": llm.PROVIDERS, "default_model": llm.DEFAULT_MODEL,
            "provider": shown.get("provider") or "", "model": shown.get("model") or llm.DEFAULT_MODEL,
            "image": bool(shown.get("image")), "daily_limit": shown.get("daily_limit") or 20,
            "has_key": bool(saved["api_key"]), "errors": errors or {}, "test": test}


@routes.post("/settings/ai")
def ai_save(ctx):
    """Save the AI card. A blank API key keeps the saved one; the Remove box clears it (and turns reading off)."""
    errors, sent = {}, {"provider": request.form.get("llm_provider", ""), "model": request.form.get("llm_model", ""),
                        "image": bool(request.form.get("llm_image")), "daily_limit": request.form.get("llm_daily_limit")}
    try:
        with ctx.connect() as conn:
            kept = db.get_llm(conn)["daily_limit"]
        daily_limit = kept if sent["daily_limit"] is None else llm.parse_daily_limit(sent["daily_limit"])
    except ValueError as exc:
        daily_limit, errors["llm_daily_limit"] = None, str(exc)
    try:
        provider = llm.parse_provider(sent["provider"])
    except ValueError as exc:
        provider, errors["llm_provider"] = None, str(exc)
    try:
        model = llm.parse_model(sent["model"])
    except ValueError as exc:
        model, errors["llm_model"] = None, str(exc)
    typed = request.form.get("llm_api_key", "").strip()
    with ctx.connect() as conn:
        saved = db.get_llm(conn)
        clear = bool(request.form.get("llm_clear"))
        key = None if clear else (ctx.secret_box.encrypt(typed.encode()).decode() if typed and ctx.secret_box
                                  else saved["api_key"])
        if provider and ctx.secret_box is None:
            errors["llm_provider"] = "Set GARAGEBOOKS_ENCRYPTION_KEY first: the API key is kept encrypted with it."
        elif provider and not key:
            errors["llm_api_key"] = "Paste the provider's API key."
        if errors:
            return render_ai(ctx, errors=errors, sent=sent)
        db.save_llm(conn, None if clear else provider, model, key, sent["image"], daily_limit)
    ctx.log.info("AI reading saved: %s", f"on ({provider}, {model or llm.DEFAULT_MODEL})" if provider and not clear else "off")
    return redirect(url_for("settings_ai", msg="ai_saved"), 303)


@routes.post("/settings/ai/test")
def ai_test(ctx):
    """Ask the provider which models the saved key may use (no document is sent), and say whether the chosen one is
    among them."""
    with ctx.connect() as conn:
        saved = db.get_llm(conn)
    reader = llm.reader(saved, ctx.secret_box, ctx.llm_transport)
    if reader is None:
        test = {"ok": False, "text": "Turn it on and save an API key first."}
    else:
        try:
            models = reader.models()
        except llm.LlmError as exc:
            test = {"ok": False, "text": f"{exc}."}
        else:
            usable = [m for m in models if "gemini" in m]
            if reader.model in models:
                test = {"ok": True, "text": f"The key works, and {reader.model} is available.", "models": usable}
            else:
                test = {"ok": False, "text": f"The key works, but {reader.model} isn't among the models it can use. "
                                             "Pick one of these and save.", "models": usable}
    ctx.log.info("AI reading tested: %s", "ok" if test["ok"] else "failed")
    return render_ai(ctx, test=test)


def _field(errors, name, parse):
    """One field of the notifications form, parsed; a refusal is noted against it."""
    try:
        return parse(request.form.get(name, ""))
    except ValueError as exc:
        errors[name] = str(exc)
        return None


def _notify_address(errors, fmt, saved):
    """The address the form asks for. For ntfy it is the server and the topic, either of which may be left
    blank to keep the saved one; for JSON (and a whole ntfy address) it is one box."""
    server = _field(errors, "notify_server", validation.parse_notify_server) if fmt == "ntfy" else None
    topic = _field(errors, "notify_topic", validation.parse_notify_topic) if fmt == "ntfy" else None
    if not (server or topic or "notify_server" in errors or "notify_topic" in errors):
        return _field(errors, "notify_url", validation.parse_notify_url) or saved
    saved_server, _, saved_topic = (saved or "").rpartition("/")
    server, topic = server or (saved_server if "//" in saved_server[:8] else None), topic or saved_topic
    if not server:
        errors.setdefault("notify_server", "Enter the server's address.")
    elif not topic:
        errors.setdefault("notify_topic", "Enter a topic name.")
    else:
        return _field(errors, "notify_url", lambda _: validation.parse_notify_url(f"{server}/{topic}"))
    return None


def _notify_accept(ctx, errors, address, token, unchanged):
    """Whether Accept on a notice is to be heard through ntfy. Turning it on (or changing where it goes) reads the topic
    once: were that refused, a tap would go nowhere."""
    if not request.form.get("notify_accept") or not address or errors:
        return False
    if urlsplit(address).username is not None:
        errors["notify_accept"] = "This needs an access token, not a login in the server's address: a button never holds a password."
    elif not unchanged:
        try:
            for _ in notify.events(address, notify.open_token(ctx.secret_box, token), poll=True):
                break
        except jobs.JobError as exc:
            errors["notify_accept"] = f"{exc} Nothing was saved: the link above says how to allow it."
    return "notify_accept" not in errors


def _notify_token(ctx, errors, address, saved_address, saved_token):
    """The token to keep (encrypted): the one typed, else the saved one, but only for the same server."""
    typed = _field(errors, "notify_token", validation.parse_notify_token)
    if typed:
        if ctx.secret_box is None:
            errors["notify_token"] = "Set GARAGEBOOKS_ENCRYPTION_KEY first: the token is kept encrypted with it."
            return None
        return ctx.secret_box.encrypt(typed.encode()).decode()
    same_server = urlsplit(address or "")[:2] == urlsplit(saved_address or "")[:2]
    return saved_token if same_server else None


def _publish(ctx, title, message, done):
    """Send one notice now to the saved address, and say how it went, in words that never hold the address."""
    with ctx.connect() as conn:
        address, fmt = db.get_notify(conn)
        stored = db.get_notify_token(conn)
        app_url = db.get_settings(conn)["app_url"]
    if not address:
        return {"ok": False, "text": "Save an address first: there is nowhere to send it yet."}
    try:
        ctx.send_notice(address, fmt, title, message, tags=("white_check_mark",), priority="default",
                        link=notices.link_to(app_url, ("Open GarageBooks", "/settings/notifications")),
                        token=notify.open_token(ctx.secret_box, stored))
    except jobs.JobError as exc:
        return {"ok": False, "text": str(exc)}
    return {"ok": True, "text": done.format(host=notify.host_of(address))}


@routes.post("/settings/notifications")
def notifications_save(ctx):
    """Save the notification settings. A blank box keeps what is saved (the topic and token are never shown
    back); the Remove box clears it all. "Create the topic" also publishes the first message to it."""
    errors = {}
    fmt = _field(errors, "notify_format", validation.parse_notify_format)
    with ctx.connect() as conn:
        saved_address, saved_token = db.get_notify(conn)[0], db.get_notify_token(conn)
        address = token = None
        accept = False
        if not request.form.get("notify_clear"):
            address = _notify_address(errors, fmt, saved_address)
            if fmt == "ntfy":
                token = _notify_token(ctx, errors, address, saved_address, saved_token)
                accept = _notify_accept(ctx, errors, address, token, unchanged=db.get_notify_accept(conn)
                                        and (address, token) == (saved_address, saved_token))
        if errors:
            return render_notifications(ctx, errors=errors, fmt=fmt or "ntfy")
        db.save_notify(conn, address, fmt, token)
        db.save_notify_accept(conn, accept)
        if request.form.get("notify_kinds_shown"):
            on = set(request.form.getlist("notify_kind"))
            db.save_notify_off(conn, set(notices.KINDS) - on - {"teslamate"})
            db.save_notify_teslamate(conn, "teslamate" in on)
    ctx.log.info("notification settings saved: %s", "on (" + notify.host_of(address) + ")" if address else "off")
    if request.form.get("notify_create"):
        test = _publish(ctx, "GarageBooks topic ready", "GarageBooks will send its notices to this topic.",
                        "Saved. Topic created on {host}: subscribe to it in the ntfy app.")
        return render_notifications(ctx, test=test)
    return redirect(url_for("settings_notifications", msg="notify_saved"), 303)


@routes.post("/settings/notifications/test")
def notifications_test(ctx):
    """Send one notice now to the saved address."""
    test = _publish(ctx, "GarageBooks test notice", "If you can read this, notifications are working.",
                    "A test notice was sent to {host}. Check that it arrived.")
    return render_notifications(ctx, test=test)
