"""Claims: sending an expense to the salary packaging provider, and the Claims page (history, sync, sign-in)."""

import contextlib
import functools
import json
import re
import threading
from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from flask import (abort, jsonify, redirect, render_template, request,
                   url_for)

from .. import claims as claim_lib, code_email, db, jobs, notices, onedrive, storage, tax
from ..constants import MESSAGES
from .registry import Routes
from .common import car_or_404, local_day, or_404
from .declarations import claims_view as declarations_view
from .expenses import list_context, list_view, load_or_404
from .stores import access_token, store_for

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)
    app.jinja_env.globals["claims_code_choice"] = lambda: claims_code_choice(ctx)
    ctx.mail_code_tried = set()   # (since, email id) already sent to the connector: a wrong code is not sent again
    ctx.mail_code_noted = set()   # (since, emails, from the expected sender) already logged as "no code found"


def need_connector(ctx):
    or_404(ctx.connector)


def claim_problem(ctx, conn, row):
    """Why this expense can't be claimed now (a sentence for the page), or None."""
    if row["claim_provider_id"]:
        ref = f" (reference {row['claim_reference']})" if row["claim_reference"] else ""
        return f"This expense has already been claimed{ref}."
    if row["provider_matched"]:
        return "This expense has already been claimed: a payment from the provider matches it."
    day = local_day(ctx, row)
    reason = claim_lib.block_reason(row["budget_pool"], row["amount"],
                                    claim_lib.covered(db.lease_spans(conn), row["car_id"], day),
                                    claim_lib.covered(db.per_km_spans(conn), row["car_id"], day))
    if reason:
        return f"This expense can't be claimed: {reason}."
    return None


def claim_invoice(ctx, row):
    """-> (INVOICE object or None, blocking message or None, notice or None) for an expense's invoice file:
    read from the invoice folder, or downloaded from OneDrive (with OneDrive's own sign-in) when the expense
    keeps the file's OneDrive address. Any other link (an email in the mailbox, a web page) isn't a file this
    app can send."""
    too_large = "The invoice file is too large to send (the limit is 10 MB)."
    if row["invoice_url"] and onedrive.is_drive_url(row["invoice_url"]):
        store = store_for(ctx, "onedrive")
        if store is None:
            return None, ("This expense's invoice is in OneDrive, which isn't set up here "
                          "(GARAGEBOOKS_ENCRYPTION_KEY), so it can't be sent."), None
        try:
            name, content = store.fetch(row["invoice_url"], max_bytes=claim_lib.MAX_INVOICE_BYTES)
        except onedrive.TooLarge:
            return None, too_large, None
        except storage.StorageError as exc:
            ctx.log.warning("claim: the OneDrive invoice of expense %s couldn't be read: %s", row["id"], exc.user_message)
            return None, exc.user_message, None
        return claim_lib.invoice_payload(name, content), None, None
    if row["invoice_path"] and ctx.local is not None:
        try:
            content = ctx.local.download(row["invoice_path"])
        except storage.StorageError as exc:
            return None, exc.user_message, None
        if len(content) > claim_lib.MAX_INVOICE_BYTES:
            return None, too_large, None
        name = row["invoice_path"].rsplit("/", 1)[-1]
        return claim_lib.invoice_payload(name, content), None, None
    if row["invoice_path"] or row["invoice_url"]:
        return None, ("This expense's invoice is only a link, which can't be sent from here: attach the "
                      "invoice file first (Edit, then choose the PDF), then claim it."), None
    return None, None, "No invoice is attached to this expense. The provider will probably want one."


def render_claim(ctx, row, fields, method, status=200, **extra):
    context = {"errors": [], "preview": None, "needs": [], "signin": False, "error": None, "blocked": None,
               "notice": None, **extra}
    return render_template("claim.html", expense=row, fields=fields, method=method, view=list_view(ctx),
                           renewable=row["budget_pool"] == claim_lib.RENEWAL_POOL,
                           renewal_labels=claim_lib.RENEWAL_FIELD_LABELS, **context), status


