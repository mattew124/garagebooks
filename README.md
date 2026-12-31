<p align="center"><img src="docs/assets/logo.png" alt="GarageBooks" width="160" height="160"></p>

<p align="center">Track what your Tesla costs to own: expenses, invoices and total cost of ownership in Grafana.</p>

<p align="center">
  <a href="https://github.com/mattew124/garagebooks/actions/workflows/edge.yml"><img alt="Tests on main" src="https://github.com/mattew124/garagebooks/actions/workflows/edge.yml/badge.svg"></a>
  <a href="https://scorecard.dev/viewer/?uri=github.com/mattew124/garagebooks"><img alt="OpenSSF Scorecard" src="https://api.scorecard.dev/projects/github.com/mattew124/garagebooks/badge"></a>
  <a href="https://github.com/mattew124/garagebooks/releases"><img alt="Latest release" src="https://img.shields.io/github/v/release/mattew124/garagebooks?include_prereleases&sort=semver"></a>
  <a href="https://github.com/mattew124/garagebooks/pkgs/container/garagebooks"><img alt="Container image" src="https://img.shields.io/badge/ghcr.io-garagebooks-blue?logo=docker&logoColor=white"></a>
  <a href="https://github.com/mattew124/garagebooks/releases"><img alt="SBOM: SPDX and CycloneDX, attached to each release" src="https://img.shields.io/badge/SBOM-SPDX%20%7C%20CycloneDX-blue"></a>
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/github/license/mattew124/garagebooks"></a>
  <a href="https://mattew124.github.io/garagebooks/"><img alt="Documentation" src="https://img.shields.io/badge/docs-website-blue"></a>
  <img alt="Vibe coded" src="https://img.shields.io/badge/vibe-coded-ff69b4">
</p>

> **Vibe coded.** This project was written with an AI coding assistant (Claude Code), directed
> and tested by a person, not hand-written or audited line by line. It has tests, runs in a
> read-only, non-root container and only writes inside its own `garagebooks` schema, but treat it as you
> would any young, unreviewed software: back up your TeslaMate database before first use, and
> read the code before you trust it with anything you care about.
>
> This project is an unofficial community tool and is not affiliated with, endorsed by, or supported by the official TeslaMate project. It reads data from a [TeslaMate](https://github.com/teslamate-org/teslamate) database. Not affiliated with Tesla, Inc.
>
> OneDrive is a trademark of Microsoft Corporation and Grafana is a trademark of Grafana Labs. This project is not affiliated with or endorsed by either. The OneDrive and Grafana logos are fetched at runtime from [selfh.st/icons](https://selfh.st/icons) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)); they are not part of this repository.

- **Web UI** (Flask) to add/edit expenses: category, date, time, amount, odometer, vendor,
  notes and a link to the PDF invoice in your cloud storage. The odometer can be filled in from
  TeslaMate's own position data for the chosen date and time.
- **Optional OneDrive upload**: choose the invoice PDF in the form and it goes into that car's
  OneDrive folder, with the link filled in for you.
- **Or keep invoices on your own server**: mount a folder (a NAS share, say) and the app saves the
  PDFs there, per car and category, and shows them itself behind your login.
- **Postgres schema** `garagebooks` inside the TeslaMate database, so Grafana joins it to
  TeslaMate's charging costs and odometer with no second datasource.
- **Grafana dashboard** "Cost of Ownership": total cost of ownership, purchase vs running
  vs charging, cost per km, per day and per month, monthly spend by category, cumulative cost, and
  a table of every expense with a clickable invoice link.

<p align="center"><img src="docs/images/dashboard.png" alt="The Cost of Ownership dashboard in Grafana" width="720"></p>

<p align="center"><img src="docs/images/expense-list-rows.png" alt="The expense list, with category colours and the total" width="720"></p>

<sub>Screenshots use invented data.</sub>

```
 browser ──► proxy + forward-auth ──► GarageBooks (Flask/gunicorn) ──► TeslaMate Postgres
                                                                       ▲   schema `garagebooks`
                                     Grafana (TeslaMate datasource) ───┘   + public.* (read-only)
```

## Documentation

**[https://mattew124.github.io/garagebooks/](https://mattew124.github.io/garagebooks/)** covers setup, OneDrive uploads, importing invoices, what the dashboard counts,
and development.

## Quick start

The app has **no login of its own**. Only publish it behind a forward-auth gate, such as Authentik
or Authelia with Traefik. `docker-compose.traefik.yml` refuses to start without one.

Back up TeslaMate's database first: the first start adds the `garagebooks` schema to it and changes
nothing else.

Contributions are welcome: see [CONTRIBUTING.md](.github/CONTRIBUTING.md) first.

```bash
cp .env.example .env    # set DATABASE_USER and DATABASE_PASS to TeslaMate's
docker compose up -d    # localhost:8088/garagebooks/
```

Then add the dashboard to TeslaMate's Grafana, and optionally turn on OneDrive uploads:
see [Setup](https://mattew124.github.io/garagebooks/setup/).

## Project layout

| Path | What is in it |
|---|---|
| `garagebooks/` | The app: `routes/` (pages), `templates/`, `static/`, the logic modules and `schema.sql` |
| `tests/` | pytest tests, with browser tests in `tests/e2e/` and `tests/browser/` |
| `scripts/` | Developer, release and maintenance scripts, mostly run through `make` |
| `docs/` | The documentation site |
| `grafana/` | The dashboards and their provisioning |
| `db/` | Optional least-privilege database grants |
| `dev/`, `requirements/` | The developer stack, and the packages for tests and the docs site |
| `changelog.d/` | One file per change, gathered into `CHANGELOG.md` at release |
| `cbom/`, `vex/` | Cryptographic bill of materials and vulnerability statements |
| `.github/` | CI workflows, issue and pull request templates |
| `.claude/` | Claude Code settings, hooks and skills |
| `docker-compose*.yml`, `Dockerfile` | The install, its optional overrides and the image |

[Project layout](https://mattew124.github.io/garagebooks/project-layout/) says what every file is for.

## TeslaMate version

Tested with TeslaMate 4.6.0. TeslaMate has no stable database schema, so on a database from a
newer TeslaMate than that the app leaves TeslaMate's odometer and charging figures out, and says
so, rather than showing wrong numbers; everything you entered carries on
(`ALLOW_UNTESTED_TESLAMATE=1` uses them anyway). A daily check tests each new TeslaMate release, and
confirms the current GarageBooks releases that pass, with nothing to upgrade.

PostgreSQL 16 to 19, the versions TeslaMate supports. The tests run on 19, and again on 16.

TeslaMate itself is optional: the app keeps its own list of cars, and a car TeslaMate doesn't
track works from the odometer on its expenses and charging or fuel costs entered by hand.

## Firewalls

The app needs no internet access to run, but several features use it. If you limit outbound traffic, see
[Outbound connections](docs/reference.md#outbound-connections) for the full list. To use a newer TeslaMate that was
confirmed after your release came out, allow `raw.githubusercontent.com` (the file is
`/mattew124/garagebooks/main/compatibility.json`; a firewall that doesn't inspect HTTPS can only allow the host).

## License

MIT. No TeslaMate code or schema is included: the tests pull the real [TeslaMate](https://github.com/teslamate-org/teslamate)
image (AGPL-3.0) to create its tables in a throwaway database.

## Acknowledgements

The Tesla invoice feature owes its starting point to [tesla_invoice_downloader](https://github.com/deece/tesla_invoice_downloader)
by Alastair D'Silva (deece), GPLv3. No code is shared; see [Tesla invoices and service history](docs/tesla.md#acknowledgements).
