"""Settings and notification settings."""


from urllib.parse import urlsplit

from flask import (redirect, render_template, request,
                   url_for)

from .. import ato, db, jobs, lease, llm, notify, tax, validation
from ..constants import MESSAGES, TAX_PEOPLE
from .registry import Routes
from .common import name_example, today_here

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


@routes.route("/settings", methods=["GET", "POST"])
def settings(ctx):
    values, errors = {}, {}
    tax_values = {}
    if request.method == "POST":
        for field in ("app_url", "grafana_url"):
            raw = request.form.get(field, "")
            values[field] = raw
            try:
                values[field] = validation.parse_url_setting(raw)
            except ValueError as exc:
                errors[field] = str(exc)
        raw = request.form.get("invoice_date_format", "")
        values["invoice_date_format"] = raw
        try:
            values["invoice_date_format"] = validation.parse_date_pattern(raw)
        except ValueError as exc:
            errors["invoice_date_format"] = str(exc)
        raw = request.form.get("invoice_name_format", "")
        values["invoice_name_format"] = raw
        try:
            values["invoice_name_format"] = validation.parse_name_format(raw)
        except ValueError as exc:
            errors["invoice_name_format"] = str(exc)
        with ctx.connect() as conn:
            tax_changes, tax_values, tax_errors = tax.parse_choices(request.form, db.tax_brackets(conn), today_here(ctx),
                                                                     TAX_PEOPLE)
        errors.update(tax_errors)
        values["lease_budgets"] = bool(request.form.get("lease_budgets"))
        raw = request.form.get("multi_amount", "max")
        values["multi_amount"] = raw
        try:
            values["multi_amount"] = validation.parse_multi_amount(raw)
        except ValueError as exc:
            errors["multi_amount"] = str(exc)
        if not errors:
            # The fields show the defaults as real text, so saving them unchanged means "default".
            date_pattern = values["invoice_date_format"]
            name_format = values["invoice_name_format"]
            with ctx.connect() as conn:
                db.save_settings(conn, values["app_url"], values["grafana_url"],
                                 None if date_pattern == validation.DEFAULT_DATE_PATTERN else date_pattern,
                                 None if name_format == validation.DEFAULT_NAME_FORMAT else name_format,
                                 values["multi_amount"], values["lease_budgets"])
                for (person, year), (lower, medicare) in tax_changes.items():
                    db.set_tax_choice(conn, person, year, lower, medicare)
            ctx.refresh_dashboard()         # the cost-after-tax panels appear and go with the tax brackets
            ctx.log.info("settings saved")
            return redirect(url_for("settings", msg="settings"), 303)
    else:
        with ctx.connect() as conn:
            values = db.get_settings(conn)
    return render_settings(ctx, values, errors, tax_values=tax_values)


def render_settings(ctx, values, errors, status=None, notify_errors=None, notify_format=None, test=None, tax_values=None,
                    ai=None):
    """The Settings page. The notification address is a secret: the page is only told its host. `tax_values` is
    what a refused form sent for the tax table, shown back as it was. `ai` is what the AI card's form sent or its
    test found (see ai_card); the API key is never shown, only whether one is saved."""
    with ctx.connect() as conn:
        ai = ai_card(ctx, db.get_llm(conn), **(ai or {}))
        address, saved_format = db.get_notify(conn)
        notify_teslamate = db.get_notify_teslamate(conn)
        has_token = bool(db.get_notify_token(conn))
        job_list = ctx.scheduler.status(conn)
        ev_rates = db.ev_charging_table(conn)
        rows, today = db.tax_brackets(conn), today_here(ctx)
        years = tax.settings_years(rows, today)
        people = TAX_PEOPLE if db.any_associate_lease(conn) else TAX_PEOPLE[:1]
        tax_rows = tax.settings_rows(rows, db.tax_choices(conn), {p: db.tax_positions(conn, p, years) for p in people},
                                     today, people)
    return render_template("settings.html", values=values, errors=errors, aliases=validation.NAME_ALIASES,
                           job_list=job_list, jobs_mode=ctx.jobs_mode, ev_rates=ev_rates, ev_source=ato.URLS["ev_charging"],
                           tax_rows=tax_rows, tax_people={p: tax.PEOPLE[p] for p in people}, tax_values=tax_values or {},
                           medicare=tax.MEDICARE, tax_field=tax.field, fbt_label=lease.fbt_label,
                           date_default=validation.DEFAULT_DATE_PATTERN, name_default=validation.DEFAULT_NAME_FORMAT,
                           multi_choices=validation.MULTI_AMOUNT_CHOICES, example=name_example(values),
                           message=MESSAGES.get(request.args.get("msg", "")),
                           notify={"host": notify.host_of(address) if address else None, "errors": notify_errors or {},
                                   "has_token": has_token, "can_encrypt": ctx.secret_box is not None,
                                   "sent": request.form if notify_errors else {},
                                   "format": notify_format or saved_format, "formats": notify.FORMATS, "test": test,
                                   "teslamate": notify_teslamate},
                           ai=ai,
                           ), status or (400 if errors or notify_errors or ai["errors"] else 200)