def claim_method(ctx, row, asked):
    """How this expense goes to the provider. Only a registration has the choice: what was chosen on the page,
    else what its lease says (the provider renews it, or the owner pays and claims it back)."""
    if row["budget_pool"] != claim_lib.RENEWAL_POOL:
        return "reimburse"
    if asked in claim_lib.METHODS:
        return asked
    day = local_day(ctx, row)
    with ctx.connect() as conn:
        renewed = any(x["rego_renewed_by_provider"] and x["start_date"] <= day <= x["end_date"]
                      for x in db.car_leases(conn, row["car_id"]))
    return "renewal" if renewed else "reimburse"


def clean_for(method, form):
    return claim_lib.clean_renewal_fields(form) if method == "renewal" else claim_lib.clean_fields(form)


def refusal(method, reply):
    if method == "renewal" and reply.status == 404:
        return ("This claims connector can't send a registration renewal request: update it, or choose to claim "
                "the registration back instead. Nothing was sent.")
    return reply.error


def clean_preview(body):
    """What the preview page shows of the connector's answer, as plain, bounded values."""
    as_list = lambda key: [t for t in (claim_lib.text(x) for x in (body.get(key) or [])[:20]) if t]  # noqa: E731
    return {"provider": claim_lib.text(body.get("provider"), 100), "kind": claim_lib.text(body.get("kind"), 100),
            "car": claim_lib.text(body.get("car"), 200), "amount": claim_lib.number(body.get("amount")),
            "gst": claim_lib.number(body.get("gst")), "ex_gst": claim_lib.number(body.get("ex_gst")),
            "summary": as_list("summary"), "warnings": as_list("warnings"),
            "declaration": claim_lib.declaration_text(body.get("declaration"))}


def claim_context(ctx, expense_id):
    """The expense, or a page explaining why it can't be claimed: -> (row, None) or (None, response)."""
    with ctx.connect() as conn:
        row = load_or_404(conn, expense_id)
        why = claim_problem(ctx, conn, row)
    if why:
        return None, (render_template("error.html", title="Can't claim this expense", text=why), 400)
    return row, None


def preview_page(ctx, expense_id, asked, fields=None, errors=(), first_visit=False, status=200):
    row, refused = claim_context(ctx, expense_id)
    if refused:
        return refused
    method = claim_method(ctx, row, asked)
    fields = fields or {}
    if first_visit:
        # What the expense already holds starts the claim's fields. Only the first time the page opens: after
        # that the form's own values count (an owner who clears the GST leaves it to the provider).
        fields = {**claim_lib.stored_fields(row, method), **fields}
    invoice, blocked, notice = claim_invoice(ctx, row)
    if blocked:
        return render_claim(ctx, row, fields, method, blocked=blocked, errors=errors)
    ask = ctx.connector.renewal_preview if method == "renewal" else ctx.connector.preview
    show = functools.partial(functools.partial(render_claim, ctx), row, fields, method, status=status, notice=notice, errors=errors)
    try:
        reply = ask(claim_lib.expense_payload(row, local_day(ctx, row), fields), invoice)
    except claim_lib.ConnectorError as exc:
        return show(error=exc.user_message)
    if reply.ok:
        return show(preview=clean_preview(reply.body))
    if reply.needs_signin:
        return show(signin=True)
    if reply.needs_fields:
        return show(needs=reply.needs_fields)
    return show(error=refusal(method, reply))


@routes.get("/<int:expense_id>/claim")
def claim_page(ctx, expense_id):
    need_connector(ctx)
    return preview_page(ctx, expense_id, request.args.get("method"), first_visit=True)


@routes.post("/<int:expense_id>/claim")
def claim_preview(ctx, expense_id):
    need_connector(ctx)
    row, refused = claim_context(ctx, expense_id)
    if refused:
        return refused
    method = claim_method(ctx, row, request.form.get("method"))
    fields, errors = clean_for(method, request.form)
    if errors:
        return render_claim(ctx, row, fields, method, errors=errors, status=400)
    return preview_page(ctx, expense_id, method, fields)


