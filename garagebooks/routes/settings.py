"""Settings and notification settings."""


from flask import (redirect, render_template, request,
                   url_for)

from .. import ato, db, jobs, lease, notify, tax, validation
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


def render_settings(ctx, values, errors, status=None, notify_errors=None, notify_format=None, test=None, tax_values=None):
    """The Settings page. The notification address is a secret: the page is only told its host. `tax_values` is
    what a refused form sent for the tax table, shown back as it was."""
    with ctx.connect() as conn:
        address, saved_format = db.get_notify(conn)
        notify_teslamate = db.get_notify_teslamate(conn)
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
                                   "format": notify_format or saved_format, "formats": notify.FORMATS, "test": test,
                                   "teslamate": notify_teslamate},
                           ), status or (400 if errors or notify_errors else 200)


@routes.post("/settings/notifications")
def notifications_save(ctx):
    """Save the notification address and format. A blank address keeps the one saved (it is never shown
    back); the Remove box clears it."""
    errors = {}
    raw_format = request.form.get("notify_format", "")
    try:
        fmt = validation.parse_notify_format(raw_format)
    except ValueError as exc:
        fmt = None
        errors["notify_format"] = str(exc)
    try:
        address = validation.parse_notify_url(request.form.get("notify_url", ""))
    except ValueError as exc:
        address = None
        errors["notify_url"] = str(exc)
    if errors:
        with ctx.connect() as conn:
            values = db.get_settings(conn)
        return render_settings(ctx, values, {}, notify_errors=errors, notify_format=fmt or "ntfy")
    with ctx.connect() as conn:
        if request.form.get("notify_clear"):
            address = None
        elif address is None:
            address = db.get_notify(conn)[0]
        db.save_notify(conn, address, fmt)
        db.save_notify_teslamate(conn, request.form.get("notify_teslamate"))
    ctx.log.info("notification settings saved: %s", "on (" + notify.host_of(address) + ")" if address else "off")
    return redirect(url_for("settings", msg="notify_saved"), 303)


@routes.post("/settings/notifications/test")
def notifications_test(ctx):
    """Send one notice now to the saved address, and say how it went, in words that never hold the address."""
    with ctx.connect() as conn:
        address, fmt = db.get_notify(conn)
        values = db.get_settings(conn)
    if not address:
        test = {"ok": False, "text": "Save an address first: there is nowhere to send it yet."}
    else:
        try:
            ctx.send_notice(address, fmt, "GarageBooks test notice",
                        "If you can read this, notifications are working.", tags=("white_check_mark",))
            test = {"ok": True, "text": f"A test notice was sent to {notify.host_of(address)}. Check that it arrived."}
        except jobs.JobError as exc:
            test = {"ok": False, "text": str(exc)}
    return render_settings(ctx, values, {}, status=200, test=test)