def ai_card(ctx, saved, errors=None, sent=None, test=None):
    """What the AI card shows: the saved provider and model (or what a refused form sent), whether a key is saved,
    and a test's outcome. Never the key."""
    shown = sent or saved
    return {"available": ctx.secret_box is not None, "providers": llm.PROVIDERS, "default_model": llm.DEFAULT_MODEL,
            "provider": shown.get("provider") or "", "model": shown.get("model") or llm.DEFAULT_MODEL,
            "has_key": bool(saved["api_key"]), "errors": errors or {}, "test": test}


@routes.post("/settings/ai")
def ai_save(ctx):
    """Save the AI card. A blank API key keeps the saved one; the Remove box clears it (and turns reading off)."""
    errors, sent = {}, {"provider": request.form.get("llm_provider", ""), "model": request.form.get("llm_model", "")}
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
            return render_settings(ctx, db.get_settings(conn), {}, ai={"errors": errors, "sent": sent})
        db.save_llm(conn, None if clear else provider, model, key)
    ctx.log.info("AI reading saved: %s", f"on ({provider}, {model or llm.DEFAULT_MODEL})" if provider and not clear else "off")
    return redirect(url_for("settings", msg="ai_saved", _anchor="ai"), 303)


@routes.post("/settings/ai/test")
def ai_test(ctx):
    """Ask the provider which models the saved key may use (no document is sent), and say whether the chosen one is
    among them."""
    with ctx.connect() as conn:
        saved, values = db.get_llm(conn), db.get_settings(conn)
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
    return render_settings(ctx, values, {}, status=200, ai={"test": test})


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
    if not address:
        return {"ok": False, "text": "Save an address first: there is nowhere to send it yet."}
    try:
        ctx.send_notice(address, fmt, title, message, tags=("white_check_mark",), priority="default",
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
        if not request.form.get("notify_clear"):
            address = _notify_address(errors, fmt, saved_address)
            if fmt == "ntfy":
                token = _notify_token(ctx, errors, address, saved_address, saved_token)
        if errors:
            values = db.get_settings(conn)
            return render_settings(ctx, values, {}, notify_errors=errors, notify_format=fmt or "ntfy")
        db.save_notify(conn, address, fmt, token)
        db.save_notify_teslamate(conn, request.form.get("notify_teslamate"))
        values = db.get_settings(conn)
    ctx.log.info("notification settings saved: %s", "on (" + notify.host_of(address) + ")" if address else "off")
    if request.form.get("notify_create"):
        test = _publish(ctx, "GarageBooks topic ready", "GarageBooks will send its notices to this topic.",
                        "Saved. Topic created on {host}: subscribe to it in the ntfy app.")
        return render_settings(ctx, values, {}, status=200, test=test)
    return redirect(url_for("settings", msg="notify_saved"), 303)


@routes.post("/settings/notifications/test")
def notifications_test(ctx):
    """Send one notice now to the saved address."""
    test = _publish(ctx, "GarageBooks test notice", "If you can read this, notifications are working.",
                    "A test notice was sent to {host}. Check that it arrived.")
    with ctx.connect() as conn:
        values = db.get_settings(conn)
    return render_settings(ctx, values, {}, status=200, test=test)
