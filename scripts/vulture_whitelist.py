"""Names vulture can't see being used (run: `vulture`; settings in pyproject.toml).

Each is called by a framework, not by our code, or is set for its effect. Keep this list short: a new
entry needs a reason on its line. Real dead code is deleted, not listed here.
"""

# Overrides the standard library calls (html.parser, http.server, urllib) by name.
handle_starttag, handle_endtag, handle_data  # html.parser.HTMLParser
redirect_request, https_open  # urllib handlers
do_GET, do_POST, log_message  # http.server.BaseHTTPRequestHandler

# Assigned for their effect on the object that owns them.
autocommit  # psycopg connection setting
prec  # decimal.Context precision
mimetype  # flask Response attribute

# Flask hooks registered by decorator on the app object (`@app.template_filter` and so on) and pytest hooks.
pytest_configure, pytest_collection_modifyitems

# openpyxl cell and workbook properties set in scripts/build_lease_workbook.py.
font, number_format, showErrorMessage, _sheets, creator, lastModifiedBy
_.countries  # read by templates/reminders.html from the stored details

# The supported PostgreSQL range, read by tests/conftest.py and tests/test_postgres_versions.py, which pin CI to it.
POSTGRES_OLDEST, POSTGRES_NEWEST
