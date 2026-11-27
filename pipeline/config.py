"""Shared configuration for the Project Clock pipeline."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RAW = DATA / "raw"
INTERIM = DATA / "interim"
CLASSIFIED = DATA / "classified"
MANUAL = DATA / "manual"
SITE_DATA = ROOT / "site" / "data"

TZ = ZoneInfo("Europe/London")

# Generic client identifier; no personal contact details.
USER_AGENT = "project-clock/0.1 (public-data archiver; +https://github.com/)"
REQUEST_TIMEOUT = 120
POLITE_DELAY_S = 0.3  # between requests to the same host when crawling

GOVUK_CONTENT_API = "https://www.gov.uk/api/content"

SOURCES = {
    # 1. Government Major Projects Portfolio (NISTA, formerly IPA)
    "gmpp": {
        "collection": "/government/collections/major-projects-data",
        # Known current editions, used as a cross-check on discovery.
        "known_files": [
            "https://assets.publishing.service.gov.uk/media/6a4fb28da6586e258d371bfd/NISTA_Major_Projects_Annual_Report_2025-2026_Data.csv",
            "https://assets.publishing.service.gov.uk/media/6895fbb63080e72710b2e2ef/nista_annual_report_data_2425.csv",
        ],
        # Attachment types worth archiving (data, not PDFs of guidance).
        "data_content_types": {
            "text/csv",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/vnd.ms-excel",
            "application/vnd.oasis.opendocument.spreadsheet",
        },
        "data_extensions": {".csv", ".xlsx", ".xls", ".ods"},
    },
    # 2. Planning Inspectorate national infrastructure register (England & Wales)
    "pins": {
        "url": "https://national-infrastructure-consenting.planninginspectorate.gov.uk/api/applications-download",
        "filename": "applications.csv",
    },
    # 2b. planning.data.gov.uk infrastructure-project (beta) — cross-check + geometry
    "planning_data": {
        "url": "https://files.planning.data.gov.uk/dataset/infrastructure-project.csv",
        "filename": "infrastructure-project.csv",
        # Regenerated nightly even when nothing changed; ignored for change detection.
        "volatile_columns": ["entry-date"],
    },
    # 3. Renewable Energy Planning Database (DESNZ, quarterly)
    "repd": {
        "publication": "/government/publications/renewable-energy-planning-database-quarterly-extract",
    },
    # 4. NESO Transmission Entry Capacity register
    "tec": {
        "ckan": "https://api.neso.energy/api/3/action",
        "resource_id": "17becbab-e3e8-473f-b303-3806f43a6a10",
    },
}

# Statutory timescales for Development Consent Orders (Planning Act 2008).
PINS_DEADLINES = {
    "acceptance_days": 28,          # decide whether to accept an application
    "examination_months": 6,        # examination maximum
    "recommendation_months": 3,     # after examination closes
    "decision_months": 3,           # after recommendation
}

BLOCKERS = [
    "planning_consent",
    "ministerial_decision",
    "legal_challenge",
    "grid_connection",
    "funding_spending_review",
    "delivery_contractor",
    "policy_political",
    "left_portfolio_or_cancelled",
    "unknown",
]


def now() -> datetime:
    return datetime.now(TZ)


def today_str() -> str:
    return now().strftime("%Y-%m-%d")