@routes.post("/<int:expense_id>/claim/submit")
def claim_submit(ctx, expense_id):
    need_connector(ctx)
    row, refused = claim_context(ctx, expense_id)
    if refused:
        return refused
    method = claim_method(ctx, row, request.form.get("method"))
    if request.form.get("method", method) != method:      # a renewal asked of an expense that can't have one
        abort(400)
    fields, errors = clean_for(method, request.form)
    if errors:
        return render_claim(ctx, row, fields, method, errors=errors, status=400)
    if method == "renewal" and request.form.get("accept_declaration") != "1":
        return preview_page(ctx, expense_id, method, fields, status=400,
                            errors=["Nothing was sent: read and accept the declaration first."])
    invoice, blocked, notice = claim_invoice(ctx, row)
    if blocked:
        return render_claim(ctx, row, fields, method, blocked=blocked)
    send = ctx.connector.renewal_submit if method == "renewal" else ctx.connector.submit
    try:
        reply = send(claim_lib.expense_payload(row, local_day(ctx, row), fields), invoice)
    except claim_lib.ConnectorError as exc:
        return render_claim(ctx, row, fields, method, error=exc.user_message, notice=notice)
    if reply.needs_signin:
        return render_claim(ctx, row, fields, method, signin=True, notice=notice)
    if reply.needs_fields:
        return render_claim(ctx, row, fields, method, needs=reply.needs_fields, notice=notice)
    provider_id = claim_lib.text(reply.body.get("provider_id"), 200)
    if not reply.ok:
        return render_claim(ctx, row, fields, method, error=refusal(method, reply), notice=notice)
    if not provider_id:
        ctx.log.error("claims connector accepted expense %s without a provider_id", expense_id)
        return render_claim(ctx, row, fields, method, error="The connector accepted the claim but didn't say which one it "
                            "is, so it couldn't be recorded. Check the provider's own site before trying again.",
                            notice=notice, status=502)
    reference = claim_lib.text(reply.body.get("reference"), 200)
    health = {}
    with contextlib.suppress(claim_lib.ConnectorError):
        health = ctx.connector.health().body
    provider = claim_lib.text(health.get("provider"), 100) or claim_lib.text(reply.body.get("provider"), 100) or "provider"
    # A renewal's fields (the licence number, the payment references) are sent and never kept: only how it went.
    kept_fields = {"method": "renewal"} if method == "renewal" else fields
    with ctx.connect() as conn:
        stored = db.add_claim(conn, expense_id, {
            "provider": provider, "provider_id": provider_id, "reference": reference,
            "status": claim_lib.text(reply.body.get("status"), 200)
            or ("Renewal requested" if method == "renewal" else None),
            "amount": claim_lib.number(reply.body.get("amount")) or row["amount"],
            "gst": claim_lib.number(kept_fields.get("gst")),
            "fields": json.dumps(kept_fields) if kept_fields else None})
        db.rematch(conn, ctx.tz, claim_lib.match_by_figures)
    ctx.log.info("expense %s claimed (provider reference recorded: %s)", expense_id, bool(reference))
    if not stored:
        ctx.log.warning("expense %s was claimed twice at once; the first record was kept", expense_id)
    said = "renewal_requested" if method == "renewal" else "claimed"
    return redirect(url_for("index", **list_view(ctx), msg=said, ref=reference or ""), 303)


@routes.post("/<int:expense_id>/claim/forget")
def claim_forget(ctx, expense_id):
    need_connector(ctx)
    with ctx.connect() as conn:
        or_404(db.delete_claim(conn, expense_id))
        db.rematch(conn, ctx.tz, claim_lib.match_by_figures)
    ctx.log.info("claim record for expense %s removed", expense_id)
    return redirect(url_for("index", **list_view(ctx), msg="claim_forgotten"), 303)


def provider_status(ctx):
    """-> {state: 'signed_in'|'signed_out'|'unreachable', provider, message, refused, checked}: asked of the
    connector now, briefly. `refused`: it holds a session the provider no longer accepts; `checked`: when it last
    looked, and `expires`: when its login ends (aware datetimes), if it says."""
    try:
        reply = ctx.connector.health(timeout=5)
    except claim_lib.ConnectorError as exc:
        return {"state": "unreachable", "provider": None, "message": exc.user_message}
    if not reply.ok:
        return {"state": "unreachable", "provider": None, "message": reply.error}
    saved = reply.body.get("session_saved") is True
    # The connector checks the saved session about daily: false is a session the provider no longer accepts.
    refused = saved and reply.body.get("session_valid") is False
    try:
        checked = datetime.fromisoformat(str(reply.body.get("session_checked_at") or ""))
    except ValueError:
        checked = None
    try:
        expires = datetime.fromisoformat(str(reply.body.get("session_expires") or ""))
    except ValueError:
        expires = None
    return {"state": "signed_in" if saved and not refused else "signed_out", "message": None, "refused": refused,
            "checked": checked if checked and checked.tzinfo else None,
            "expires": expires if expires and expires.tzinfo else None,
            "provider": claim_lib.text(reply.body.get("provider"), 100)}


