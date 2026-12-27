"""The claims provider's schedule (claims_schedule.py): its settings on Settings, Claims, and the check of the
sign-in when a new expense is started."""

from datetime import date

from flask import abort, jsonify, redirect, request, url_for

from .. import claims_schedule, db
from .claims import need_connector
from .registry import Routes

routes = Routes()

DAY_LIMITS = {"sync_days": 90, "status_days": 30}


def register(app, ctx):
    routes.install(app, ctx)

    def view():
        with ctx.connect() as conn:
            return db.get_claims_schedule(conn)
    app.jinja_env.globals["claims_schedule_view"] = view


@routes.post("/settings/claims/schedule")
def claims_schedule_save(ctx):
    need_connector(ctx)
    form = request.form
    fields = {key: form.get(key) == "1" for key in ("sync_on", "status_on", "signin_on_new")}
    try:
        for key, most in DAY_LIMITS.items():
            fields[key] = int(form.get(key, ""))
            if not 1 <= fields[key] <= most:
                raise ValueError
        fields["sync_next"] = date.fromisoformat(form["sync_next"]) if form.get("sync_next") else None
    except ValueError:
        abort(400, "Give whole numbers of days (1 to 90 for the sync, 1 to 30 for statuses) and a date.")
    with ctx.connect() as conn:
        db.save_claims_schedule(conn, **fields)
    return redirect(url_for("settings_claims", msg="claims_schedule_saved", _anchor="schedule"), 303)


@routes.post("/claims/session")
def claims_session_ensure(ctx):
    need_connector(ctx)
    return jsonify(state=claims_schedule.check_for_new_expense(ctx))
