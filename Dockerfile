FROM python:3.15-slim

# Debian security fixes that landed after the base image was built (a scanner gates releases on these).
# DEBIAN_REFRESH is the build's date: it changes daily, so a cached copy of this layer is never older than a day.
ARG DEBIAN_REFRESH=
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*

# TMPDIR: the root filesystem is read-only and /dev/shm (tmpfs) is its only writable place. Uploads over
# 500 KB are spooled to a temp file there instead of failing with 'No usable temporary directory'.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 TMPDIR=/dev/shm

# PDF text (poppler) and OCR for scanned invoices (tesseract), used when importing
# existing invoices from OneDrive. The osd data lets tesseract tell a sideways scan or photo from an upright one.
# Not version-pinned: Debian removes superseded versions, which would break later builds.
# hadolint ignore=DL3008
RUN apt-get update \
 && apt-get install -y --no-install-recommends poppler-utils tesseract-ocr tesseract-ocr-eng tesseract-ocr-osd \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt \
 # The app never runs pip. Removing it also drops pip's vendored copies of urllib3 and
 # msgpack, which vulnerability scanners flag in the image.
 && pip uninstall -y pip

COPY gunicorn.conf.py .
COPY garagebooks ./garagebooks
COPY grafana/cost-of-ownership.json grafana/fuel.json grafana/trips.json ./grafana/
# Where the app writes its Grafana dashboard when DASHBOARD_DIR points here. World-writable
# (sticky) so a new named volume mounted here is writable by whatever uid compose runs us as.
RUN mkdir /dashboards && chmod 1777 /dashboards

# The release workflow passes the tag, so the app can show its version and look for a newer release.
# Last, so a new tag only rebuilds from here. A local build has no version and says so.
ARG VERSION=dev
ENV APP_VERSION=$VERSION

# Non-root, and it writes nothing, so any other uid works too (`user:` in compose).
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin garagebooks
USER 10001:10001

EXPOSE 8080
# Root filesystem is read-only: heartbeat file goes to tmpfs, and the control
# socket (unused, defaults to $HOME) is switched off.
CMD ["gunicorn", "-c", "/srv/gunicorn.conf.py", "--bind", "0.0.0.0:8080", "--workers", "2", "--worker-tmp-dir", "/dev/shm", "--no-control-socket", \
     "--access-logfile", "-", "garagebooks:create_app()"]