def render_claims(ctx, status=200, notice=None):
    """The claims ledger: the All page's expense list with where each expense stands on claiming, the provider's
    transaction history beside it, and the odometer declarations. Without a claims connector there are only the
    declarations, and no page at all until they are set up."""
    linked = ctx.connector is not None
    with ctx.connect() as conn:
        declared = declarations_view(ctx, conn)
    if not linked and not declared["in_use"]:
        abort(404)
    context = {"connector": linked, "declared": declared, "notice": notice,
               "said": request.args.get("declared", "")[:300], "message": MESSAGES.get(request.args.get("msg", ""))}
    if not linked:
        return render_template("claims.html", **context), status
    view = list_view(ctx)
    tx = request.args.get("tx") if request.args.get("tx") in ("matched", "unmatched", "per_km", "other") else None
    with ctx.connect() as conn:
        page = list_context(ctx, conn, view, ledger=True)
        start = date.fromisoformat(view["from"]) if view.get("from") else None
        end = date.fromisoformat(view["to"]) if view.get("to") else None
        transactions = db.transaction_rows(conn, view.get("car"), start, end, tx)
        synced = db.last_synced(conn)
        sync = db.sync_state(conn)
    provider = provider_status(ctx)
    problem = request.args.get("problem", "")[:300] if request.args.get("msg") == "claims_problem" else None
    return render_template("claims.html", **page, **context, ledger=True, transactions=transactions, tx=tx,
                           synced=synced, status=provider, sync=sync, problem=problem,
                           tx_link=lambda key: url_for("claims_page", **{**view, "tx": key}),
                           signin=provider["state"] == "signed_out" or request.args.get("msg") == "claims_signin"
                           or (not sync["running"] and sync["outcome"] == "signin")), status


@routes.get("/claims")
def claims_page(ctx):
    return render_claims(ctx)


def connector_cars(conn):
    """The cars as the connector is told of them, so it can say which each row is for."""
    return [{"id": c["id"], "name": c["name"], "make": c["make"], "model": c["model"]} for c in db.cars(conn)]


def do_sync(ctx, since, cars):
    """Fetch the provider's history from `since` through the connector, keep it, and line it up with the
    expenses. -> (outcome, message): 'synced', 'signin' or 'problem' with why."""
    try:
        reply = ctx.connector.transactions(cars, since=since)
    except claim_lib.ConnectorError as exc:
        return "problem", exc.user_message
    if reply.needs_signin:
        return "signin", None
    if not reply.ok:
        return "problem", reply.error
    car_ids = {c["id"] for c in cars}
    items = reply.body.get("transactions")
    rows = [r for r in (claim_lib.clean_transaction(i, car_ids)
                        for i in (items if isinstance(items, list) else [])[:claim_lib.MAX_TRANSACTIONS]) if r]
    claims = reply.body.get("claims")
    lines = [r for r in (claim_lib.clean_claim_line(i, car_ids)
                         for i in (claims if isinstance(claims, list) else [])[:claim_lib.MAX_TRANSACTIONS]) if r]
    provider = claim_lib.text(reply.body.get("provider"), 100) or "Claims connector"
    with ctx.connect() as conn:
        db.save_transactions(conn, provider, rows, since)
        db.save_claim_lines(conn, provider, lines, since)
        db.rematch(conn, ctx.tz, claim_lib.match_by_figures)
    sync_deductions(ctx, since, cars)
    sync_budgets(ctx, cars)
    sync_balance(ctx)
    return "synced", None


def keep_balance(ctx, reply):
    """Keep what the provider says can be reimbursed now, for the top of the Claims page."""
    amount = claim_lib.number(reply.body.get("available_reimbursement"))
    if amount is not None:
        with ctx.connect() as conn:
            db.save_claims_schedule(conn, balance=amount, balance_at=datetime.now(UTC))


def sync_balance(ctx):
    """Read the balance with a sync. Optional, as the deductions are."""
    try:
        reply = ctx.connector.balance()
    except claim_lib.ConnectorError as exc:
        ctx.log.warning("the balance wasn't read: %s", exc.user_message)
        return
    if reply.ok:
        keep_balance(ctx, reply)
    else:
        ctx.log.info("the balance wasn't read: the connector answered %s", reply.status)


