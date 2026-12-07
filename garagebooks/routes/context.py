"""What the routes share: the settings and services `create_app` builds once, handed to every view."""

from types import SimpleNamespace


class Context(SimpleNamespace):
    """The application context: one per app, given to each route module's `register` and from there to the
    views that name it as their first argument (`ctx`).

    Set by `create_app` (see wiring.py):
      app, log, tz            the Flask app, its logger, and the time zone dates are shown in
      connect()               a database connection (tests hand in their own)
      teslamate(conn=None)    what is known about TeslaMate (sources.TeslaMate), looked at again now and then
      refresh_dashboard()     rewrites the Grafana dashboard
      drive, mailbox, drive_folders, mail_folders, local, local_shown, invoices_required
                              the places invoices live and are read from (None where not set up)
      connector               the claims connector (None when not set up)
      fleet                   Tesla's Fleet API client (None without the encryption key)
      secret_box, llm_transport  the encryption key's box for the LLM's API key (None without it), and Gemini's transport
      icon_cache, stations, scheduler, jobs_mode, send_notice
      kept                    this worker's access tokens, per sign-in
      money, km, when         the template filters of those names, for views that format a value themselves
    """