def clean_deductions(reply, cars):
    items = reply.body.get("deductions")
    car_ids = {c["id"] for c in cars}
    return [r for r in (claim_lib.clean_deduction(i, car_ids)
                        for i in (items if isinstance(items, list) else [])[:claim_lib.MAX_TRANSACTIONS]) if r]


def sync_deductions(ctx, since, cars):
    """Keep the salary taken for the leases too. The call is optional: a connector without it, or one that can't
    answer just now, leaves what was kept and the sync still counts."""
    with ctx.connect() as conn:
        start = db.deductions_since(conn, since)
    if start is None:
        return
    try:
        reply = ctx.connector.deductions(cars, since=start)
    except claim_lib.ConnectorError as exc:
        ctx.log.warning("the salary deductions weren't read: %s", exc.user_message)
        return
    if not reply.ok:
        ctx.log.info("the salary deductions weren't read: the connector answered %s", reply.status)
        return
    with ctx.connect() as conn:
        db.save_deductions(conn, clean_deductions(reply, cars), start)


def sync_budgets(ctx, cars):
    """Keep the leases' yearly budgets up with the provider's, when budgets are tracked. Optional, as the
    deductions are."""
    with ctx.connect() as conn:
        if not db.lease_budgets_on(conn):
            return
    try:
        reply = ctx.connector.budgets(cars)
    except claim_lib.ConnectorError as exc:
        ctx.log.warning("the budgets weren't read: %s", exc.user_message)
        return
    if not reply.ok:
        ctx.log.info("the budgets weren't read: the connector answered %s", reply.status)
        return
    items = reply.body.get("budgets")
    car_ids = {c["id"] for c in cars}
    rows = [r for r in (claim_lib.clean_budget(i, car_ids)
                        for i in (items if isinstance(items, list) else [])[:claim_lib.MAX_TRANSACTIONS]) if r]
    with ctx.connect() as conn:
        db.apply_budgets(conn, rows, datetime.now(ZoneInfo(ctx.tz)).date())


def finish_sync(ctx, since, cars):
    try:
        outcome, message = do_sync(ctx, since, cars)
    except Exception:  # noqa: BLE001 - this may be a thread: whatever went wrong is recorded, not lost
        ctx.log.exception("syncing the provider's history failed")
        outcome, message = "problem", "The sync failed. The app's log says why."
    with ctx.connect() as conn:
        db.end_sync(conn, outcome, message)
    return outcome, message


def watch_claims(ctx, conn):
    """The `claims_watch` job: look at the provider's history when an expense saved since the last look could be
    claimed, so it is known whether the provider already holds a claim for it (the notice, notices.claimable_notices,
    waits for that). Nothing new to look for, no sign-in, or a sync already running: it does nothing and says so.
    -> a few words for the Settings page; raises jobs.JobError when the sync fails."""
    if ctx.connector is None:
        return "off"
    looked = db.history_looked_at(conn)
    fresh = [r for r in db.recent_unclaimed(conn, notices.CLAIMABLE_DAYS) if looked is None or r["created_at"] >= looked]
    if not claim_lib.ready_ids(fresh, db.lease_spans(conn), db.per_km_spans(conn), ZoneInfo(ctx.tz)):
        return "nothing new to look for"
    if provider_status(ctx)["state"] != "signed_in":
        return "the provider is not signed in: the history can't be looked at"
    cars = connector_cars(conn)
    since = db.history_since(conn, ctx.tz, datetime.now(ZoneInfo(ctx.tz)).date())
    with ctx.connect() as own:         # its own transaction: the sync's state is seen by the Claims page while it runs
        if not db.begin_sync(own, since):
            return "a sync is already running"
    outcome, message = finish_sync(ctx, since, cars)
    if outcome != "synced":
        raise jobs.JobError(message or "The provider needs signing in again.")
    return "synced"


PROVIDER_CHECKS = (("posttax", "Post-tax contribution", "posttax_payment"), ("gst", "GST on the contribution", None),
                   ("pretax", "Pre-tax lease payment", "pretax_payment"), ("fee", "Provider's admin fee", "admin_fee"))


@routes.get("/cars/<int:car_id>/provider-check")
def provider_check(ctx, car_id):
    """A lease's figures against the salary the provider really took: the latest pay date beside the lease form,
    and the totals by income year. Asked of the connector now; nothing is stored."""
    need_connector(ctx)
    car = car_or_404(ctx, car_id)
    with ctx.connect() as conn:
        leases = db.car_leases(conn, car_id)
        cars = connector_cars(conn)
    page = {"car": car, "leases": leases, "problem": None, "signin": False, "years": [], "pay": None, "checks": [], "compare": []}
    if not leases:
        return render_template("provider_check.html", **page)
    try:
        start = min(row["start_date"] for row in leases)
        reply = ctx.connector.deductions(cars, since=start)
    except claim_lib.ConnectorError as exc:
        return render_template("provider_check.html", **{**page, "problem": exc.user_message})
    if reply.needs_signin:
        return render_template("provider_check.html", **{**page, "signin": True})
    if reply.status == 404:
        return render_template("provider_check.html", **{**page, "problem": "The claims connector doesn't offer the salary deductions yet: update it."})
    if not reply.ok:
        return render_template("provider_check.html", **{**page, "problem": reply.error})
    rows = clean_deductions(reply, cars)
    with ctx.connect() as conn:
        db.save_deductions(conn, rows, start)
        actual = db.lease_years(conn, car_id)
        form = {(r["lease_id"], r["income_year"]): r for r in db.lease_years(conn, car_id, use_actual=False)}
    page["compare"] = [{"actual": r, "form": form[r["lease_id"], r["income_year"]]} for r in actual if r["actual_pays"]]
    mine = [r for r in rows if r["car_id"] == car_id and r["code"] == "LEASE" and r["tax"]]
    years = []
    for year in sorted({tax.income_year(r["day"]) for r in mine}):
        days = sorted({r["day"] for r in mine if tax.income_year(r["day"]) == year})
        totals = [claim_lib.provider_pay(rows, car_id, d) for d in days]
        years.append({"year": year, "pays": len(days), **{k: sum((t[k] for t in totals), Decimal("0.00")) for k in totals[0]}})
    if mine:
        day = max(r["day"] for r in mine)
        held = next((row for row in leases if row["start_date"] <= day <= row["end_date"]), None)
        provider = claim_lib.provider_pay(rows, car_id, day)
        checks = []
        for key, label, column in PROVIDER_CHECKS:
            form = (held[column] if column else (held["posttax_payment"] / 11).quantize(Decimal("0.01"))) if held else None
            checks.append({"key": key, "label": label, "provider": provider[key], "form": form,
                           "difference": None if form is None else provider[key] - form})
        page.update(pay=day, checks=checks)
    return render_template("provider_check.html", **{**page, "years": years})


@routes.post("/claims/sync")
def claims_sync(ctx):
    """Fetch the provider's history. The provider's site is slow, so this starts the sync and returns: the
    page shows it running and updates itself. Only what is new since the last sync is fetched, unless asked
    for everything (full=1)."""
    need_connector(ctx)
    with ctx.connect() as conn:
        cars = connector_cars(conn)
        since = db.history_since(conn, ctx.tz, datetime.now(ZoneInfo(ctx.tz)).date(), full=request.form.get("full") == "1")
        if not db.begin_sync(conn, since):
            return redirect(url_for("claims_page", msg="claims_sync_running"), 303)
    if ctx.app.testing:                       # the tests want the answer now; the real app never makes a person wait
        outcome, message = finish_sync(ctx, since, cars)
        if outcome == "synced":
            return redirect(url_for("claims_page", msg="claims_synced"), 303)
        if outcome == "signin":
            return redirect(url_for("claims_page", msg="claims_signin"), 303)
        return redirect(url_for("claims_page", msg="claims_problem", problem=message), 303)
    threading.Thread(target=functools.partial(finish_sync, ctx), args=(since, cars), daemon=True, name="claims-sync").start()
    return redirect(url_for("claims_page", msg="claims_sync_started"), 303)   # no message: the running notice says it


@routes.get("/claims/sync/status")
def claims_sync_status(ctx):
    need_connector(ctx)
    with ctx.connect() as conn:
        state = db.sync_state(conn)
    return jsonify(running=bool(state["running"]), outcome=state["outcome"], message=state["message"])


@routes.post("/claims/refresh")
def claims_refresh(ctx):
    """Ask the connector where each unpaid claim has got to, and keep what it says."""
    need_connector(ctx)
    with ctx.connect() as conn:
        waiting = [r["provider_id"] for r in db.claim_rows(conn) if r["paid_date"] is None]
    if not waiting:
        return redirect(url_for("claims_page", msg="claims_none"), 303)
    outcome, message = check_statuses(ctx, waiting)
    if outcome == "signin":
        return redirect(url_for("claims_page", msg="claims_problem", problem="Sign in to the provider first: "
                                "open a claim and use Sign in there, then refresh again."), 303)
    if outcome == "problem":
        return redirect(url_for("claims_page", msg="claims_problem", problem=message), 303)
    return redirect(url_for("claims_page", msg="claims_refreshed"), 303)


def check_statuses(ctx, waiting):
    """Ask where these claims have got to and keep the answer. -> (outcome, words): 'checked', 'signin' or 'problem'."""
    try:
        reply = ctx.connector.status(waiting)
    except claim_lib.ConnectorError as exc:
        return "problem", exc.user_message
    if reply.needs_signin:
        return "signin", "The provider needs signing in again."
    if not reply.ok:
        return "problem", reply.error
    with ctx.connect() as conn:
        for item in reply.body.get("claims") or []:
            if not isinstance(item, dict) or not claim_lib.text(item.get("provider_id"), 200):
                continue
            provider_id = claim_lib.text(item["provider_id"], 200)
            status = claim_lib.text(item.get("status"), 200)
            if status is None:           # not found, or an error for this one: keep what we know
                db.touch_claim_check(conn, provider_id)
                continue
            try:
                paid = date.fromisoformat(item["paid_date"]) if item.get("paid_date") else None
            except (TypeError, ValueError):
                paid = None
            db.save_claim_status(conn, provider_id, status, claim_lib.text(item.get("reference"), 200),
                                 claim_lib.number(item.get("approved_amount")), paid)
    return "checked", f"{len(waiting)} claim status{'' if len(waiting) == 1 else 'es'} checked"


def signin_view(body):
    """The sign-in state of a /v1/health answer, cleaned: only what the page shows."""
    signin = body.get("signin") if isinstance(body.get("signin"), dict) else {}
    state = signin.get("state") if signin.get("state") in claim_lib.SIGNIN_STATES else "idle"
    out = {"state": state}
    for key in ("message", "error"):
        if claim_lib.text(signin.get(key), 500):
            out[key] = claim_lib.text(signin[key], 500)
    return out


def connector_json(call):
    """Run a connector call for the sign-in script: its answer, or the reason it didn't come."""
    try:
        reply = call()
    except claim_lib.ConnectorError as exc:
        return None, (jsonify(ok=False, error=exc.user_message), 502)
    if reply.status != 200:
        return None, (jsonify(ok=False, error=reply.error), 502)
    return reply, None


def claims_code_choice(ctx):
    """-> {channel, mail_from, mail_connected, mail_available}: what the sign-in card shows (see code_from_mailbox)."""
    with ctx.connect() as conn:
        channel, mail_from = db.get_claims_code(conn)
        connected = bool(ctx.mailbox and (db.onedrive_account(conn) or {}).get("mail_refresh_token"))
    with ctx.connect() as conn:
        delete = db.get_claims_code_delete(conn)
        reconnect = connected and code_email.wanted(ctx, conn) and not code_email.granted(db.onedrive_account(conn))
    return {"channel": channel, "mail_from": claim_lib.mail_word(mail_from), "mail_connected": connected,
            "delete": delete, "reconnect": reconnect,
            "mail_available": ctx.mailbox is not None}


def note_no_code(ctx, since, recent, hint):
    """Log, once for each change, why the Inbox gave no code: how many emails came since the code was asked for
    and how many of them were from the expected sender. Counts only: never an address, subject or text."""
    seen = (since, len(recent), sum(claim_lib.mail_from_sender(m, hint) for m in recent))
    if seen in ctx.mail_code_noted:
        return
    ctx.mail_code_noted.add(seen)
    if not recent:
        ctx.log.info("sign-in code: no emails in the Inbox since the code was asked for")
    else:
        ctx.log.info("sign-in code: %d emails in the Inbox since the code was asked for, %d from the expected sender, "
                     "none with exactly one six-digit number", seen[1], seen[2])


def code_from_mailbox(ctx, signin):
    """When the sign-in card chose email and the mailbox is connected, look in its Inbox for the provider's code
    (an email after the connector's `since` whose sender or subject mentions the chosen word, default smart)
    and send it on. True when one was sent. A mailbox that can't be read is logged and left alone: the page still
    asks for the code."""
    since = signin.get("since") if isinstance(signin, dict) else None
    if not (since and ctx.mailbox):
        return False
    try:
        with ctx.connect() as conn:
            channel, hint = db.get_claims_code(conn)
            hint = claim_lib.mail_word(hint)
            if channel != "email" or not (db.onedrive_account(conn) or {}).get("mail_refresh_token"):
                return False
        token = access_token(ctx, mail=True)
        floor = datetime.fromisoformat(since) - claim_lib.MAIL_CLOCK_SLACK
        recent = ctx.mailbox.recent(token, "inbox", floor)
        previews = {m.get("id"): str(m.get("bodyPreview") or "") for m in recent}
        # the preview is the start of the text: usually the whole code email; open it only when it has no code
        found = claim_lib.code_from_mail(
            recent, since, hint, lambda mid: previews[mid] if claim_lib.CODE_IN_TEXT.search(previews[mid])
            else ctx.mailbox.message(token, mid)["text"])
        if not found:
            note_no_code(ctx, since, recent, hint)
            return False
        if (since, found[0]) in ctx.mail_code_tried:
            return False
        ctx.mail_code_tried.add((since, found[0]))
        with ctx.connect() as conn:
            db.save_claims_schedule(conn, code_email=found[0])     # deleted once the provider accepts the code
        reply = ctx.connector.signin_code(found[1])
    except (onedrive.OneDriveError, claim_lib.ConnectorError, ValueError) as exc:
        ctx.log.warning("sign-in code from the mailbox: %s", type(exc).__name__)   # never the email or the code
        return False
    ctx.log.info("sign-in code read from the mailbox and sent to the connector")
    return reply.status == 200


@routes.get("/claims/signin/status")
def claims_signin_status(ctx):
    need_connector(ctx)
    reply, failed = connector_json(ctx.connector.health)
    if failed:
        return failed
    view = signin_view(reply.body)
    if view["state"] in ("signed_in", "failed"):
        code_email.finish(ctx, view["state"] == "signed_in")
    from_mailbox = view["state"] == "code_needed" and code_from_mailbox(ctx, reply.body.get("signin"))
    if from_mailbox:
        view = {"state": "checking", "message": "Found the provider's email and sent its code. Waiting for the provider to accept it."}
    return jsonify(ok=True, provider=claim_lib.text(reply.body.get("provider"), 100), signin=view,
                   mail_connected=claims_code_choice(ctx)["mail_connected"], from_mailbox=bool(from_mailbox))


@routes.post("/claims/signin")
def claims_signin(ctx):
    need_connector(ctx)
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    with ctx.connect() as conn:
        channel, mail_from = db.get_claims_code(conn)
        channel = data.get("channel", channel)
        mail_from = data.get("mail_from", mail_from)
        if channel not in ("sms", "email") or not isinstance(mail_from, str) or len(mail_from.strip()) > 200:
            return jsonify(ok=False, error="Choose SMS or email, and give the word in 200 characters or fewer."), 400
        db.save_claims_code(conn, channel, mail_from.strip())
    code_email.finish(ctx, False)      # a new sign-in: whatever the last one was sent stays in the mailbox
    reply, failed = connector_json(lambda: ctx.connector.signin(channel))
    if failed:
        return failed
    return jsonify(ok=True, state=signin_view({"signin": {"state": reply.body.get("state")}})["state"])


@routes.post("/claims/signin/code")
def claims_signin_code(ctx):
    need_connector(ctx)
    data = request.get_json(silent=True)
    code = (data if isinstance(data, dict) else request.form).get("code")
    if not isinstance(code, str) or not re.fullmatch(r"[0-9A-Za-z -]{1,20}", code.strip()):
        return jsonify(ok=False, error="Enter the code exactly as the provider sent it."), 400
    reply, failed = connector_json(lambda: ctx.connector.signin_code(code.strip()))
    if failed:
        return failed
    return jsonify(ok=True, state=signin_view({"signin": {"state": reply.body.get("state")}})["state"])
