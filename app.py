import gc
import hashlib
import inspect
import io
import json
import math
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

try:
    import libsql
except ImportError:
    libsql = None


st.set_page_config(
    page_title="VantUP Synthetic Demo",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="collapsed",
)

APP_DIR = Path(__file__).resolve().parent
DB_PATH = APP_DIR / "vantup_demo.db"
MAPPING_PATH = APP_DIR / "raw_sap_mapping.json"
APP_VERSION = "8.4"

# Narrow SAP-signal validation settings.  The cushion already used by VantUP
# remains the only timing buffer; this layer does not replace SAP MRP.
PR_VALIDATION_CUSHION_DAYS = 7
PR_VALIDATION_TOLERANCE_DAYS = 7
PR_EXCESS_COVERAGE_DAYS = 365
PROJECTION_MAX_HORIZON_DAYS = 3650
COVERAGE_NO_SHORTAGE_SENTINEL_DAYS = 9999
PROJECTION_CONFIG_VERSION = "pilot-pldord-supply-v1|no-shortage-state-v1"

# CUSTOMER-SPECIFIC SAP INTERPRETATION:
# In the current pilot, PldOrd is the nightly ECC finished-goods availability
# transferred into S/4 for linked raw materials.  It is therefore positive
# supply here.  This is not a universal SAP assumption and must be configurable
# before VantUP is used in an environment where PldOrd means a normal planned
# order.
PLDORD_AS_AVAILABLE_SUPPLY = True

BUYER_LABELS = {
    "B1": "B1 — Live buyer data",
    "B2": "B2 — Dummy buyer",
    "B3": "B3 — Dummy buyer",
    "All Buyers": "All Buyers — Management view",
}

WORKFLOW_STATUSES = [
    "Open",
    "In Progress",
    "Follow-up Pending",
    "Done",
    "Blocked",
    "Ignored",
]

OUTCOME_TYPES = [
    "",
    "Supply secured",
    "Excess commitment reduced",
    "No action required",
    "Data corrected",
    "Demand removed / obsolete",
    "Other",
]

ACTION_TYPES = [
    "PO created",
    "Delivery pulled in",
    "Delivery pushed out",
    "Quantity increased",
    "Quantity decreased",
    "PO / PR cancelled",
    "Supplier confirmation obtained",
    "Supplier / master data corrected",
    "Existing supply validated",
]

BUYER_VERDICTS = [
    "Correct",
    "Partly correct",
    "Wrong",
]

BUYER_WORKFLOW_STATUSES = [
    "In Progress",
    "Follow-up Pending",
    "Done",
    "Blocked",
]

IGNORE_REASONS = [
    "",
    "Wrong buyer code",
    "We do not buy this",
    "SAP is showing noise",
    "Other",
]

SIMPLE_SIGNAL_LABELS = {
    "Production Stop": "Parts may run out",
    "Past Due": "Delivery is late",
    "Past Due PO": "Delivery is late",
    "Create PO Overdue": "Order is overdue",
    "Create PO Today": "Order today",
    "Create PO": "Order today",
    "Upcoming PO": "Order soon",
    "PR Timing Appears Late": "Order request may be late",
    "Review PR Timing": "Order request may be too early",
    "Check PR Reality": "Check this order request",
    "Critical Pull-In": "Delivery needed sooner",
    "Depletion of Safety Stock": "Safety stock is at risk",
    "Safety-Stock Pull-In": "Safety stock is at risk",
    "Cancel PO": "Order may not be needed",
    "Cancel PR": "Order request may not be needed",
    "PushBack1": "Delivery may be too early",
    "PushBack2": "Delivery may be too early",
    "Inventory OK": "No action needed",
}

SIMPLE_WHY_TEXT = {
    "Production Stop": (
        "Available stock may not cover demand until the next delivery."
    ),
    "Past Due": "SAP still shows this delivery as open after its due date.",
    "Past Due PO": (
        "SAP still shows this delivery as open after its due date."
    ),
    "Create PO Overdue": (
        "SAP says this order should already have been placed."
    ),
    "Create PO Today": "SAP says this order should be placed today.",
    "Create PO": "SAP says this order should be placed now.",
    "Upcoming PO": "SAP says this order will need to be placed soon.",
    "PR Timing Appears Late": (
        "Stock may run too low before SAP says to place this order."
    ),
    "Review PR Timing": (
        "SAP says to order now, but the stock picture says it may be too early."
    ),
    "Check PR Reality": (
        "VantUP cannot safely check this SAP order request with the available "
        "data."
    ),
    "Critical Pull-In": (
        "Stock may run too low before the planned delivery arrives."
    ),
    "Depletion of Safety Stock": (
        "The planned delivery does not fully protect safety stock."
    ),
    "Safety-Stock Pull-In": (
        "The planned delivery does not fully protect safety stock."
    ),
    "Cancel PO": "Current demand may not need this open order.",
    "Cancel PR": "Current demand may not need this order request.",
    "PushBack1": "This delivery may arrive long before it is needed.",
    "PushBack2": "This delivery may arrive long before it is needed.",
}

SIMPLE_ACTION_TEXT = {
    "Production Stop": (
        "Check the open order. If supply is not safe, ask the supplier "
        "for an earlier confirmed date."
    ),
    "Past Due": (
        "Check whether it arrived. If not, ask the supplier for a "
        "confirmed delivery date."
    ),
    "Past Due PO": (
        "Check whether it arrived. If not, ask the supplier for a "
        "confirmed delivery date."
    ),
    "Create PO Overdue": (
        "Create the order now. If the supplier is missing, define it first."
    ),
    "Create PO Today": "Create the order today.",
    "Create PO": "Create the order now.",
    "Upcoming PO": "Prepare the order and place it by the SAP release date.",
    "PR Timing Appears Late": (
        "Check the shortage risk and create or bring forward the order if "
        "needed."
    ),
    "Review PR Timing": (
        "Check demand, lot size, linked needs and SAP settings before ordering."
    ),
    "Check PR Reality": (
        "Check the stock and demand in SAP before deciding whether to order."
    ),
    "Critical Pull-In": (
        "Ask the supplier whether the delivery can arrive earlier."
    ),
    "Depletion of Safety Stock": (
        "Confirm the delivery or ask the supplier to deliver earlier."
    ),
    "Safety-Stock Pull-In": (
        "Confirm the delivery or ask the supplier to deliver earlier."
    ),
    "Cancel PO": "Check demand. Cancel the order if it is no longer needed.",
    "Cancel PR": (
        "Check demand. Cancel the order request if it is no longer needed."
    ),
    "PushBack1": (
        "Check demand and move the delivery later if it is arriving too soon."
    ),
    "PushBack2": (
        "Check demand and move the delivery later if it is arriving too soon."
    ),
}

SIMPLE_STATUS_LABELS = {
    "": "Not started",
    "Open": "Not started",
    "In Progress": "Still working",
    "Follow-up Pending": "Waiting",
    "Done": "Done",
    "Blocked": "Blocked",
    "Ignored": "Ignored",
    "Not Reviewed": "Not started",
    "Changed since completion": "Changed since done",
}

SIMPLE_OUTCOME_LABELS = {
    "": "Choose a result",
    "Supply secured": "Supply is safe",
    "Excess commitment reduced": "Unnecessary stock reduced",
    "No action required": "No action needed",
    "Data corrected": "SAP data fixed",
    "Demand removed / obsolete": "Demand removed",
    "Other": "Other",
}

SIMPLE_ACTION_LABELS = {
    "PO created": "Order created",
    "Delivery pulled in": "Delivery moved earlier",
    "Delivery pushed out": "Delivery moved later",
    "Quantity increased": "Quantity increased",
    "Quantity decreased": "Quantity reduced",
    "PO / PR cancelled": "Order or request cancelled",
    "Supplier confirmation obtained": "Supplier confirmed the delivery",
    "Supplier / master data corrected": "SAP data corrected",
    "Existing supply validated": "Existing supply checked",
}


def simple_signal_label(value: object) -> str:
    text = str(value or "").strip()
    return SIMPLE_SIGNAL_LABELS.get(text, text or "Needs attention")


def simple_why_text(value: object) -> str:
    text = str(value or "").strip()
    return SIMPLE_WHY_TEXT.get(
        text,
        "SAP found something that may need buyer attention.",
    )


def simple_action_text(signal: object, fallback: object = "") -> str:
    signal_text = str(signal or "").strip()
    fallback_text = str(fallback or "").strip()
    return SIMPLE_ACTION_TEXT.get(
        signal_text,
        fallback_text or "Check the SAP information and decide what to do.",
    )


def simple_status_label(value: object) -> str:
    text = str(value or "").strip()
    return SIMPLE_STATUS_LABELS.get(text, text or "Not started")

st.markdown(
    """
    <style>
    /* No sidebar is used in the MVP. */
    section[data-testid="stSidebar"] {
        display: none !important;
    }
    button[data-testid="stSidebarCollapsedControl"] {
        display: none !important;
    }

    /* Keep the page clear of Streamlit's fixed top toolbar. */
    .block-container {
        max-width: 1440px;
        padding-top: 4.25rem !important;
        padding-left: 2rem !important;
        padding-right: 2rem !important;
        padding-bottom: 3rem;
        margin-left: auto;
        margin-right: auto;
    }

    header[data-testid="stHeader"] {
        background: transparent;
    }
    h1, h2, h3, h4 { letter-spacing: -0.025em; }
    div[data-testid="stMetric"] {
        padding: 0.8rem 1rem;
        border: 1px solid rgba(80, 120, 255, 0.18);
        border-radius: 12px;
        background: linear-gradient(
            145deg,
            rgba(38, 39, 48, 0.035),
            rgba(53, 108, 255, 0.055)
        );
    }
    div[data-testid="stMetricValue"] { font-size: 1.75rem; }
    div[data-testid="stForm"] {
        border-radius: 14px;
        border-color: rgba(80, 120, 255, 0.22);
    }
    .vantup-brand { margin: 0 0 1.15rem 0; }
    .vantup-brand strong {
        font-size: 2.25rem;
        letter-spacing: -0.055em;
    }
    .vantup-brand span {
        display: block;
        opacity: 0.62;
        margin-top: 0.1rem;
        font-size: 0.92rem;
    }
    div.stButton > button,
    div.stDownloadButton > button {
        border-radius: 9px;
        font-weight: 650;
    }
    div.stButton > button[kind="primary"],
    div[data-testid="stFormSubmitButton"] button[kind="primary"] {
        box-shadow: 0 8px 20px rgba(53, 108, 255, 0.16);
    }

    @media (max-width: 900px) {
        .block-container {
            padding-top: 4rem !important;
            padding-left: 1rem !important;
            padding-right: 1rem !important;
        }
        .vantup-brand strong {
            font-size: 2rem;
        }
    }
    </style>
    <div class="vantup-brand">
        <strong>VantUP</strong>
        <span>Procurement Decision Engine</span>
    </div>
    """,
    unsafe_allow_html=True,
)




def safe_dataframe(
    data,
    *,
    hide_index: bool = False,
    height: int | None = None,
    max_rows: int = 50,
    **_: object,
) -> None:
    """Render a proper lightweight HTML table without PyArrow."""
    dataframe = (
        data.copy()
        if isinstance(data, pd.DataFrame)
        else pd.DataFrame(data)
    )

    total_rows = len(dataframe)
    visible = dataframe.head(max_rows).copy()

    for column in visible.columns:
        if pd.api.types.is_datetime64_any_dtype(visible[column]):
            visible[column] = visible[column].dt.strftime(
                "%Y-%m-%d %H:%M:%S"
            )

    table_html = visible.to_html(
        index=not hide_index,
        border=0,
        escape=True,
        classes=["vantup-table"],
        na_rep="",
    )

    max_height = min(max(int(height or 360), 180), 520)
    html = f"""
    <style>
      .vantup-wrap {{
        overflow: auto;
        max-height: {max_height}px;
        border: 1px solid rgba(128,128,128,.28);
        border-radius: 10px;
        background: rgba(128,128,128,.035);
      }}
      .vantup-table {{
        border-collapse: collapse;
        width: max-content;
        min-width: 100%;
        font-size: 13px;
        line-height: 1.3;
      }}
      .vantup-table th, .vantup-table td {{
        padding: 8px 10px;
        border-bottom: 1px solid rgba(128,128,128,.18);
        text-align: left;
        white-space: nowrap;
      }}
      .vantup-table th {{
        position: sticky;
        top: 0;
        z-index: 2;
        background: #262730;
        color: #fafafa;
      }}
      .vantup-table tr:nth-child(even) td {{
        background: rgba(128,128,128,.045);
      }}
    </style>
    <div class="vantup-wrap">{table_html}</div>
    """
    st.html(html)

    if total_rows > len(visible):
        st.caption(
            f"Showing {len(visible):,} of {total_rows:,} rows on this page."
        )


def dataframe_selection_rows(selection_state: object) -> list[int]:
    """Read selected row positions from Streamlit's dict-like event state."""
    if selection_state is None:
        return []
    try:
        selection = selection_state.get("selection", {})
    except (AttributeError, TypeError):
        selection = getattr(selection_state, "selection", {})
    try:
        rows = selection.get("rows", [])
    except (AttributeError, TypeError):
        rows = getattr(selection, "rows", [])
    if not isinstance(rows, (list, tuple)):
        return []
    return [
        int(row)
        for row in rows
        if isinstance(row, (int, float)) and int(row) == row
    ]


def selected_package_from_table_rows(
    package_ids: list[str] | tuple[str, ...],
    selected_rows: list[int] | tuple[int, ...],
) -> str | None:
    """Resolve a clicked table row to the stable VantUP work-package ID."""
    if not selected_rows:
        return None
    position = int(selected_rows[0])
    if position < 0 or position >= len(package_ids):
        return None
    package_id = str(package_ids[position] or "").strip()
    return package_id or None


def dataframe_row_selection_supported() -> bool:
    """Detect native row-selection support without assuming a Streamlit version."""
    try:
        parameters = inspect.signature(st.dataframe).parameters
    except (AttributeError, TypeError, ValueError):
        return False
    return {
        "key",
        "on_select",
        "selection_mode",
    }.issubset(parameters)


@st.cache_data(show_spinner=False, max_entries=12)
def dataframe_to_csv_bytes(dataframe: pd.DataFrame) -> bytes:
    """Cache CSV serialization so reruns do not rebuild every download."""
    return dataframe.to_csv(index=False).encode("utf-8")


def flip_boolean_state(state_key: str) -> None:
    """Reverse a Boolean value stored in Streamlit session state."""
    st.session_state[state_key] = not bool(
        st.session_state.get(state_key, False)
    )


def button_switch(
    label: str,
    value: bool = False,
    key: str | None = None,
    help: str | None = None,
) -> bool:
    """
    Mobile-safe replacement for checkbox/toggle controls.

    A normal button changes a Boolean value in session state. This avoids the
    checkbox/toggle frontend control while preserving immediate reruns.
    """
    if not key:
        raise ValueError("button_switch requires a unique key.")

    if key not in st.session_state:
        st.session_state[key] = bool(value)

    current_value = bool(st.session_state[key])

    if current_value:
        button_label = f"Turn off — {label}"
        button_type = "primary"
    else:
        button_label = f"Turn on — {label}"
        button_type = "secondary"

    st.button(
        button_label,
        key=f"{key}__button",
        help=help,
        on_click=flip_boolean_state,
        args=(key,),
        type=button_type,
        width="stretch",
    )

    return bool(st.session_state[key])


def read_secret(name: str) -> str:
    """Read a Streamlit secret without exposing it in the interface."""
    try:
        value = st.secrets.get(name, "")
    except Exception:
        value = ""

    return str(value or "").strip()


def database_backend() -> str:
    return "Local SQLite"  # Synthetic demo only; Turso disabled.
    database_url = read_secret("TURSO_DATABASE_URL")
    auth_token = read_secret("TURSO_AUTH_TOKEN")

    if database_url and auth_token:
        return "Turso Cloud"

    if database_url or auth_token:
        raise RuntimeError(
            "Turso configuration is incomplete. Both TURSO_DATABASE_URL "
            "and TURSO_AUTH_TOKEN must be present in Streamlit Secrets."
        )

    return "Local SQLite"


def get_database_connection() -> Any:
    """
    Connect to Turso in Streamlit Cloud, or SQLite during local development.
    """
    backend = database_backend()

    if backend == "Turso Cloud":
        if libsql is None:
            raise RuntimeError(
                "The libsql package is not installed. Update requirements.txt "
                "and redeploy the Streamlit app."
            )

        return libsql.connect(
            database=read_secret("TURSO_DATABASE_URL"),
            auth_token=read_secret("TURSO_AUTH_TOKEN"),
        )

    return sqlite3.connect(DB_PATH)


def close_database_connection(connection: Any) -> None:
    try:
        connection.close()
    except Exception:
        pass


def query_dataframe(
    sql: str,
    params: tuple[object, ...] = (),
) -> pd.DataFrame:
    """Run a SELECT query through either SQLite or Turso."""
    connection = get_database_connection()

    try:
        cursor = connection.execute(sql, params)
        rows = cursor.fetchall()
        columns = [
            description[0]
            for description in (cursor.description or [])
        ]
        return pd.DataFrame(rows, columns=columns)
    finally:
        close_database_connection(connection)


def query_one_dict(
    sql: str,
    params: tuple[object, ...] = (),
) -> dict[str, object] | None:
    connection = get_database_connection()

    try:
        cursor = connection.execute(sql, params)
        row = cursor.fetchone()

        if row is None:
            return None

        columns = [
            description[0]
            for description in (cursor.description or [])
        ]
        return dict(zip(columns, row))
    finally:
        close_database_connection(connection)


def query_scalar(
    sql: str,
    params: tuple[object, ...] = (),
    default: object = 0,
) -> object:
    connection = get_database_connection()

    try:
        row = connection.execute(sql, params).fetchone()
        return row[0] if row else default
    finally:
        close_database_connection(connection)


def table_columns(connection: Any, table_name: str) -> set[str]:
    rows = connection.execute(
        f"PRAGMA table_info({table_name})"
    ).fetchall()
    return {str(row[1]) for row in rows}


def add_column_if_missing(
    connection: Any,
    table_name: str,
    column_name: str,
    column_definition: str,
) -> None:
    if column_name not in table_columns(connection, table_name):
        connection.execute(
            f"ALTER TABLE {table_name} "
            f"ADD COLUMN {column_name} {column_definition}"
        )


def initialize_database() -> None:
    """
    Create or upgrade the persistent workflow database.

    Turso Cloud is used when the two Streamlit secrets are available.
    Local SQLite remains the fallback for Windows/local development.
    """
    connection = get_database_connection()

    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS current_actions (
                work_package_id TEXT PRIMARY KEY,
                source_work_package_id TEXT,
                buyer_code TEXT NOT NULL DEFAULT 'B1',
                source_file TEXT,
                priority REAL,
                signal TEXT,
                material TEXT,
                supplier TEXT,
                po TEXT,
                recommended_action TEXT,
                po_value REAL,
                buyer_verdict TEXT NOT NULL,
                validation_notes TEXT,
                status TEXT NOT NULL,
                owner TEXT,
                next_follow_up_date TEXT,
                review_started_at TEXT,
                review_duration_seconds REAL,
                review_mode TEXT,
                package_fingerprint TEXT,
                package_state_json TEXT,
                ignore_reason TEXT,
                ignored_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS action_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                work_package_id TEXT NOT NULL,
                source_work_package_id TEXT,
                buyer_code TEXT NOT NULL DEFAULT 'B1',
                source_file TEXT,
                priority REAL,
                signal TEXT,
                material TEXT,
                supplier TEXT,
                po TEXT,
                recommended_action TEXT,
                po_value REAL,
                buyer_verdict TEXT NOT NULL,
                validation_notes TEXT,
                status TEXT NOT NULL,
                owner TEXT,
                next_follow_up_date TEXT,
                review_started_at TEXT,
                review_duration_seconds REAL,
                review_mode TEXT,
                package_fingerprint TEXT,
                package_state_json TEXT,
                ignore_reason TEXT,
                ignored_at TEXT,
                saved_at TEXT NOT NULL
            )
            """
        )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS pilot_outcomes (
                work_package_id TEXT PRIMARY KEY,
                buyer_code TEXT NOT NULL,
                signal TEXT,
                material TEXT,
                supplier TEXT,
                po TEXT,
                outcome_type TEXT NOT NULL,
                action_types TEXT NOT NULL DEFAULT '',
                confirmed_impact_value REAL,
                confirmed_quantity REAL,
                confirmed_days_moved REAL,
                evidence_reference TEXT,
                completed_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS source_refresh_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                refresh_id TEXT UNIQUE NOT NULL,
                buyer_code TEXT,
                source_files TEXT,
                exception_rows INTEGER,
                work_packages INTEGER,
                queue_po_value REAL,
                buyer_count INTEGER,
                action_lines INTEGER,
                evaluation_date TEXT,
                source_fingerprint TEXT,
                engine_version TEXT,
                created_at TEXT NOT NULL
            )
            """
        )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS app_migrations (
                migration_name TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """
        )

        for table_name in ("current_actions", "action_history"):
            add_column_if_missing(
                connection,
                table_name,
                "buyer_code",
                "TEXT DEFAULT 'B1'",
            )
            add_column_if_missing(
                connection,
                table_name,
                "source_work_package_id",
                "TEXT",
            )
            add_column_if_missing(
                connection,
                table_name,
                "review_started_at",
                "TEXT",
            )
            add_column_if_missing(
                connection,
                table_name,
                "review_duration_seconds",
                "REAL",
            )
            add_column_if_missing(
                connection,
                table_name,
                "review_mode",
                "TEXT",
            )
            add_column_if_missing(
                connection,
                table_name,
                "package_fingerprint",
                "TEXT",
            )
            add_column_if_missing(
                connection,
                table_name,
                "package_state_json",
                "TEXT",
            )
            add_column_if_missing(
                connection,
                table_name,
                "ignore_reason",
                "TEXT",
            )
            add_column_if_missing(
                connection,
                table_name,
                "ignored_at",
                "TEXT",
            )

            connection.execute(
                f"""
                UPDATE {table_name}
                SET buyer_code = 'B1'
                WHERE buyer_code IS NULL OR TRIM(buyer_code) = ''
                """
            )

            connection.execute(
                f"""
                UPDATE {table_name}
                SET source_work_package_id = work_package_id
                WHERE source_work_package_id IS NULL
                   OR TRIM(source_work_package_id) = ''
                """
            )

            connection.execute(
                f"""
                UPDATE {table_name}
                SET work_package_id = buyer_code || '|' || work_package_id
                WHERE SUBSTR(
                    work_package_id,
                    1,
                    LENGTH(buyer_code) + 1
                ) != buyer_code || '|'
                """
            )

        for column_name, column_definition in (
            ("buyer_count", "INTEGER"),
            ("action_lines", "INTEGER"),
            ("evaluation_date", "TEXT"),
            ("source_fingerprint", "TEXT"),
            ("engine_version", "TEXT"),
        ):
            add_column_if_missing(
                connection,
                "source_refresh_history",
                column_name,
                column_definition,
            )

        add_column_if_missing(
            connection,
            "pilot_outcomes",
            "action_types",
            "TEXT NOT NULL DEFAULT ''",
        )

        # A future follow-up means the work is not operationally complete,
        # even if the immediate buyer action (for example PO creation) is done.
        connection.execute(
            """
            UPDATE current_actions
            SET status = 'Follow-up Pending'
            WHERE status = 'Done'
              AND next_follow_up_date IS NOT NULL
              AND TRIM(next_follow_up_date) != ''
            """
        )

        connection.commit()
    finally:
        close_database_connection(connection)


def migrate_legacy_b1_to_m06() -> None:
    """Move early pilot records from the temporary B1 alias to M06."""
    connection = get_database_connection()
    try:
        connection.execute(
            """
            UPDATE current_actions
            SET work_package_id = 'M06' || SUBSTR(work_package_id, 3),
                buyer_code = 'M06'
            WHERE buyer_code = 'B1'
              AND work_package_id LIKE 'B1|%'
            """
        )
        connection.execute(
            """
            UPDATE action_history
            SET work_package_id = 'M06' || SUBSTR(work_package_id, 3),
                buyer_code = 'M06'
            WHERE buyer_code = 'B1'
              AND work_package_id LIKE 'B1|%'
            """
        )
        connection.execute(
            """
            UPDATE pilot_outcomes
            SET work_package_id = 'M06' || SUBSTR(work_package_id, 3),
                buyer_code = 'M06'
            WHERE buyer_code = 'B1'
              AND work_package_id LIKE 'B1|%'
            """
        )
        connection.commit()
    finally:
        close_database_connection(connection)


def stable_work_package_id(
    work_package_id: object,
    signal: object,
) -> str:
    """Remove the mutable signal suffix from a work-package identity."""
    package_text = str(work_package_id or "").strip()
    signal_text = str(signal or "").strip()

    if not package_text:
        return ""

    suffix = f"|{signal_text}" if signal_text else ""
    if suffix and package_text.endswith(suffix):
        return package_text[:-len(suffix)]

    # Legacy IDs always contain Buyer | Material | Supplier | Signal.
    # If the stored signal text is missing, remove only the fourth segment.
    if package_text.count("|") >= 3:
        return package_text.rsplit("|", 1)[0]

    return package_text


def migrate_signal_based_work_package_ids() -> None:
    """Keep reviews connected when SAP changes a package's signal."""
    connection = get_database_connection()

    try:
        migration_name = "v7_stable_work_package_ids"
        already_applied = connection.execute(
            """
            SELECT 1
            FROM app_migrations
            WHERE migration_name = ?
            """,
            (migration_name,),
        ).fetchone()
        if already_applied is not None:
            return

        for table_name, timestamp_column in (
            ("current_actions", "updated_at"),
            ("pilot_outcomes", "updated_at"),
        ):
            rows = connection.execute(
                f"""
                SELECT work_package_id, signal, {timestamp_column}
                FROM {table_name}
                """
            ).fetchall()

            for old_id, signal, updated_at in rows:
                new_id = stable_work_package_id(old_id, signal)
                if not new_id or new_id == old_id:
                    continue

                existing = connection.execute(
                    f"""
                    SELECT {timestamp_column}
                    FROM {table_name}
                    WHERE work_package_id = ?
                    """,
                    (new_id,),
                ).fetchone()

                if existing is not None:
                    existing_timestamp = str(existing[0] or "")
                    candidate_timestamp = str(updated_at or "")
                    if existing_timestamp >= candidate_timestamp:
                        connection.execute(
                            f"DELETE FROM {table_name} WHERE work_package_id = ?",
                            (old_id,),
                        )
                        continue

                    connection.execute(
                        f"DELETE FROM {table_name} WHERE work_package_id = ?",
                        (new_id,),
                    )

                connection.execute(
                    f"""
                    UPDATE {table_name}
                    SET work_package_id = ?
                    WHERE work_package_id = ?
                    """,
                    (new_id, old_id),
                )

        history_rows = connection.execute(
            """
            SELECT id, work_package_id, signal
            FROM action_history
            """
        ).fetchall()
        for history_id, old_id, signal in history_rows:
            new_id = stable_work_package_id(old_id, signal)
            if new_id and new_id != old_id:
                connection.execute(
                    """
                    UPDATE action_history
                    SET work_package_id = ?
                    WHERE id = ?
                    """,
                    (new_id, history_id),
                )

        connection.execute(
            """
            INSERT INTO app_migrations (migration_name, applied_at)
            VALUES (?, ?)
            """,
            (
                migration_name,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        connection.commit()
    finally:
        close_database_connection(connection)


def migrate_v8_outcome_model() -> None:
    """Split legacy single outcomes into business result plus action tags."""
    connection = get_database_connection()
    migration_name = "v8_business_outcome_and_multiple_actions"

    try:
        already_applied = connection.execute(
            """
            SELECT 1
            FROM app_migrations
            WHERE migration_name = ?
            """,
            (migration_name,),
        ).fetchone()
        if already_applied is not None:
            return

        legacy_mapping = {
            "PO created": ("Supply secured", ["PO created"]),
            "Delivery confirmed": (
                "Supply secured",
                ["Supplier confirmation obtained"],
            ),
            "Supplier cancellation recovered": (
                "Supply secured",
                ["Supplier confirmation obtained"],
            ),
            "SAP data corrected": (
                "Data corrected",
                ["Supplier / master data corrected"],
            ),
            "Obsolete / no demand": ("Demand removed / obsolete", []),
            "Existing supply sufficient": (
                "No action required",
                ["Existing supply validated"],
            ),
            "Cancelled": (
                "Excess commitment reduced",
                ["PO / PR cancelled"],
            ),
            "Quantity reduced": (
                "Excess commitment reduced",
                ["Quantity decreased"],
            ),
            "Pushed out": (
                "Excess commitment reduced",
                ["Delivery pushed out"],
            ),
            "Pulled in": (
                "Supply secured",
                ["Delivery pulled in"],
            ),
            "PR cancelled": (
                "Excess commitment reduced",
                ["PO / PR cancelled"],
            ),
            "Supplier defined": (
                "Data corrected",
                ["Supplier / master data corrected"],
            ),
        }

        rows = connection.execute(
            """
            SELECT work_package_id, outcome_type, action_types
            FROM pilot_outcomes
            """
        ).fetchall()
        for work_package_id, outcome_type, action_types in rows:
            legacy_value = str(outcome_type or "").strip()
            if legacy_value not in legacy_mapping:
                continue
            new_outcome, inferred_actions = legacy_mapping[legacy_value]
            existing_actions = str(action_types or "").strip()
            serialized_actions = (
                existing_actions
                if existing_actions
                else json.dumps(inferred_actions, ensure_ascii=False)
            )
            connection.execute(
                """
                UPDATE pilot_outcomes
                SET outcome_type = ?, action_types = ?
                WHERE work_package_id = ?
                """,
                (new_outcome, serialized_actions, work_package_id),
            )

        connection.execute(
            """
            INSERT INTO app_migrations (migration_name, applied_at)
            VALUES (?, ?)
            """,
            (
                migration_name,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        connection.commit()
    finally:
        close_database_connection(connection)


def record_source_refresh(
    refresh_id: str,
    source_fingerprint: str,
    source_files: list[str],
    metadata: dict[str, object],
) -> None:
    """Write one auditable record per source set, date and engine version."""
    connection = get_database_connection()
    try:
        connection.execute(
            """
            INSERT INTO source_refresh_history (
                refresh_id,
                buyer_code,
                source_files,
                exception_rows,
                work_packages,
                queue_po_value,
                buyer_count,
                action_lines,
                evaluation_date,
                source_fingerprint,
                engine_version,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(refresh_id) DO NOTHING
            """,
            (
                refresh_id,
                "All Buyers",
                " | ".join(source_files),
                int(metadata.get("exception_rows", 0)),
                int(metadata.get("work_packages", 0)),
                float(metadata.get("queue_po_value", 0) or 0),
                int(metadata.get("buyer_count", 0)),
                int(metadata.get("action_lines", 0)),
                str(metadata.get("evaluation_date", "")),
                source_fingerprint,
                APP_VERSION,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        connection.commit()
    finally:
        close_database_connection(connection)


def load_source_refresh_history() -> pd.DataFrame:
    return query_dataframe(
        """
        SELECT
            created_at,
            evaluation_date,
            engine_version,
            source_files,
            buyer_count,
            exception_rows,
            work_packages,
            action_lines,
            queue_po_value,
            refresh_id
        FROM source_refresh_history
        ORDER BY created_at DESC
        """
    )


def load_pilot_outcomes() -> pd.DataFrame:
    return query_dataframe(
        """
        SELECT
            work_package_id,
            buyer_code,
            signal,
            material,
            supplier,
            po,
            outcome_type,
            action_types,
            confirmed_impact_value,
            confirmed_quantity,
            confirmed_days_moved,
            evidence_reference,
            completed_at,
            updated_at
        FROM pilot_outcomes
        ORDER BY completed_at DESC
        """
    )


def load_pilot_outcome(
    work_package_id: str,
) -> dict[str, object] | None:
    return query_one_dict(
        """
        SELECT *
        FROM pilot_outcomes
        WHERE work_package_id = ?
        """,
        (work_package_id,),
    )


def save_pilot_outcomes(records: list[dict[str, object]]) -> None:
    if not records:
        return
    connection = get_database_connection()
    try:
        for source_record in records:
            record = dict(source_record)
            now = datetime.now().isoformat(timespec="seconds")
            existing_completed_at = str(
                record.get("completed_at") or ""
            ).strip()
            completed_at = (
                existing_completed_at
                or (now if str(record.get("outcome_type") or "").strip() else "")
            )
            work_package_id = stable_work_package_id(
                record.get("work_package_id"),
                record.get("signal"),
            )
            connection.execute(
                """
                INSERT INTO pilot_outcomes (
                    work_package_id, buyer_code, signal, material, supplier,
                    po, outcome_type, action_types, confirmed_impact_value,
                    confirmed_quantity, confirmed_days_moved,
                    evidence_reference, completed_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(work_package_id) DO UPDATE SET
                    buyer_code = excluded.buyer_code,
                    signal = excluded.signal,
                    material = excluded.material,
                    supplier = excluded.supplier,
                    po = excluded.po,
                    outcome_type = excluded.outcome_type,
                    action_types = excluded.action_types,
                    confirmed_impact_value = excluded.confirmed_impact_value,
                    confirmed_quantity = excluded.confirmed_quantity,
                    confirmed_days_moved = excluded.confirmed_days_moved,
                    evidence_reference = excluded.evidence_reference,
                    completed_at = excluded.completed_at,
                    updated_at = excluded.updated_at
                """,
                (
                    work_package_id,
                    record["buyer_code"],
                    record["signal"],
                    record["material"],
                    record["supplier"],
                    record["po"],
                    record["outcome_type"],
                    json.dumps(
                        parse_action_types(record.get("action_types")),
                        ensure_ascii=False,
                    ),
                    record["confirmed_impact_value"],
                    record["confirmed_quantity"],
                    record["confirmed_days_moved"],
                    record["evidence_reference"],
                    completed_at,
                    now,
                ),
            )
        connection.commit()
    finally:
        close_database_connection(connection)


def save_pilot_outcome(record: dict[str, object]) -> None:
    save_pilot_outcomes([record])


def pilot_results_export() -> pd.DataFrame:
    actions = load_current_actions()
    outcomes = load_pilot_outcomes()

    if not outcomes.empty and "action_types" in outcomes.columns:
        outcomes["actions_taken"] = outcomes["action_types"].apply(
            lambda value: "; ".join(parse_action_types(value))
        )

    if actions.empty:
        return outcomes
    if outcomes.empty:
        return actions

    return actions.merge(
        outcomes,
        how="left",
        on="work_package_id",
        suffixes=("", "_outcome"),
    )


def database_health() -> dict[str, object]:
    backend = database_backend()
    current_count = int(
        query_scalar(
            "SELECT COUNT(*) FROM current_actions",
            default=0,
        )
    )
    history_count = int(
        query_scalar(
            "SELECT COUNT(*) FROM action_history",
            default=0,
        )
    )

    outcome_count = int(
        query_scalar(
            """
            SELECT COUNT(*)
            FROM pilot_outcomes
            WHERE TRIM(COALESCE(outcome_type, '')) != ''
            """,
            default=0,
        )
    )
    refresh_count = int(
        query_scalar(
            "SELECT COUNT(*) FROM source_refresh_history",
            default=0,
        )
    )

    return {
        "backend": backend,
        "current_actions": current_count,
        "history_rows": history_count,
        "outcomes": outcome_count,
        "refreshes": refresh_count,
    }


def load_current_actions() -> pd.DataFrame:
    return query_dataframe(
        """
        SELECT
            work_package_id,
            source_work_package_id,
            buyer_code,
            source_file,
            priority,
            signal,
            material,
            supplier,
            po,
            recommended_action,
            po_value,
            buyer_verdict,
            validation_notes,
            status,
            owner,
            next_follow_up_date,
            review_started_at,
            review_duration_seconds,
            review_mode,
            package_fingerprint,
            package_state_json,
            ignore_reason,
            ignored_at,
            created_at,
            updated_at
        FROM current_actions
        ORDER BY updated_at DESC
        """
    )


def load_current_action(
    work_package_id: str,
) -> dict[str, object] | None:
    return query_one_dict(
        """
        SELECT *
        FROM current_actions
        WHERE work_package_id = ?
        """,
        (work_package_id,),
    )


def load_action_history(work_package_id: str) -> pd.DataFrame:
    return query_dataframe(
        """
        SELECT
            saved_at AS "Saved At",
            buyer_code AS "Buyer Code",
            buyer_verdict AS "Buyer Verdict",
            status AS "Status",
            owner AS "Owner",
            next_follow_up_date AS "Next Follow-Up Date",
            review_duration_seconds AS "Review Seconds",
            review_mode AS "Review Mode",
            ignore_reason AS "Ignore Reason",
            validation_notes AS "Validation Notes"
        FROM action_history
        WHERE work_package_id = ?
        ORDER BY saved_at DESC
        """,
        (work_package_id,),
    )


def save_validations(records: list[dict[str, object]]) -> None:
    """Save one or many reviews in one transaction."""
    if not records:
        return

    connection = get_database_connection()

    try:
        for source_record in records:
            record = dict(source_record)
            record["work_package_id"] = stable_work_package_id(
                record.get("work_package_id"),
                record.get("signal"),
            )
            now = datetime.now().isoformat(timespec="seconds")
            review_started_at = str(
                record.get("review_started_at") or now
            )
            review_duration_seconds = float(
                record.get("review_duration_seconds") or 0
            )
            review_mode = str(record.get("review_mode") or "single")
            package_fingerprint = str(
                record.get("package_fingerprint") or ""
            ).strip()
            package_state_json = str(
                record.get("package_state_json") or ""
            ).strip()
            ignore_reason = str(
                record.get("ignore_reason") or ""
            ).strip()
            ignored_at = (
                str(record.get("ignored_at") or "").strip()
                or None
            )

            current_values = (
                record["work_package_id"],
                record["source_work_package_id"],
                record["buyer_code"],
                record["source_file"],
                record["priority"],
                record["signal"],
                record["material"],
                record["supplier"],
                record["po"],
                record["recommended_action"],
                record["po_value"],
                record["buyer_verdict"],
                record["validation_notes"],
                record["status"],
                record["owner"],
                record["next_follow_up_date"],
                review_started_at,
                review_duration_seconds,
                review_mode,
                package_fingerprint,
                package_state_json,
                ignore_reason,
                ignored_at,
                now,
                now,
            )

            history_values = current_values[:-2] + (now,)

            connection.execute(
                """
                INSERT INTO current_actions (
                    work_package_id, source_work_package_id, buyer_code,
                    source_file, priority, signal, material, supplier, po,
                    recommended_action, po_value, buyer_verdict,
                    validation_notes, status, owner, next_follow_up_date,
                    review_started_at, review_duration_seconds, review_mode,
                    package_fingerprint, package_state_json, ignore_reason,
                    ignored_at,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(work_package_id) DO UPDATE SET
                    source_work_package_id = excluded.source_work_package_id,
                    buyer_code = excluded.buyer_code,
                    source_file = excluded.source_file,
                    priority = excluded.priority,
                    signal = excluded.signal,
                    material = excluded.material,
                    supplier = excluded.supplier,
                    po = excluded.po,
                    recommended_action = excluded.recommended_action,
                    po_value = excluded.po_value,
                    buyer_verdict = excluded.buyer_verdict,
                    validation_notes = excluded.validation_notes,
                    status = excluded.status,
                    owner = excluded.owner,
                    next_follow_up_date = excluded.next_follow_up_date,
                    review_started_at = excluded.review_started_at,
                    review_duration_seconds = excluded.review_duration_seconds,
                    review_mode = excluded.review_mode,
                    package_fingerprint = excluded.package_fingerprint,
                    package_state_json = excluded.package_state_json,
                    ignore_reason = excluded.ignore_reason,
                    ignored_at = excluded.ignored_at,
                    updated_at = excluded.updated_at
                """,
                current_values,
            )

            connection.execute(
                """
                INSERT INTO action_history (
                    work_package_id, source_work_package_id, buyer_code,
                    source_file, priority, signal, material, supplier, po,
                    recommended_action, po_value, buyer_verdict,
                    validation_notes, status, owner, next_follow_up_date,
                    review_started_at, review_duration_seconds, review_mode,
                    package_fingerprint, package_state_json, ignore_reason,
                    ignored_at, saved_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                history_values,
            )

        connection.commit()
    finally:
        close_database_connection(connection)


def save_validation(record: dict[str, object]) -> None:
    save_validations([record])


def load_all_action_history() -> pd.DataFrame:
    return query_dataframe(
        """
        SELECT
            id,
            work_package_id,
            source_work_package_id,
            buyer_code,
            source_file,
            priority,
            signal,
            material,
            supplier,
            po,
            recommended_action,
            po_value,
            buyer_verdict,
            validation_notes,
            status,
            owner,
            next_follow_up_date,
            review_started_at,
            review_duration_seconds,
            review_mode,
            package_fingerprint,
            package_state_json,
            ignore_reason,
            ignored_at,
            saved_at
        FROM action_history
        ORDER BY saved_at DESC
        """
    )


def backup_value(value: object, default: object = "") -> object:
    if pd.isna(value):
        return default
    return value


def restore_current_actions_backup(uploaded_file) -> int:
    """
    Restore the latest saved state from a VantUP Action Log CSV backup.

    The immutable history timestamps are not recreated; each restored record
    is appended as a new restore event in action_history.
    """
    raw_bytes = uploaded_file.getvalue()

    if not raw_bytes:
        raise ValueError("The selected backup file is empty.")

    dataframe = None
    parsing_errors: list[str] = []

    for encoding in ("utf-8-sig", "utf-8", "utf-16", "cp1252"):
        try:
            decoded_text = raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue

        for separator in (",", ";", "\t", None):
            try:
                candidate = pd.read_csv(
                    io.StringIO(decoded_text),
                    sep=separator,
                    engine=(
                        "python"
                        if separator is None
                        else "c"
                    ),
                )

                if len(candidate.columns) > 1:
                    dataframe = candidate
                    break
            except Exception as error:
                parsing_errors.append(
                    f"{encoding}/{separator}: {error}"
                )

        if dataframe is not None:
            break

    if dataframe is None:
        raise ValueError(
            "VantUP could not recognize this backup as a CSV or "
            "delimited-text file. Download a fresh Action Log backup "
            "and try again."
        )

    dataframe.columns = [
        str(column)
        .replace("\ufeff", "")
        .strip()
        .lower()
        .replace(" ", "_")
        for column in dataframe.columns
    ]

    aliases = {
        "app_work_package_id": "work_package_id",
        "source_work_package_id": "source_work_package_id",
        "buyer_code": "buyer_code",
        "source_file": "source_file",
        "priority": "priority",
        "signal": "signal",
        "material": "material",
        "supplier": "supplier",
        "po": "po",
        "recommended_action": "recommended_action",
        "po_value": "po_value",
        "buyer_verdict": "buyer_verdict",
        "validation_notes": "validation_notes",
        "status": "status",
        "action_owner": "owner",
        "owner": "owner",
        "next_follow-up_date": "next_follow_up_date",
        "next_follow_up_date": "next_follow_up_date",
    }

    dataframe = dataframe.rename(
        columns={
            column: aliases.get(column, column)
            for column in dataframe.columns
        }
    )

    required = {
        "work_package_id",
        "buyer_code",
        "buyer_verdict",
        "status",
    }
    missing = sorted(required.difference(dataframe.columns))

    if missing:
        raise ValueError(
            "The backup is missing required columns: "
            + ", ".join(missing)
        )

    restored = 0

    for _, row in dataframe.iterrows():
        work_package_id = str(
            backup_value(row.get("work_package_id"), "")
        ).strip()

        if not work_package_id:
            continue

        if work_package_id.startswith("B1|"):
            work_package_id = "M06|" + work_package_id[3:]

        source_work_package_id = str(
            backup_value(
                row.get("source_work_package_id"),
                work_package_id.split("|", 1)[-1],
            )
        ).strip()

        record = {
            "work_package_id": work_package_id,
            "source_work_package_id": source_work_package_id,
            "buyer_code": (
                "M06"
                if str(
                    backup_value(row.get("buyer_code"), "M06")
                ).strip() == "B1"
                else str(
                    backup_value(row.get("buyer_code"), "M06")
                ).strip() or "M06"
            ),
            "source_file": str(
                backup_value(row.get("source_file"), "Restored backup")
            ).strip(),
            "priority": float(
                pd.to_numeric(
                    pd.Series([row.get("priority")]),
                    errors="coerce",
                ).fillna(0).iloc[0]
            ),
            "signal": str(
                backup_value(row.get("signal"), "")
            ).strip(),
            "material": str(
                backup_value(row.get("material"), "")
            ).strip(),
            "supplier": str(
                backup_value(row.get("supplier"), "")
            ).strip(),
            "po": str(
                backup_value(row.get("po"), "")
            ).strip(),
            "recommended_action": str(
                backup_value(row.get("recommended_action"), "")
            ).strip(),
            "po_value": float(
                pd.to_numeric(
                    pd.Series([row.get("po_value")]),
                    errors="coerce",
                ).fillna(0).iloc[0]
            ),
            "buyer_verdict": str(
                backup_value(row.get("buyer_verdict"), "Needs Check")
            ).strip() or "Needs Check",
            "validation_notes": str(
                backup_value(row.get("validation_notes"), "")
            ).strip(),
            "status": str(
                backup_value(row.get("status"), "Open")
            ).strip() or "Open",
            "owner": str(
                backup_value(row.get("owner"), "")
            ).strip(),
            "next_follow_up_date": (
                str(row.get("next_follow_up_date")).strip()
                if pd.notna(row.get("next_follow_up_date"))
                and str(row.get("next_follow_up_date")).strip()
                else None
            ),
            "package_fingerprint": str(
                backup_value(row.get("package_fingerprint"), "")
            ).strip(),
            "ignore_reason": str(
                backup_value(row.get("ignore_reason"), "")
            ).strip(),
            "ignored_at": (
                str(row.get("ignored_at")).strip()
                if pd.notna(row.get("ignored_at"))
                and str(row.get("ignored_at")).strip()
                else None
            ),
        }

        save_validation(record)
        restored += 1

    return restored


def clean_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    df = df.dropna(how="all").dropna(axis=1, how="all").copy()

    unnamed_columns = [
        column
        for column in df.columns
        if str(column).strip().lower().startswith("unnamed:")
    ]

    if unnamed_columns:
        df = df.drop(columns=unnamed_columns)

    return df


@st.cache_data(show_spinner=False)
def read_excel_sheet(file_bytes: bytes, sheet_name: str) -> pd.DataFrame:
    return clean_dataframe(
        pd.read_excel(
            io.BytesIO(file_bytes),
            sheet_name=sheet_name,
            engine="openpyxl",
        )
    )


def find_column(df: pd.DataFrame, possible_names: list[str]) -> str | None:
    normalized = {
        str(column).strip().lower(): column
        for column in df.columns
    }

    for name in possible_names:
        match = normalized.get(name.strip().lower())
        if match is not None:
            return match

    return None


def safe_numeric(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").fillna(0)


def normalize_sap_quantity(value: object) -> tuple[float, str]:
    """
    Convert the mixed SAP quantity formats used by the current workbook.

    Rules mirrored from the Excel MVP:
    - Numeric SAP values are stored 1,000 times too large: 2000 -> 2.
    - German-formatted text is already expressed in units:
      "1.300,000" -> 1300.
    """
    if pd.isna(value):
        return float("nan"), "Blank"

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) / 1000.0, "Numeric value ÷ 1000"

    text = str(value).replace("\u00a0", "").replace(" ", "").strip()

    if not text:
        return float("nan"), "Blank"

    try:
        if "," in text:
            parsed = float(text.replace(".", "").replace(",", "."))
            return parsed, "German-formatted text"

        if "." in text:
            groups = text.split(".")
            if (
                len(groups) > 1
                and all(group.isdigit() for group in groups)
                and all(len(group) == 3 for group in groups[1:])
            ):
                parsed = float("".join(groups)) / 1000.0
                return parsed, "Grouped text ÷ 1000"

        parsed = float(text) / 1000.0
        return parsed, "Numeric text ÷ 1000"

    except ValueError:
        return float("nan"), "Parse error"


def parse_unit_cost(value: object) -> tuple[float, str]:
    """Read numeric, English-decimal, or German-decimal unit costs."""
    if pd.isna(value):
        return float("nan"), "Blank"

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value), "Numeric value"

    text = str(value).replace("\u00a0", "").replace(" ", "").strip()

    if not text:
        return float("nan"), "Blank"

    try:
        if "," in text:
            parsed = float(text.replace(".", "").replace(",", "."))
            return parsed, "German-formatted text"

        return float(text), "Numeric text"

    except ValueError:
        return float("nan"), "Parse error"


def build_engine_block_1_validation(
    signal_df: pd.DataFrame,
) -> tuple[pd.DataFrame, dict[str, int], pd.DataFrame, list[str]]:
    """
    Calculate Quantity_Num and PO Value in Python, then compare them with Excel.

    This is shadow mode: it validates Python against the frozen Excel benchmark
    without changing queue signals or priorities.
    """
    result = signal_df.copy()

    quantity_col = find_column(result, ["Quantity"])
    cost_col = find_column(result, ["Cost"])
    excel_quantity_col = find_column(result, ["Quantity_Num"])
    excel_po_value_col = find_column(result, ["PO Value"])

    missing_columns = [
        label
        for label, column in (
            ("Quantity", quantity_col),
            ("Cost", cost_col),
            ("Quantity_Num", excel_quantity_col),
            ("PO Value", excel_po_value_col),
        )
        if column is None
    ]

    if missing_columns:
        return result, {}, pd.DataFrame(), missing_columns

    quantity_results = result[quantity_col].apply(normalize_sap_quantity)
    result["Python Quantity_Num"] = quantity_results.apply(lambda item: item[0])
    result["Quantity Parse Method"] = quantity_results.apply(lambda item: item[1])

    cost_results = result[cost_col].apply(parse_unit_cost)
    result["Python Unit Cost"] = cost_results.apply(lambda item: item[0])
    result["Cost Parse Method"] = cost_results.apply(lambda item: item[1])

    result["Python PO Value"] = (
        result["Python Quantity_Num"] * result["Python Unit Cost"]
    )

    result["Excel Quantity_Num"] = pd.to_numeric(
        result[excel_quantity_col],
        errors="coerce",
    )
    result["Excel PO Value"] = pd.to_numeric(
        result[excel_po_value_col],
        errors="coerce",
    )

    quantity_comparable = (
        result["Python Quantity_Num"].notna()
        & result["Excel Quantity_Num"].notna()
    )
    value_comparable = (
        result["Python PO Value"].notna()
        & result["Excel PO Value"].notna()
    )

    result["Quantity Difference"] = (
        result["Python Quantity_Num"] - result["Excel Quantity_Num"]
    )
    result["PO Value Difference"] = (
        result["Python PO Value"] - result["Excel PO Value"]
    )

    result["Quantity Match"] = False
    result.loc[quantity_comparable, "Quantity Match"] = (
        result.loc[quantity_comparable, "Quantity Difference"].abs() <= 0.000001
    )

    result["PO Value Match"] = False
    result.loc[value_comparable, "PO Value Match"] = (
        result.loc[value_comparable, "PO Value Difference"].abs() <= 0.01
    )

    parse_failures = (
        result["Quantity Parse Method"].eq("Parse error")
        | result["Cost Parse Method"].eq("Parse error")
    )

    mismatch_mask = (
        (quantity_comparable & ~result["Quantity Match"])
        | (value_comparable & ~result["PO Value Match"])
        | parse_failures
    )

    metrics = {
        "rows": int(len(result)),
        "quantity_compared": int(quantity_comparable.sum()),
        "quantity_matches": int(
            (quantity_comparable & result["Quantity Match"]).sum()
        ),
        "po_value_compared": int(value_comparable.sum()),
        "po_value_matches": int(
            (value_comparable & result["PO Value Match"]).sum()
        ),
        "parse_failures": int(parse_failures.sum()),
        "mismatches": int(mismatch_mask.sum()),
    }

    reference_columns = [
        find_column(result, ["Material"]),
        find_column(result, ["PR/PO", "PO"]),
        find_column(result, ["Item No", "Item"]),
        find_column(result, ["Supplier"]),
        quantity_col,
        excel_quantity_col,
        "Python Quantity_Num",
        "Quantity Difference",
        "Quantity Parse Method",
        cost_col,
        "Python Unit Cost",
        excel_po_value_col,
        "Python PO Value",
        "PO Value Difference",
        "Cost Parse Method",
    ]

    mismatch_columns = [
        column
        for column in reference_columns
        if column is not None and column in result.columns
    ]

    mismatches = result.loc[mismatch_mask, mismatch_columns].copy()

    rename_map = {
        quantity_col: "Raw Quantity",
        excel_quantity_col: "Excel Quantity_Num",
        cost_col: "Raw Cost",
        excel_po_value_col: "Excel PO Value",
    }

    mismatches = mismatches.rename(columns=rename_map)

    return result, metrics, mismatches, []


def parse_general_number(value: object) -> float:
    """Parse numeric values without applying SAP quantity scaling."""
    parsed, method = parse_unit_cost(value)
    return parsed if method != "Parse error" else float("nan")


def parse_mixed_date_series(series: pd.Series) -> pd.Series:
    """Parse true datetimes, Excel serial dates and European date text."""
    if pd.api.types.is_datetime64_any_dtype(series):
        return pd.to_datetime(series, errors="coerce")

    nonblank = series.dropna()

    if not nonblank.empty:
        sample = nonblank.iloc[0]

        if isinstance(sample, (pd.Timestamp, datetime, date)):
            return pd.to_datetime(series, errors="coerce")

    parsed = pd.Series(pd.NaT, index=series.index, dtype="datetime64[ns]")

    numeric_values = pd.to_numeric(series, errors="coerce")
    numeric_mask = numeric_values.notna() & series.notna()

    if numeric_mask.any():
        plausible_excel_serial = numeric_mask & numeric_values.between(
            1,
            100000,
        )

        if plausible_excel_serial.any():
            parsed.loc[plausible_excel_serial] = pd.to_datetime(
                numeric_values.loc[plausible_excel_serial],
                unit="D",
                origin="1899-12-30",
                errors="coerce",
            )

    text_mask = parsed.isna() & series.notna()

    if text_mask.any():
        parsed.loc[text_mask] = pd.to_datetime(
            series.loc[text_mask],
            errors="coerce",
            dayfirst=True,
        )

    return parsed


def identifier_text(value: object) -> str:
    """Create stable identifiers without trailing .0 from Excel numerics."""
    if pd.isna(value):
        return ""

    if isinstance(value, bool):
        return str(value)

    if isinstance(value, (int, float)):
        numeric = float(value)
        if numeric.is_integer():
            return str(int(numeric))
        return str(value).strip()

    text = str(value).strip()

    if text.endswith(".0"):
        try:
            numeric = float(text)
            if numeric.is_integer():
                return str(int(numeric))
        except ValueError:
            pass

    return text


def build_engine_block_2_validation(
    signal_df: pd.DataFrame,
) -> tuple[pd.DataFrame, dict[str, int], pd.DataFrame, list[str]]:
    """
    Recalculate foundational coverage, timing and grouping fields in Python.

    Shadow mode keeps the Excel outputs active and reports exact differences.
    """
    result = signal_df.copy()

    monthly_col = find_column(result, ["Consumption_Monthly"])
    daily_col = find_column(result, ["Consumption_Daily"])
    safety_col = find_column(result, ["Safety Stock (ZMM_INC)", "Safety Stock"])
    coverage_col = find_column(result, ["SS Coverage Days"])
    reschedule_col = find_column(result, ["Reschedule"])
    date_col = find_column(result, ["Date"])
    delay_col = find_column(result, ["Delay Days"])
    material_col = find_column(result, ["Material"])
    supplier_col = find_column(result, ["Supplier"])
    key_col = find_column(result, ["Material-Supplier Key"])

    missing_columns = [
        label
        for label, column in (
            ("Consumption_Monthly", monthly_col),
            ("Consumption_Daily", daily_col),
            ("Safety Stock", safety_col),
            ("SS Coverage Days", coverage_col),
            ("Reschedule", reschedule_col),
            ("Date", date_col),
            ("Delay Days", delay_col),
            ("Material", material_col),
            ("Supplier", supplier_col),
            ("Material-Supplier Key", key_col),
        )
        if column is None
    ]

    if missing_columns:
        return result, {}, pd.DataFrame(), missing_columns

    monthly = result[monthly_col].apply(parse_general_number)
    safety = result[safety_col].apply(parse_general_number)

    result["Python Consumption_Daily"] = monthly / 30.0
    result["Python SS Coverage Days"] = float("nan")

    positive_daily = result["Python Consumption_Daily"] > 0
    result.loc[positive_daily, "Python SS Coverage Days"] = (
        safety.loc[positive_daily]
        / result.loc[positive_daily, "Python Consumption_Daily"]
    )

    parsed_reschedule = parse_mixed_date_series(result[reschedule_col])
    parsed_date = parse_mixed_date_series(result[date_col])

    result["Python Delay Days"] = (
        parsed_reschedule - parsed_date
    ).dt.days.abs()

    result["Python Material-Supplier Key"] = (
        result[material_col].apply(identifier_text)
        + "|"
        + result[supplier_col].apply(identifier_text)
    )

    comparisons = {
        "Consumption Daily": (
            result["Python Consumption_Daily"],
            pd.to_numeric(result[daily_col], errors="coerce"),
            0.000001,
        ),
        "SS Coverage Days": (
            result["Python SS Coverage Days"],
            pd.to_numeric(result[coverage_col], errors="coerce"),
            0.000001,
        ),
        "Delay Days": (
            result["Python Delay Days"],
            pd.to_numeric(result[delay_col], errors="coerce"),
            0.000001,
        ),
    }

    mismatch_masks = []
    metrics: dict[str, int] = {}

    for metric_name, (python_series, excel_series, tolerance) in comparisons.items():
        comparable = python_series.notna() & excel_series.notna()
        match = pd.Series(False, index=result.index)
        match.loc[comparable] = (
            python_series.loc[comparable] - excel_series.loc[comparable]
        ).abs() <= tolerance

        token = metric_name.lower().replace(" ", "_")
        metrics[f"{token}_compared"] = int(comparable.sum())
        metrics[f"{token}_matches"] = int((comparable & match).sum())
        mismatch_masks.append(comparable & ~match)

    excel_key = result[key_col].fillna("").astype(str).str.strip()
    python_key = result["Python Material-Supplier Key"].fillna("").astype(str).str.strip()
    key_comparable = excel_key.ne("") | python_key.ne("")
    key_match = excel_key.eq(python_key)
    metrics["material-supplier_key_compared"] = int(key_comparable.sum())
    metrics["material-supplier_key_matches"] = int((key_comparable & key_match).sum())
    mismatch_masks.append(key_comparable & ~key_match)

    combined_mismatch = mismatch_masks[0]
    for mask in mismatch_masks[1:]:
        combined_mismatch = combined_mismatch | mask

    metrics["mismatches"] = int(combined_mismatch.sum())

    result["Excel Consumption_Daily"] = pd.to_numeric(
        result[daily_col], errors="coerce"
    )
    result["Excel SS Coverage Days"] = pd.to_numeric(
        result[coverage_col], errors="coerce"
    )
    result["Excel Delay Days"] = pd.to_numeric(
        result[delay_col], errors="coerce"
    )
    result["Excel Material-Supplier Key"] = excel_key

    reference_columns = [
        material_col,
        supplier_col,
        monthly_col,
        "Excel Consumption_Daily",
        "Python Consumption_Daily",
        safety_col,
        "Excel SS Coverage Days",
        "Python SS Coverage Days",
        reschedule_col,
        date_col,
        "Excel Delay Days",
        "Python Delay Days",
        "Excel Material-Supplier Key",
        "Python Material-Supplier Key",
    ]

    mismatch_columns = [
        column
        for column in reference_columns
        if column is not None and column in result.columns
    ]

    mismatches = result.loc[combined_mismatch, mismatch_columns].copy()

    return result, metrics, mismatches, []


RAW_FIELD_ALIASES: dict[str, list[str]] = {
    "Material": ["Material", "Material Number", "Material No"],
    "Material Description": ["Material Description", "Description", "Material Text"],
    "PR/PO": ["PR/PO", "PO", "Purchase Order", "Purchasing Document"],
    "Item No": ["Item No", "Item", "PO Item"],
    "Supplier": ["Supplier", "Vendor", "Vendor Number"],
    "Quantity": ["Quantity", "Open Quantity", "PO Quantity"],
    "Exception": ["Exception", "Exception Code"],
    "Exception Message Description": [
        "Exception Message Description",
        "Exception Message",
        "MRP Exception Text",
    ],
    "Reschedule": ["Reschedule", "Reschedule Date", "Exception Date"],
    "Date": ["Date", "Delivery Date", "PO Delivery Date"],
    "GR Date": ["GR Date", "Goods Receipt Date"],
    "Buyer Code": ["Buyer Code", "Purchasing Group", "Purch. Group", "Buyer"],
    "Consumption_Monthly": ["Consumption_Monthly", "Monthly Consumption"],
    "Cost": ["Cost", "Unit Cost", "Price"],
    "Safety Stock (ZMM_INC)": ["Safety Stock (ZMM_INC)", "Safety Stock"],
    "Current Stock": ["Current Stock", "Stock", "Available Stock"],
}

RAW_REQUIRED_FIELDS = {"Material", "Supplier", "Quantity"}


def load_saved_mapping() -> dict[str, str]:
    if not MAPPING_PATH.exists():
        return {}

    try:
        payload = json.loads(MAPPING_PATH.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_mapping(mapping: dict[str, str]) -> None:
    MAPPING_PATH.write_text(
        json.dumps(mapping, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def default_mapping_for_field(
    dataframe: pd.DataFrame,
    canonical_field: str,
    saved_mapping: dict[str, str],
) -> str:
    saved_column = saved_mapping.get(canonical_field, "")
    if saved_column in dataframe.columns:
        return saved_column

    detected = find_column(
        dataframe,
        RAW_FIELD_ALIASES.get(canonical_field, [canonical_field]),
    )
    return str(detected) if detected is not None else "— Not mapped —"


def build_canonical_raw_dataset(
    raw_df: pd.DataFrame,
    mapping: dict[str, str],
    default_buyer_code: str,
) -> pd.DataFrame:
    canonical = pd.DataFrame(index=raw_df.index)

    for canonical_field, source_column in mapping.items():
        if source_column and source_column != "— Not mapped —":
            canonical[canonical_field] = raw_df[source_column]

    if "Buyer Code" in canonical.columns:
        canonical["Buyer Code"] = (
            canonical["Buyer Code"]
            .apply(identifier_text)
            .replace("", default_buyer_code)
        )
    else:
        canonical["Buyer Code"] = default_buyer_code

    if "Material" in canonical.columns:
        canonical["Material"] = canonical["Material"].apply(identifier_text)

    if "Supplier" in canonical.columns:
        canonical["Supplier"] = canonical["Supplier"].apply(identifier_text)

    if "PR/PO" in canonical.columns:
        canonical["PR/PO"] = canonical["PR/PO"].apply(identifier_text)

    if "Item No" in canonical.columns:
        canonical["Item No"] = canonical["Item No"].apply(identifier_text)

    if "Quantity" in canonical.columns:
        quantity_results = canonical["Quantity"].apply(normalize_sap_quantity)
        canonical["Quantity_Num"] = quantity_results.apply(lambda item: item[0])
        canonical["Quantity Parse Method"] = quantity_results.apply(lambda item: item[1])

    if "Cost" in canonical.columns:
        cost_results = canonical["Cost"].apply(parse_unit_cost)
        canonical["Python Unit Cost"] = cost_results.apply(lambda item: item[0])
        canonical["Cost Parse Method"] = cost_results.apply(lambda item: item[1])

        if "Quantity_Num" in canonical.columns:
            canonical["PO Value"] = (
                canonical["Quantity_Num"] * canonical["Python Unit Cost"]
            )

    if "Consumption_Monthly" in canonical.columns:
        monthly = canonical["Consumption_Monthly"].apply(parse_general_number)
        canonical["Consumption_Daily"] = monthly / 30.0

    if (
        "Safety Stock (ZMM_INC)" in canonical.columns
        and "Consumption_Daily" in canonical.columns
    ):
        safety = canonical["Safety Stock (ZMM_INC)"].apply(parse_general_number)
        canonical["SS Coverage Days"] = float("nan")
        positive_daily = canonical["Consumption_Daily"] > 0
        canonical.loc[positive_daily, "SS Coverage Days"] = (
            safety.loc[positive_daily]
            / canonical.loc[positive_daily, "Consumption_Daily"]
        )

    for date_field in ("Reschedule", "Date", "GR Date"):
        if date_field in canonical.columns:
            canonical[date_field] = parse_mixed_date_series(canonical[date_field])

    if "Reschedule" in canonical.columns and "Date" in canonical.columns:
        canonical["Delay Days"] = (
            canonical["Reschedule"] - canonical["Date"]
        ).dt.days.abs()

    if "Material" in canonical.columns and "Supplier" in canonical.columns:
        canonical["Material-Supplier Key"] = (
            canonical["Material"] + "|" + canonical["Supplier"]
        )

    quality_messages: list[str] = []

    for index in canonical.index:
        row_messages: list[str] = []

        for required_field in RAW_REQUIRED_FIELDS:
            if required_field not in canonical.columns:
                row_messages.append(f"Missing mapped field: {required_field}")
            else:
                value = canonical.at[index, required_field]
                if pd.isna(value) or str(value).strip() == "":
                    row_messages.append(f"Missing {required_field}")

        if (
            "Quantity Parse Method" in canonical.columns
            and canonical.at[index, "Quantity Parse Method"] == "Parse error"
        ):
            row_messages.append("Invalid quantity format")

        if (
            "Cost Parse Method" in canonical.columns
            and canonical.at[index, "Cost Parse Method"] == "Parse error"
        ):
            row_messages.append("Invalid cost format")

        quality_messages.append("; ".join(row_messages))

    canonical["Import Data Quality Flag"] = quality_messages
    canonical.insert(0, "Source Row", raw_df.index + 2)

    return canonical


def run_raw_sap_import_lab() -> None:
    st.subheader("Raw SAP Import Lab")
    st.caption(
        "Map a raw SAP export into VantUP's canonical columns. This mode "
        "calculates the first two Python engine blocks but does not generate "
        "the buyer action queue yet."
    )

    raw_file = st.file_uploader(
        "Upload a raw SAP Excel or CSV export",
        type=["xlsx", "csv"],
        key="raw_sap_uploader",
    )

    if raw_file is None:
        st.info(
            "For an immediate test, upload the current VantUP workbook and "
            "select the Signal1 sheet. Later, use the untouched SAP export."
        )
        return

    try:
        raw_bytes = raw_file.getvalue()

        if raw_file.name.lower().endswith(".csv"):
            raw_df = clean_dataframe(
                pd.read_csv(
                    io.BytesIO(raw_bytes),
                    sep=None,
                    engine="python",
                )
            )
            selected_sheet = "CSV"
        else:
            raw_excel = pd.ExcelFile(
                io.BytesIO(raw_bytes),
                engine="openpyxl",
            )
            default_sheet = (
                raw_excel.sheet_names.index("Signal1")
                if "Signal1" in raw_excel.sheet_names
                else 0
            )
            selected_sheet = st.selectbox(
                "Source sheet",
                raw_excel.sheet_names,
                index=default_sheet,
            )
            raw_df = clean_dataframe(
                pd.read_excel(
                    raw_excel,
                    sheet_name=selected_sheet,
                )
            )
    except Exception as error:
        st.error("The raw source file could not be read.")
        st.exception(error)
        return

    st.success(
        f"Loaded {raw_file.name} — {selected_sheet} "
        f"({len(raw_df):,} rows, {len(raw_df.columns):,} columns)"
    )

    with st.expander("Raw source preview"):
        safe_dataframe(
            raw_df.head(20),
            width="stretch",
            hide_index=True,
        )

    st.markdown("### Column mapping")
    saved_mapping = load_saved_mapping()
    source_options = ["— Not mapped —"] + [str(column) for column in raw_df.columns]
    mapping: dict[str, str] = {}

    mapping_columns = st.columns(3)

    for position, canonical_field in enumerate(RAW_FIELD_ALIASES):
        default_value = default_mapping_for_field(
            raw_df,
            canonical_field,
            saved_mapping,
        )
        default_index = (
            source_options.index(default_value)
            if default_value in source_options
            else 0
        )
        required_suffix = " *" if canonical_field in RAW_REQUIRED_FIELDS else ""

        with mapping_columns[position % 3]:
            mapping[canonical_field] = st.selectbox(
                f"{canonical_field}{required_suffix}",
                source_options,
                index=default_index,
                key=f"raw_mapping_{canonical_field}",
            )

    default_buyer_code = st.selectbox(
        "Default Buyer Code when the source has no buyer value",
        ["B1", "B2", "B3"],
        index=0,
    )

    action_col_1, action_col_2 = st.columns([1, 3])

    with action_col_1:
        if st.button("Save column mapping"):
            save_mapping(mapping)
            st.success(f"Mapping saved locally to {MAPPING_PATH.name}.")

    missing_required_mappings = [
        field
        for field in RAW_REQUIRED_FIELDS
        if mapping.get(field) == "— Not mapped —"
    ]

    if missing_required_mappings:
        st.error(
            "Map these required fields before processing: "
            + ", ".join(sorted(missing_required_mappings))
        )
        return

    canonical = build_canonical_raw_dataset(
        raw_df,
        mapping,
        default_buyer_code,
    )

    invalid_rows = int(
        canonical["Import Data Quality Flag"].fillna("").astype(str).str.len().gt(0).sum()
    )
    buyer_count = int(canonical["Buyer Code"].nunique(dropna=True))
    quantity_count = int(canonical.get("Quantity_Num", pd.Series(dtype=float)).notna().sum())
    po_value_count = int(canonical.get("PO Value", pd.Series(dtype=float)).notna().sum())

    metric_1, metric_2, metric_3, metric_4 = st.columns(4)
    metric_1.metric("Imported rows", f"{len(canonical):,}")
    metric_2.metric("Buyer codes", f"{buyer_count:,}")
    metric_3.metric("Normalized quantities", f"{quantity_count:,}")
    metric_4.metric("Rows with quality flags", f"{invalid_rows:,}")

    if po_value_count:
        st.caption(f"PO value calculated for {po_value_count:,} rows with mapped cost.")

    st.markdown("### Canonical VantUP input preview")
    safe_dataframe(
        canonical.head(100),
        width="stretch",
        hide_index=True,
        height=500,
    )

    st.download_button(
        "Download canonical VantUP input",
        data=canonical.to_csv(index=False).encode("utf-8"),
        file_name="VantUP_Canonical_Input.csv",
        mime="text/csv",
    )



@st.cache_data(show_spinner=False, max_entries=16)
def read_source_sheet(
    file_bytes: bytes,
    sheet_name: str,
    header_row: int,
) -> pd.DataFrame:
    """Read one known source sheet and normalize its column labels."""
    dataframe = pd.read_excel(
        io.BytesIO(file_bytes),
        sheet_name=sheet_name,
        header=header_row,
        engine="openpyxl",
    )
    dataframe = clean_dataframe(dataframe)
    dataframe.columns = [str(column).strip() for column in dataframe.columns]
    return dataframe


SAP_PLANNING_HEADER_SIGNATURE = {
    "Material",
    "MRP elemnt",
    "PR/PO",
    "Exception",
}

EPP_USEFUL_COLUMNS = {
    "Material", "Material Description", "Plant", "MRP Area", "Purch. Grp",
    "MRP elemnt", "PR/PO", "Item No", "Delivery", "Supplier", "Quantity",
    "Exception", "Exception Message Description", "Reschedule", "Release da",
    "Date", "GR Date",
}

COVERAGE_USEFUL_COLUMNS = {
    "Material Number", "Material Description", "Plant", "MRP Area",
    "Supplier Number", "Supplier Name", "First Shortage On",
    "Shortage Quantity", "Current Stock", "Safety Stock",
    "Days' Supply (Working Days)", "Time till Shortage (Calendar Days)",
    "Planned Delivery Time (Calendar Days)",
    "Shortage Duration (Calendar Days)", "Shortage Def. ID",
}

STOCK_USEFUL_COLUMNS = {
    "Material", "Plant", "Storage Location", "Unrestricted Stock",
    "Stock in Quality Inspection", "Blocked Stock", "Stock in Transit",
    "Current Value of Unrestricted Stock", "Base Unit", "Currency",
}


@st.cache_data(show_spinner=False, max_entries=4)
def read_sap_planning_report(file_bytes: bytes) -> pd.DataFrame:
    """
    Read an untouched External Procurement Planning export.

    SAP adds report titles and timestamps above the real table. Their row
    count can change between exports, and users may also rename the worksheet.
    Detecting the table from its SAP column signature lets VantUP accept both
    the former prepared ``SAP Report`` file and the raw ``EPP report`` file.
    """
    excel_file = pd.ExcelFile(
        io.BytesIO(file_bytes),
        engine="openpyxl",
    )

    preferred_names = ["EPP report", "SAP Report"]
    sheet_names = [
        name
        for name in preferred_names
        if name in excel_file.sheet_names
    ]
    sheet_names.extend(
        name
        for name in excel_file.sheet_names
        if name not in sheet_names
    )

    detected_sheet = None
    detected_header_row = None

    for sheet_name in sheet_names:
        preview = pd.read_excel(
            excel_file,
            sheet_name=sheet_name,
            header=None,
            nrows=30,
        )

        for row_number, row in preview.iterrows():
            labels = {
                str(value).strip()
                for value in row.tolist()
                if pd.notna(value) and str(value).strip()
            }

            if SAP_PLANNING_HEADER_SIGNATURE.issubset(labels):
                detected_sheet = sheet_name
                detected_header_row = int(row_number)
                break

        if detected_sheet is not None:
            break

    if detected_sheet is None or detected_header_row is None:
        available = ", ".join(excel_file.sheet_names)
        raise ValueError(
            "VantUP could not find the SAP planning table. Expected a header "
            "row containing Material, MRP elemnt, PR/PO and Exception. "
            f"Worksheets found: {available}."
        )

    dataframe = pd.read_excel(
        excel_file,
        sheet_name=detected_sheet,
        header=detected_header_row,
        usecols=lambda column: str(column).strip() in EPP_USEFUL_COLUMNS,
    )
    dataframe = clean_dataframe(dataframe)
    dataframe.columns = [
        str(column).strip()
        for column in dataframe.columns
    ]

    # The prepared historical file used a truncated supplier-name header.
    # Preserve compatibility if such a column contains data.
    if (
        "Supplier N" in dataframe.columns
        and "Supplier Name" not in dataframe.columns
    ):
        dataframe = dataframe.rename(
            columns={"Supplier N": "Supplier Name"}
        )

    return dataframe


def read_full_sap_export(
    file_bytes: bytes,
    required_headers: set[str],
    report_name: str,
    useful_headers: set[str] | None = None,
) -> pd.DataFrame:
    """Read a full SAP Excel export without requiring a saved layout."""
    excel_file = pd.ExcelFile(io.BytesIO(file_bytes), engine="openpyxl")

    for sheet_name in excel_file.sheet_names:
        preview = pd.read_excel(
            excel_file,
            sheet_name=sheet_name,
            header=None,
            nrows=30,
        )

        for row_number, row in preview.iterrows():
            labels = {
                str(value).strip()
                for value in row.tolist()
                if pd.notna(value) and str(value).strip()
            }

            if required_headers.issubset(labels):
                dataframe = pd.read_excel(
                    excel_file,
                    sheet_name=sheet_name,
                    header=int(row_number),
                    usecols=(
                        (lambda column: str(column).strip() in useful_headers)
                        if useful_headers else None
                    ),
                )
                dataframe = clean_dataframe(dataframe)
                dataframe.columns = [
                    str(column).strip() for column in dataframe.columns
                ]
                return dataframe

    expected = ", ".join(sorted(required_headers))
    raise ValueError(
        f"VantUP could not recognize the {report_name}. Expected columns: "
        f"{expected}."
    )


@st.cache_data(show_spinner=False, max_entries=4)
def read_monitor_material_coverage(file_bytes: bytes) -> pd.DataFrame:
    return read_full_sap_export(
        file_bytes,
        {
            "Material Number",
            "First Shortage On",
            "Current Stock",
            "Safety Stock",
            "Plant",
            "MRP Area",
        },
        "Monitor Material Coverage report",
        COVERAGE_USEFUL_COLUMNS,
    )


@st.cache_data(show_spinner=False, max_entries=4)
def read_stock_multiple_materials(file_bytes: bytes) -> pd.DataFrame:
    return read_full_sap_export(
        file_bytes,
        {
            "Material",
            "Plant",
            "Storage Location",
            "Unrestricted Stock",
            "Current Value of Unrestricted Stock",
        },
        "Stock - Multiple Materials report",
        STOCK_USEFUL_COLUMNS,
    )


@st.cache_data(show_spinner=False, max_entries=3)
def read_benchmark_signal1(file_bytes: bytes) -> pd.DataFrame:
    """Read only Signal1 from the optional validation workbook."""
    excel_file = pd.ExcelFile(
        io.BytesIO(file_bytes),
        engine="openpyxl",
    )

    if "Signal1" not in excel_file.sheet_names:
        raise ValueError("The benchmark workbook has no Signal1 sheet.")

    return clean_dataframe(
        pd.read_excel(
            excel_file,
            sheet_name="Signal1",
        )
    )


def normalize_numeric_identifier(value: object) -> str:
    """
    Normalize identifiers such as PO, item and supplier numbers.

    Examples:
    0050070516 -> 50070516
    00020 -> 20
    4700000539.0 -> 4700000539
    """
    text = identifier_text(value)

    if not text:
        return ""

    if text.isdigit():
        return text.lstrip("0") or "0"

    return text


def normalize_material_identifier(value: object) -> str:
    """
    Normalize material keys while preserving meaningful separators.

    Purely numeric materials lose leading zeroes so Excel numeric and text
    exports can still join. Alphanumeric materials remain unchanged.
    """
    # Excel sometimes auto-formats hyphenated material numbers such as
    # ``10-07-21`` as dates. SAP's other exports keep those identifiers as
    # text, so restore the visible day-month-year identifier before joining.
    if isinstance(value, (pd.Timestamp, datetime, date)):
        text = value.strftime("%d-%m-%y").upper()
    else:
        text = identifier_text(value).upper()

    if text.isdigit():
        return text.lstrip("0") or "0"

    return text


def first_nonblank(series: pd.Series) -> object:
    for value in series:
        if pd.notna(value) and str(value).strip():
            return value
    return None


def combined_confirmation(series: pd.Series) -> str:
    values = {
        str(value).strip()
        for value in series
        if pd.notna(value) and str(value).strip()
    }

    if "Not Confirmed" in values:
        return "Not Confirmed"

    if "Confirmed" in values:
        return "Confirmed"

    return "; ".join(sorted(values))


def prepare_open_po_summary(open_po_df: pd.DataFrame) -> pd.DataFrame:
    """
    Aggregate schedule-line duplicates into one PO-item record.

    Some PO/item combinations occur several times because SAP returns multiple
    delivery schedule lines. Aggregating prevents a one-to-many merge from
    duplicating VantUP exception rows.
    """
    required = {"PurchaseOrder", "ItemNumber"}

    if not required.issubset(open_po_df.columns):
        return pd.DataFrame(
            columns=[
                "__po_key",
                "__item_key",
                "Open PO Buyer Code",
                "Open PO Supplier",
                "Open PO Supplier Name",
                "Open Quantity",
                "Next Delivery Date",
                "Days Overdue",
                "Confirmation",
                "Open PO Schedule Rows",
            ]
        )

    working = open_po_df.copy()
    working["__po_key"] = working["PurchaseOrder"].map(
        normalize_numeric_identifier
    )
    working["__item_key"] = working["ItemNumber"].map(
        normalize_numeric_identifier
    )

    working = working[
        working["__po_key"].ne("")
        & working["__item_key"].ne("")
    ].copy()

    if "OpenQuantity" in working.columns:
        working["__open_quantity"] = working["OpenQuantity"].apply(
            parse_general_number
        )
    else:
        working["__open_quantity"] = float("nan")

    if "NextDeliveryDate" in working.columns:
        working["__next_delivery"] = parse_mixed_date_series(
            working["NextDeliveryDate"]
        )
    else:
        working["__next_delivery"] = pd.NaT

    if "DaysOverdue" in working.columns:
        working["__days_overdue"] = working["DaysOverdue"].apply(
            parse_general_number
        )
    else:
        working["__days_overdue"] = float("nan")

    grouped = (
        working
        .groupby(["__po_key", "__item_key"], as_index=False)
        .agg(
            **{
                "Open PO Buyer Code": (
                    "PurchasingGroup",
                    first_nonblank,
                )
                if "PurchasingGroup" in working.columns
                else ("__po_key", lambda series: None),
                "Open PO Supplier": (
                    "Supplier",
                    first_nonblank,
                )
                if "Supplier" in working.columns
                else ("__po_key", lambda series: None),
                "Open PO Supplier Name": (
                    "SupplierName",
                    first_nonblank,
                )
                if "SupplierName" in working.columns
                else ("__po_key", lambda series: None),
                "Open Quantity": (
                    "__open_quantity",
                    "sum",
                ),
                "Next Delivery Date": (
                    "__next_delivery",
                    "min",
                ),
                "Days Overdue": (
                    "__days_overdue",
                    "max",
                ),
                "Confirmation": (
                    "Confirmation",
                    combined_confirmation,
                )
                if "Confirmation" in working.columns
                else ("__po_key", lambda series: ""),
                "Open PO Schedule Rows": (
                    "__po_key",
                    "size",
                ),
            }
        )
    )

    grouped["Open PO Supplier"] = grouped["Open PO Supplier"].map(
        normalize_numeric_identifier
    )

    return grouped


def prepare_inventory_master(inventory_df: pd.DataFrame) -> pd.DataFrame:
    """Create the material-level enrichment table used by the MVP."""
    if "Item" not in inventory_df.columns:
        return pd.DataFrame(columns=["__material_key"])

    working = inventory_df.copy()
    working["__material_key"] = working["Item"].map(
        normalize_material_identifier
    )

    source_to_target = {
        "Description": "Master Material Description",
        "Buyer": "Master Buyer Code",
        "Lead Time": "Lead Time",
        "Vendor": "Master Vendor",
        "Std Cost": "Cost",
        "ABCXYZ": "ABCXYZ",
        "DOH_Action": "Consumption_Monthly",
        "Minimum Level": "Safety Stock (ZMM_INC)",
        "Current Units": "Current Stock",
    }

    available = ["__material_key"]

    for source_column, target_column in source_to_target.items():
        if source_column in working.columns:
            working[target_column] = working[source_column]
            available.append(target_column)

    master = working[available].drop_duplicates(
        subset=["__material_key"],
        keep="first",
    )

    for numeric_column in (
        "Lead Time",
        "Cost",
        "Consumption_Monthly",
        "Safety Stock (ZMM_INC)",
        "Current Stock",
    ):
        if numeric_column in master.columns:
            master[numeric_column] = master[numeric_column].apply(
                parse_general_number
            )

    return master


def prepare_consumption_reference(
    year_df: pd.DataFrame,
    weekly_df: pd.DataFrame,
) -> pd.DataFrame:
    """
    Prepare actual-consumption reference fields.

    The active MVP consumption input remains Inventory Cost DOH_Action because
    that is what the frozen Excel benchmark uses. These fields are included for
    validation and for the later consumption-method decision.
    """
    result = pd.DataFrame()

    if "Item" in year_df.columns:
        year_working = year_df.copy()
        year_working["__material_key"] = year_working["Item"].map(
            normalize_material_identifier
        )

        if "2026" in year_working.columns:
            year_working["Consumption YTD 2026"] = year_working["2026"].apply(
                parse_general_number
            )
        else:
            year_working["Consumption YTD 2026"] = float("nan")

        year_columns = [
            "__material_key",
            "Consumption YTD 2026",
        ]

        if "Buyer" in year_working.columns:
            year_working["Consumption Buyer Code"] = year_working["Buyer"]
            year_columns.append("Consumption Buyer Code")

        result = year_working[year_columns].drop_duplicates(
            subset=["__material_key"],
            keep="first",
        )

    if "Item" in weekly_df.columns:
        weekly_working = weekly_df.copy()
        weekly_working["__material_key"] = weekly_working["Item"].map(
            normalize_material_identifier
        )

        week_columns = [
            column
            for column in weekly_working.columns
            if str(column).startswith("2026-")
        ]

        if week_columns:
            numeric_weekly = pd.DataFrame(
                {
                    column: weekly_working[column].apply(parse_general_number)
                    for column in week_columns
                }
            )
            weekly_working["Weekly Consumption Total 2026"] = (
                numeric_weekly.sum(axis=1, min_count=1)
            )
            weekly_working["Weeks With Consumption"] = (
                numeric_weekly.notna().sum(axis=1)
            )
        else:
            weekly_working["Weekly Consumption Total 2026"] = float("nan")
            weekly_working["Weeks With Consumption"] = 0

        weekly_summary = weekly_working[
            [
                "__material_key",
                "Weekly Consumption Total 2026",
                "Weeks With Consumption",
            ]
        ].drop_duplicates(
            subset=["__material_key"],
            keep="first",
        )

        if result.empty:
            result = weekly_summary
        else:
            result = result.merge(
                weekly_summary,
                how="outer",
                on="__material_key",
                validate="1:1",
            )

    if result.empty:
        return pd.DataFrame(columns=["__material_key"])

    if {
        "Consumption YTD 2026",
        "Weekly Consumption Total 2026",
    }.issubset(result.columns):
        result["Consumption YTD Reconciliation Difference"] = (
            result["Consumption YTD 2026"]
            - result["Weekly Consumption Total 2026"]
        )

    return result


def prepare_storage_stock(materials_df: pd.DataFrame) -> pd.DataFrame:
    """
    Aggregate storage-location stock by material.

    This file has limited material coverage, so it is used for reconciliation
    only and does not overwrite Inventory Cost Current Units.
    """
    if "Material" not in materials_df.columns:
        return pd.DataFrame(columns=["__material_key"])

    working = materials_df.copy()
    working["__material_key"] = working["Material"].map(
        normalize_material_identifier
    )

    numeric_mapping = {
        "Unrestricted Stock": "Storage Unrestricted Stock",
        "Stock in Quality Inspection": "Storage Quality Stock",
        "Blocked Stock": "Storage Blocked Stock",
    }

    aggregation: dict[str, tuple[str, str]] = {
        "Storage Location Rows": ("__material_key", "size"),
    }

    for source_column, target_column in numeric_mapping.items():
        if source_column in working.columns:
            working[target_column] = working[source_column].apply(
                parse_general_number
            )
            aggregation[target_column] = (target_column, "sum")

    grouped = (
        working
        .groupby("__material_key", as_index=False)
        .agg(**aggregation)
    )

    stock_columns = [
        column
        for column in (
            "Storage Unrestricted Stock",
            "Storage Quality Stock",
            "Storage Blocked Stock",
        )
        if column in grouped.columns
    ]

    if stock_columns:
        grouped["Storage Total Stock"] = grouped[stock_columns].sum(
            axis=1,
            min_count=1,
        )

    return grouped


@st.cache_data(show_spinner=False, max_entries=4)
def build_multisource_dataset(
    sap_df: pd.DataFrame,
    inventory_df: pd.DataFrame,
    consumption_year_df: pd.DataFrame,
    consumption_weekly_df: pd.DataFrame,
    open_po_df: pd.DataFrame,
    materials_df: pd.DataFrame,
    b1_source_code: str,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Build a standardized, enriched exception dataset from the five sources.

    No buyer-signal or priority logic is applied yet. This is the source
    foundation that will feed the next engine migration block.
    """
    required_sap_columns = [
        "Material",
        "Material Description",
        "PR/PO",
        "Item No",
        "Delivery",
        "Supplier",
        "Quantity",
        "Exception",
        "Exception Message Description",
        "Reschedule",
        "Date",
        "GR Date",
        "MRP elemnt",
        "Purch. Grp",
    ]

    missing_sap = [
        column
        for column in required_sap_columns
        if column not in sap_df.columns
    ]

    if missing_sap:
        raise ValueError(
            "SAP Report is missing required columns: "
            + ", ".join(missing_sap)
        )

    base = sap_df.copy()
    base = base[
        base["Exception"]
        .fillna("")
        .astype(str)
        .str.strip()
        .ne("")
    ].copy()

    base = base.rename(
        columns={
            "Purch. Grp": "SAP Buyer Code",
            "MRP elemnt": "MRP Element",
        }
    )

    base["Material"] = base["Material"].map(identifier_text)
    base["Supplier"] = base["Supplier"].map(normalize_numeric_identifier)
    base["PR/PO"] = base["PR/PO"].map(identifier_text)
    base["Item No"] = base["Item No"].map(identifier_text)
    base["Delivery"] = base["Delivery"].map(identifier_text)
    base["Exception"] = base["Exception"].map(identifier_text)

    base["__material_key"] = base["Material"].map(
        normalize_material_identifier
    )
    base["__supplier_key"] = base["Supplier"].map(
        normalize_numeric_identifier
    )
    base["__po_key"] = base["PR/PO"].map(normalize_numeric_identifier)
    base["__item_key"] = base["Item No"].map(normalize_numeric_identifier)

    base["Source Buyer Code"] = (
        base["SAP Buyer Code"]
        .fillna("")
        .astype(str)
        .str.strip()
    )
    base["Buyer Code"] = (
        base["Source Buyer Code"]
        .replace("", "UNASSIGNED")
        .fillna("UNASSIGNED")
    )

    quantity_results = base["Quantity"].apply(normalize_sap_quantity)
    base["Quantity_Num"] = quantity_results.apply(lambda item: item[0])
    base["Quantity Parse Method"] = quantity_results.apply(
        lambda item: item[1]
    )

    for date_column in ("Reschedule", "Release da", "Date", "GR Date"):
        if date_column in base.columns:
            base[date_column] = parse_mixed_date_series(base[date_column])

    inventory_master = prepare_inventory_master(inventory_df)
    base = base.merge(
        inventory_master,
        how="left",
        on="__material_key",
        validate="m:1",
        indicator="Inventory Master Merge",
    )
    base["Inventory Master Match"] = base["Inventory Master Merge"].eq(
        "both"
    )
    base = base.drop(columns=["Inventory Master Merge"])

    if "Cost" in base.columns:
        base["PO Value"] = base["Quantity_Num"] * base["Cost"]

    if "Consumption_Monthly" in base.columns:
        base["Consumption_Daily"] = base["Consumption_Monthly"] / 30.0

    if {
        "Safety Stock (ZMM_INC)",
        "Consumption_Daily",
    }.issubset(base.columns):
        base["SS Coverage Days"] = float("nan")
        positive_consumption = base["Consumption_Daily"] > 0
        base.loc[positive_consumption, "SS Coverage Days"] = (
            base.loc[
                positive_consumption,
                "Safety Stock (ZMM_INC)",
            ]
            / base.loc[positive_consumption, "Consumption_Daily"]
        )

    base["Delay Days"] = (
        base["Reschedule"] - base["Date"]
    ).dt.days.abs()

    base["Material-Supplier Key"] = (
        base["Material"].fillna("").astype(str).str.strip()
        + "|"
        + base["Supplier"].fillna("").astype(str).str.strip()
    )

    open_po_summary = prepare_open_po_summary(open_po_df)
    base = base.merge(
        open_po_summary,
        how="left",
        on=["__po_key", "__item_key"],
        validate="m:1",
        indicator="Open PO Merge",
    )
    base["Open PO Match"] = base["Open PO Merge"].eq("both")
    base = base.drop(columns=["Open PO Merge"])

    consumption_reference = prepare_consumption_reference(
        consumption_year_df,
        consumption_weekly_df,
    )

    if not consumption_reference.empty:
        base = base.merge(
            consumption_reference,
            how="left",
            on="__material_key",
            validate="m:1",
        )

    storage_stock = prepare_storage_stock(materials_df)

    if not storage_stock.empty:
        base = base.merge(
            storage_stock,
            how="left",
            on="__material_key",
            validate="m:1",
        )

    if {
        "Storage Unrestricted Stock",
        "Current Stock",
    }.issubset(base.columns):
        base["Stock Reconciliation Difference"] = (
            base["Storage Unrestricted Stock"]
            - base["Current Stock"]
        )

    base["Buyer Assignment Mismatch"] = False

    if "Master Buyer Code" in base.columns:
        master_buyer = (
            base["Master Buyer Code"]
            .fillna("")
            .astype(str)
            .str.strip()
        )
        source_buyer = (
            base["Source Buyer Code"]
            .fillna("")
            .astype(str)
            .str.strip()
        )
        base["Buyer Assignment Mismatch"] = (
            master_buyer.ne("")
            & source_buyer.ne("")
            & master_buyer.ne(source_buyer)
        )

    supported_exceptions = {"10", "15", "20", "6", "7", "30"}
    quality_flags: list[str] = []

    for _, row in base.iterrows():
        messages: list[str] = []

        if not bool(row.get("Inventory Master Match", False)):
            messages.append("Material missing from Inventory Cost")

        for column, label in (
            ("Cost", "cost"),
            ("Consumption_Monthly", "consumption"),
            ("Safety Stock (ZMM_INC)", "safety stock"),
            ("Current Stock", "current stock"),
        ):
            if column not in base.columns or pd.isna(row.get(column)):
                messages.append(f"Missing {label}")

        exception_code = identifier_text(row.get("Exception"))

        if exception_code in {"10", "15"} and pd.isna(row.get("Reschedule")):
            messages.append("Missing reschedule date")

        if (
            str(row.get("MRP Element") or "").strip() == "POitem"
            and not bool(row.get("Open PO Match", False))
        ):
            messages.append("PO item not found in Open Purchase Orders")

        if bool(row.get("Buyer Assignment Mismatch", False)):
            messages.append(
                "Buyer mismatch: "
                f"SAP {row.get('Source Buyer Code')} vs "
                f"master {row.get('Master Buyer Code')}"
            )

        if exception_code not in supported_exceptions:
            messages.append(f"Unsupported exception code {exception_code}")

        if row.get("Quantity Parse Method") == "Parse error":
            messages.append("Invalid quantity format")

        quality_flags.append("; ".join(messages))

    base["Source Data Quality Flag"] = quality_flags
    base.insert(0, "Source Row", base.index + 1)

    buyer_codes = sorted(
        {
            str(value).strip()
            for value in pd.concat(
                [
                    inventory_df.get(
                        "Buyer",
                        pd.Series(dtype=object),
                    ),
                    open_po_df.get(
                        "PurchasingGroup",
                        pd.Series(dtype=object),
                    ),
                    sap_df.get(
                        "Purch. Grp",
                        pd.Series(dtype=object),
                    ),
                ],
                ignore_index=True,
            )
            if pd.notna(value) and str(value).strip()
        }
    )

    readiness_rows: list[dict[str, object]] = []

    for source_code in buyer_codes:
        inventory_material_count = 0
        open_po_line_count = 0
        exception_row_count = 0

        if {"Buyer", "Item"}.issubset(inventory_df.columns):
            inventory_material_count = int(
                inventory_df.loc[
                    inventory_df["Buyer"]
                    .fillna("")
                    .astype(str)
                    .str.strip()
                    .eq(source_code),
                    "Item",
                ]
                .map(normalize_material_identifier)
                .nunique()
            )

        if "PurchasingGroup" in open_po_df.columns:
            open_po_line_count = int(
                open_po_df["PurchasingGroup"]
                .fillna("")
                .astype(str)
                .str.strip()
                .eq(source_code)
                .sum()
            )

        exception_row_count = int(
            base["Source Buyer Code"]
            .fillna("")
            .astype(str)
            .str.strip()
            .eq(source_code)
            .sum()
        )

        readiness_rows.append(
            {
                "VantUP Buyer": source_code,
                "SAP Buyer Code": source_code,
                "Inventory Materials": inventory_material_count,
                "Open PO Lines": open_po_line_count,
                "Exception Rows": exception_row_count,
                "Readiness": (
                    "Live exception feed"
                    if exception_row_count > 0
                    else "Waiting for SAP exception export"
                ),
            }
        )

    readiness = pd.DataFrame(readiness_rows)

    preferred_columns = [
        "Source Row",
        "Buyer Code",
        "Source Buyer Code",
        "Master Buyer Code",
        "Buyer Assignment Mismatch",
        "Material",
        "Material Description",
        "PR/PO",
        "Item No",
        "Delivery",
        "MRP Element",
        "Supplier",
        "Quantity",
        "Quantity_Num",
        "Exception",
        "Exception Message Description",
        "Reschedule",
        "Release da",
        "Date",
        "GR Date",
        "Cost",
        "PO Value",
        "Consumption_Monthly",
        "Consumption_Daily",
        "Safety Stock (ZMM_INC)",
        "Current Stock",
        "SS Coverage Days",
        "Delay Days",
        "Material-Supplier Key",
        "Open PO Match",
        "Open PO Buyer Code",
        "Open PO Supplier Name",
        "Open Quantity",
        "Next Delivery Date",
        "Days Overdue",
        "Confirmation",
        "Open PO Schedule Rows",
        "Consumption YTD 2026",
        "Weekly Consumption Total 2026",
        "Consumption YTD Reconciliation Difference",
        "Storage Unrestricted Stock",
        "Storage Quality Stock",
        "Storage Blocked Stock",
        "Storage Total Stock",
        "Stock Reconciliation Difference",
        "Source Data Quality Flag",
        "Quantity Parse Method",
    ]

    output_columns = [
        column
        for column in preferred_columns
        if column in base.columns
    ]

    return base[output_columns].copy(), readiness


def prepare_monitor_coverage(coverage_df: pd.DataFrame) -> pd.DataFrame:
    """Create the material/plant/MRP-area coverage facts used by VantUP."""
    required = {"Material Number", "Plant", "MRP Area"}
    missing = sorted(required.difference(coverage_df.columns))

    if missing:
        raise ValueError(
            "Monitor Material Coverage is missing required columns: "
            + ", ".join(missing)
        )

    working = coverage_df.copy()
    working["__material_key"] = working["Material Number"].map(
        normalize_material_identifier
    )
    working["__plant_key"] = working["Plant"].map(
        normalize_numeric_identifier
    )
    working["__mrp_area_key"] = working["MRP Area"].map(
        normalize_numeric_identifier
    )

    source_to_target = {
        "Material Description": "Coverage Material Description",
        "Supplier Number": "Coverage Supplier Number",
        "Supplier Name": "Coverage Supplier Name",
        "First Shortage On": "Coverage First Shortage On",
        "Shortage Quantity": "Coverage Shortage Quantity",
        "Current Stock": "Coverage Current Stock",
        "Safety Stock": "Coverage Safety Stock",
        "Days' Supply (Working Days)": "Coverage Days Supply Working",
        "Time till Shortage (Calendar Days)": (
            "Coverage Time Till Shortage Days"
        ),
        "Planned Delivery Time (Calendar Days)": (
            "Coverage Planned Delivery Time Days"
        ),
        "Shortage Duration (Calendar Days)": (
            "Coverage Shortage Duration Days"
        ),
        "Shortage Def. ID": "Coverage Shortage Definition ID",
    }

    selected = ["__material_key", "__plant_key", "__mrp_area_key"]
    for source, target in source_to_target.items():
        if source in working.columns:
            working[target] = working[source]
            selected.append(target)

    result = working[selected].copy()

    if "Coverage First Shortage On" in result.columns:
        result["Coverage First Shortage On"] = parse_mixed_date_series(
            result["Coverage First Shortage On"]
        )

    for column in (
        "Coverage Shortage Quantity",
        "Coverage Current Stock",
        "Coverage Safety Stock",
        "Coverage Days Supply Working",
        "Coverage Time Till Shortage Days",
        "Coverage Planned Delivery Time Days",
        "Coverage Shortage Duration Days",
    ):
        if column in result.columns:
            result[column] = result[column].apply(parse_general_number)

    # SAP uses 9999 in this report as a horizon sentinel, not as a real
    # business duration. Preserve that meaning explicitly and remove the
    # sentinel from numeric planning fields so it can never become a displayed
    # depletion date or an actionable "in 9999 days" warning.
    shortage_date = result.get(
        "Coverage First Shortage On",
        pd.Series(pd.NaT, index=result.index),
    )
    shortage_quantity = pd.to_numeric(
        result.get(
            "Coverage Shortage Quantity",
            pd.Series(float("nan"), index=result.index),
        ),
        errors="coerce",
    )
    time_to_shortage = pd.to_numeric(
        result.get(
            "Coverage Time Till Shortage Days",
            pd.Series(float("nan"), index=result.index),
        ),
        errors="coerce",
    )
    days_supply = pd.to_numeric(
        result.get(
            "Coverage Days Supply Working",
            pd.Series(float("nan"), index=result.index),
        ),
        errors="coerce",
    )
    no_shortage_within_horizon = (
        pd.to_datetime(shortage_date, errors="coerce").isna()
        & shortage_quantity.fillna(0).le(0)
        & (
            time_to_shortage.ge(COVERAGE_NO_SHORTAGE_SENTINEL_DAYS)
            | days_supply.ge(COVERAGE_NO_SHORTAGE_SENTINEL_DAYS)
        )
    )
    result["Coverage No Shortage Within Horizon"] = (
        no_shortage_within_horizon
    )
    result["Coverage Horizon Sentinel Days"] = pd.concat(
        [time_to_shortage, days_supply],
        axis=1,
    ).max(axis=1)
    for column in (
        "Coverage Time Till Shortage Days",
        "Coverage Days Supply Working",
    ):
        if column in result.columns:
            result.loc[no_shortage_within_horizon, column] = float("nan")

    if "Coverage Supplier Number" in result.columns:
        result["Coverage Supplier Number"] = result[
            "Coverage Supplier Number"
        ].map(normalize_numeric_identifier)

    return result.drop_duplicates(
        subset=["__material_key", "__plant_key", "__mrp_area_key"],
        keep="first",
    )


def prepare_stock_snapshot(stock_df: pd.DataFrame) -> pd.DataFrame:
    """Aggregate the full stock export to material and plant level."""
    required = {"Material", "Plant"}
    missing = sorted(required.difference(stock_df.columns))

    if missing:
        raise ValueError(
            "Stock - Multiple Materials is missing required columns: "
            + ", ".join(missing)
        )

    working = stock_df.copy()
    working["__material_key"] = working["Material"].map(
        normalize_material_identifier
    )
    working["__plant_key"] = working["Plant"].map(
        normalize_numeric_identifier
    )

    numeric_mapping = {
        "Unrestricted Stock": "Stock Unrestricted",
        "Stock in Quality Inspection": "Stock Quality Inspection",
        "Blocked Stock": "Stock Blocked",
        "Stock in Transit": "Stock In Transit",
        "Current Value of Unrestricted Stock": (
            "Stock Current Unrestricted Value"
        ),
    }

    aggregations: dict[str, tuple[str, object]] = {
        "Stock Detail Rows": ("__material_key", "size"),
    }

    for source, target in numeric_mapping.items():
        if source in working.columns:
            working[target] = working[source].apply(parse_general_number)
            aggregations[target] = (
                target,
                lambda series: series.sum(min_count=1),
            )

    for source, target in (
        ("Base Unit", "Stock Base Unit"),
        ("Currency", "Stock Currency"),
    ):
        if source in working.columns:
            aggregations[target] = (source, first_nonblank)

    result = (
        working.groupby(
            ["__material_key", "__plant_key"],
            as_index=False,
            dropna=False,
        )
        .agg(**aggregations)
    )

    result["Stock Unit Value"] = float("nan")
    if {
        "Stock Unrestricted",
        "Stock Current Unrestricted Value",
    }.issubset(result.columns):
        valid_quantity = result["Stock Unrestricted"].abs().gt(0.000001)
        result.loc[valid_quantity, "Stock Unit Value"] = (
            result.loc[
                valid_quantity,
                "Stock Current Unrestricted Value",
            ]
            / result.loc[valid_quantity, "Stock Unrestricted"]
        ).abs()

    return result


PROJECTION_KEY_COLUMNS = ["Material", "Plant", "MRP Area"]
COMMITTED_SUPPLY_ELEMENTS = {"POitem", "ShpgNt"}


def first_valid_number(
    dataframe: pd.DataFrame,
    column: str,
) -> float:
    """Return the first usable numeric group fact without inventing zero."""
    if column not in dataframe.columns:
        return float("nan")
    values = pd.to_numeric(dataframe[column], errors="coerce").dropna()
    return float(values.iloc[0]) if not values.empty else float("nan")


def first_valid_date(
    dataframe: pd.DataFrame,
    column: str,
) -> pd.Timestamp:
    """Return the first usable normalized date from a material group."""
    if column not in dataframe.columns:
        return pd.NaT
    values = pd.to_datetime(dataframe[column], errors="coerce").dropna()
    if values.empty:
        return pd.NaT
    return pd.Timestamp(values.iloc[0]).normalize()


def material_supply_events(
    material_rows: pd.DataFrame,
    evaluation_timestamp: pd.Timestamp,
) -> tuple[float, list[tuple[pd.Timestamp, float]], int]:
    """
    Return PldOrd available now plus future committed supply, counted once.

    PurRqs is deliberately excluded: an unconverted SAP proposal cannot prove
    its own necessity.  Past-due PO receipts are also not assumed received.
    """
    if material_rows.empty:
        return 0.0, [], 0

    supply_elements = set(COMMITTED_SUPPLY_ELEMENTS)
    if PLDORD_AS_AVAILABLE_SUPPLY:
        supply_elements.add("PldOrd")

    supply = material_rows[
        material_rows["MRP Element"].fillna("").astype(str).str.strip().isin(
            supply_elements
        )
    ].copy()
    if supply.empty:
        return 0.0, [], 0

    supply["__supply_quantity"] = pd.to_numeric(
        supply.get(
            "Quantity_Num",
            pd.Series(float("nan"), index=supply.index),
        ),
        errors="coerce",
    ).abs()
    supply["__supply_date"] = pd.to_datetime(
        supply.get("Date", pd.Series(pd.NaT, index=supply.index)),
        errors="coerce",
    ).dt.normalize()

    for column in ("PR/PO", "Item No", "Delivery", "Supplier"):
        if column not in supply.columns:
            supply[column] = ""
        supply[column] = (
            supply[column].fillna("").astype(str).str.strip()
        )

    identity_columns = [
        "MRP Element",
        "PR/PO",
        "Item No",
        "Delivery",
        "Supplier",
        "__supply_date",
        "__supply_quantity",
    ]
    valid_supply = supply[
        supply["__supply_quantity"].notna()
        & supply["__supply_quantity"].gt(0)
        & supply["__supply_date"].notna()
    ].copy()
    before_deduplication = len(valid_supply)
    valid_supply = valid_supply.drop_duplicates(
        subset=identity_columns,
        keep="first",
    )
    duplicate_rows_removed = before_deduplication - len(valid_supply)

    pldord_due = (
        valid_supply["MRP Element"].eq("PldOrd")
        & valid_supply["__supply_date"].le(evaluation_timestamp)
    )
    available_pldord = float(
        valid_supply.loc[pldord_due, "__supply_quantity"].sum()
    )

    future = valid_supply[
        valid_supply["__supply_date"].gt(evaluation_timestamp)
    ].copy()
    if future.empty:
        return available_pldord, [], duplicate_rows_removed

    grouped = (
        future.groupby("__supply_date", as_index=False)[
            "__supply_quantity"
        ]
        .sum()
        .sort_values("__supply_date")
    )
    events = [
        (pd.Timestamp(row["__supply_date"]).normalize(), float(
            row["__supply_quantity"]
        ))
        for _, row in grouped.iterrows()
    ]
    return available_pldord, events, duplicate_rows_removed


def estimate_projection_daily_demand(
    material_rows: pd.DataFrame,
    evaluation_timestamp: pd.Timestamp,
    future_supply_events: list[tuple[pd.Timestamp, float]],
) -> tuple[float, str]:
    """
    Estimate only enough daily demand to test an obvious SAP contradiction.

    This is intentionally not a forecast.  It derives one constant check rate
    from SAP Monitor Material Coverage facts and returns no rate when those
    facts cannot support a defensible calculation.
    """
    current_stock = first_valid_number(material_rows, "Current Stock")
    safety_stock = first_valid_number(
        material_rows,
        "Safety Stock (ZMM_INC)",
    )
    shortage_date = first_valid_date(
        material_rows,
        "Coverage First Shortage On",
    )
    time_to_shortage = first_valid_number(
        material_rows,
        "Coverage Time Till Shortage Days",
    )

    if pd.notna(shortage_date):
        time_to_shortage = float(
            (shortage_date - evaluation_timestamp).days
        )

    supply_before_shortage = False
    if pd.notna(shortage_date):
        supply_before_shortage = any(
            event_date <= shortage_date
            for event_date, _ in future_supply_events
        )

    if (
        pd.notna(current_stock)
        and pd.notna(safety_stock)
        and pd.notna(time_to_shortage)
        and time_to_shortage > 0
        and current_stock > safety_stock
        and not supply_before_shortage
    ):
        daily_demand = (
            current_stock - safety_stock
        ) / float(time_to_shortage)
        if daily_demand > 0:
            return (
                float(daily_demand),
                "SAP stock-to-safety coverage",
            )

    shortage_quantity = first_valid_number(
        material_rows,
        "Coverage Shortage Quantity",
    )
    shortage_duration = first_valid_number(
        material_rows,
        "Coverage Shortage Duration Days",
    )
    if (
        pd.notna(shortage_quantity)
        and pd.notna(shortage_duration)
        and shortage_quantity > 0
        and shortage_duration > 0
    ):
        return (
            float(shortage_quantity / shortage_duration),
            "SAP shortage quantity and duration",
        )

    days_supply_working = first_valid_number(
        material_rows,
        "Coverage Days Supply Working",
    )
    if (
        pd.notna(current_stock)
        and pd.notna(days_supply_working)
        and current_stock > 0
        and days_supply_working > 0
    ):
        calendar_days = max(
            float(days_supply_working),
            float(days_supply_working) * 7.0 / 5.0,
        )
        return (
            float(current_stock / calendar_days),
            "SAP current stock and working-day supply",
        )

    return float("nan"), "Insufficient SAP demand pattern"


def projected_stock_dates(
    evaluation_timestamp: pd.Timestamp,
    initial_stock: float,
    safety_stock: float,
    daily_demand: float,
    future_supply_events: list[tuple[pd.Timestamp, float]],
) -> tuple[pd.Timestamp, pd.Timestamp]:
    """
    Calculate sustained safety depletion and first actual shortage.

    Existing committed receipts may recover an early safety-stock dip.  The
    returned safety date is therefore the first depletion after which stock
    does not recover above safety using the committed supply already in SAP.
    ``NaT`` means that the event was not found inside the available VantUP
    projection horizon; the horizon endpoint is never returned as if it were a
    real calculated business date.
    """
    if (
        pd.isna(initial_stock)
        or pd.isna(safety_stock)
        or pd.isna(daily_demand)
        or daily_demand <= 0
    ):
        return pd.NaT, pd.NaT

    cursor = evaluation_timestamp
    projection_limit = evaluation_timestamp + pd.Timedelta(
        days=PROJECTION_MAX_HORIZON_DAYS
    )
    projected_stock = float(initial_stock)
    safety_candidate = (
        cursor if projected_stock <= safety_stock else pd.NaT
    )
    first_shortage = (
        cursor if projected_stock <= 0 else pd.NaT
    )

    for event_date, event_quantity in sorted(future_supply_events):
        event_date = pd.Timestamp(event_date).normalize()
        if event_date <= cursor:
            continue
        if event_date > projection_limit:
            break
        elapsed_days = int((event_date - cursor).days)
        stock_before_receipt = (
            projected_stock - daily_demand * elapsed_days
        )

        if (
            pd.isna(first_shortage)
            and projected_stock > 0
            and stock_before_receipt <= 0
        ):
            shortage_days = int(
                max(0, math.ceil(
                    projected_stock / daily_demand
                ))
            )
            remaining_horizon_days = max(
                0,
                int((projection_limit - cursor).days),
            )
            if shortage_days <= remaining_horizon_days:
                first_shortage = cursor + pd.Timedelta(
                    days=shortage_days
                )

        if (
            pd.isna(safety_candidate)
            and projected_stock > safety_stock
            and stock_before_receipt <= safety_stock
        ):
            safety_days = int(
                max(0, math.ceil(
                    (projected_stock - safety_stock) / daily_demand
                ))
            )
            remaining_horizon_days = max(
                0,
                int((projection_limit - cursor).days),
            )
            if safety_days <= remaining_horizon_days:
                safety_candidate = cursor + pd.Timedelta(days=safety_days)

        projected_stock = stock_before_receipt + float(event_quantity)
        cursor = event_date
        if projected_stock > safety_stock:
            safety_candidate = pd.NaT
        elif pd.isna(safety_candidate):
            safety_candidate = cursor

    if pd.isna(first_shortage):
        if projected_stock <= 0:
            first_shortage = cursor
        else:
            shortage_days = int(
                math.ceil(projected_stock / daily_demand)
            )
            remaining_horizon_days = max(
                0,
                int((projection_limit - cursor).days),
            )
            if shortage_days <= remaining_horizon_days:
                first_shortage = cursor + pd.Timedelta(
                    days=shortage_days
                )

    if pd.isna(safety_candidate):
        if projected_stock <= safety_stock:
            safety_candidate = cursor
        else:
            safety_days = int(
                math.ceil(
                    (projected_stock - safety_stock) / daily_demand
                )
            )
            remaining_horizon_days = max(
                0,
                int((projection_limit - cursor).days),
            )
            if safety_days <= remaining_horizon_days:
                safety_candidate = cursor + pd.Timedelta(days=safety_days)

    return (
        (
            pd.Timestamp(safety_candidate).normalize()
            if pd.notna(safety_candidate)
            else pd.NaT
        ),
        (
            pd.Timestamp(first_shortage).normalize()
            if pd.notna(first_shortage)
            else pd.NaT
        ),
    )


def build_material_projection_facts(
    enriched: pd.DataFrame,
    evaluation_date: date,
) -> pd.DataFrame:
    """
    Build one small stock-credibility check per material planning segment.

    SAP remains the source of all inputs.  PurRqs is not treated as supply.
    """
    if enriched.empty:
        return pd.DataFrame()

    missing = [
        column
        for column in PROJECTION_KEY_COLUMNS
        if column not in enriched.columns
    ]
    if missing:
        return pd.DataFrame()

    working = enriched.copy()
    evaluation_timestamp = pd.Timestamp(evaluation_date).normalize()
    working["MRP Element"] = (
        working.get(
            "MRP Element",
            pd.Series("", index=working.index, dtype=object),
        )
        .fillna("")
        .astype(str)
        .str.strip()
    )
    release_dates = pd.to_datetime(
        working.get(
            "Release da",
            pd.Series(pd.NaT, index=working.index),
        ),
        errors="coerce",
    ).dt.normalize()
    first_shortage_dates = pd.to_datetime(
        working.get(
            "Coverage First Shortage On",
            pd.Series(pd.NaT, index=working.index),
        ),
        errors="coerce",
    ).dt.normalize()
    lead_times = pd.to_numeric(
        working.get(
            "Lead Time",
            pd.Series(float("nan"), index=working.index),
        ),
        errors="coerce",
    )
    raw_order_by = first_shortage_dates - pd.to_timedelta(
        lead_times.fillna(0) + PR_VALIDATION_CUSHION_DAYS,
        unit="D",
    )
    is_pr = working["MRP Element"].eq("PurRqs")
    due_or_upcoming_pr = (
        is_pr
        & release_dates.notna()
        & release_dates.le(
            evaluation_timestamp
            + pd.Timedelta(days=PR_VALIDATION_TOLERANCE_DAYS)
        )
    )
    exception_codes = working.get(
        "Exception",
        pd.Series("", index=working.index),
    ).map(identifier_text)
    missing_due_release = (
        is_pr & release_dates.isna() & exception_codes.eq("30")
    )
    possible_late_pr = (
        is_pr
        & release_dates.notna()
        & release_dates.gt(
            evaluation_timestamp
            + pd.Timedelta(days=PR_VALIDATION_TOLERANCE_DAYS)
        )
        & raw_order_by.notna()
        & raw_order_by.le(
            evaluation_timestamp
            + pd.Timedelta(days=PR_VALIDATION_TOLERANCE_DAYS)
        )
    )
    coverage_no_shortage = (
        working.get(
            "Coverage No Shortage Within Horizon",
            pd.Series(False, index=working.index),
        )
        .fillna(False)
        .eq(True)
    )
    candidate_mask = (
        working["MRP Element"].eq("PldOrd")
        | due_or_upcoming_pr
        | missing_due_release
        | possible_late_pr
        | coverage_no_shortage
    )
    candidate_keys = working.loc[
        candidate_mask,
        PROJECTION_KEY_COLUMNS,
    ].drop_duplicates()
    if candidate_keys.empty:
        return pd.DataFrame()
    working = working.merge(
        candidate_keys,
        how="inner",
        on=PROJECTION_KEY_COLUMNS,
        validate="m:1",
    )
    records: list[dict[str, object]] = []

    for key, material_rows in working.groupby(
        PROJECTION_KEY_COLUMNS,
        dropna=False,
        sort=False,
    ):
        current_stock = first_valid_number(
            material_rows,
            "Current Stock",
        )
        safety_stock = first_valid_number(
            material_rows,
            "Safety Stock (ZMM_INC)",
        )
        available_pldord, supply_events, duplicates_removed = (
            material_supply_events(
                material_rows,
                evaluation_timestamp,
            )
        )
        effective_stock = (
            current_stock + available_pldord
            if pd.notna(current_stock)
            else float("nan")
        )
        reported_no_shortage = bool(
            material_rows.get(
                "Coverage No Shortage Within Horizon",
                pd.Series(False, index=material_rows.index),
            )
            .fillna(False)
            .eq(True)
            .any()
        )
        if reported_no_shortage:
            daily_demand = float("nan")
            demand_basis = "SAP reports no shortage within its planning horizon"
            projected_safety_date = pd.NaT
            projected_shortage_date = pd.NaT
        else:
            daily_demand, demand_basis = estimate_projection_daily_demand(
                material_rows,
                evaluation_timestamp,
                supply_events,
            )
            projected_safety_date, projected_shortage_date = (
                projected_stock_dates(
                    evaluation_timestamp,
                    effective_stock,
                    safety_stock,
                    daily_demand,
                    supply_events,
                )
            )
        projection_limit = evaluation_timestamp + pd.Timedelta(
            days=PROJECTION_MAX_HORIZON_DAYS
        )

        lead_time = first_valid_number(material_rows, "Lead Time")
        safety_order_by = pd.NaT
        hard_order_by = pd.NaT
        if pd.notna(lead_time) and lead_time >= 0:
            order_offset = pd.Timedelta(
                days=float(lead_time) + PR_VALIDATION_CUSHION_DAYS
            )
            if pd.notna(projected_safety_date):
                safety_order_by = (
                    projected_safety_date - order_offset
                ).normalize()
            if pd.notna(projected_shortage_date):
                hard_order_by = (
                    projected_shortage_date - order_offset
                ).normalize()

        common_projection_inputs = bool(
            pd.notna(effective_stock)
            and pd.notna(safety_stock)
            and pd.notna(lead_time)
            and lead_time >= 0
        )
        no_shortage_state_credible = bool(
            reported_no_shortage
            and common_projection_inputs
            and effective_stock > safety_stock
        )
        calculated_projection_credible = bool(
            not reported_no_shortage
            and common_projection_inputs
            and pd.notna(daily_demand)
            and daily_demand > 0
        )
        projection_confident = bool(
            no_shortage_state_credible or calculated_projection_credible
        )

        if not projection_confident:
            safety_depletion_status = "unavailable"
            actual_shortage_status = "unavailable"
        elif reported_no_shortage:
            safety_depletion_status = "not_found_within_horizon"
            actual_shortage_status = "not_found_within_horizon"
        else:
            safety_depletion_status = (
                "calculated"
                if pd.notna(projected_safety_date)
                else "not_found_within_horizon"
            )
            actual_shortage_status = (
                "calculated"
                if pd.notna(projected_shortage_date)
                else "not_found_within_horizon"
            )
        projection_horizon_limited = bool(
            projection_confident
            and (
                safety_depletion_status == "not_found_within_horizon"
                or actual_shortage_status == "not_found_within_horizon"
            )
        )

        if projection_confident:
            if projection_horizon_limited:
                projection_note = (
                    "No safety-stock depletion or physical shortage was found "
                    "within the available planning horizon; "
                    f"{demand_basis}; PurRqs excluded from supply"
                )
            else:
                projection_note = (
                    f"Calculated from {demand_basis}; PurRqs excluded from "
                    "supply"
                )
        else:
            missing_facts: list[str] = []
            if pd.isna(current_stock):
                missing_facts.append("current stock")
            if pd.isna(safety_stock):
                missing_facts.append("safety stock")
            if pd.isna(daily_demand) or daily_demand <= 0:
                missing_facts.append("usable SAP demand pattern")
            if pd.isna(lead_time) or lead_time < 0:
                missing_facts.append("lead time")
            if (
                reported_no_shortage
                and pd.notna(effective_stock)
                and pd.notna(safety_stock)
                and effective_stock <= safety_stock
            ):
                missing_facts.append(
                    "contradictory no-shortage and safety-stock facts"
                )
            projection_note = (
                "Missing or ambiguous " + ", ".join(missing_facts)
                if missing_facts
                else "Projection unavailable"
            )

        record = {
            column: value
            for column, value in zip(PROJECTION_KEY_COLUMNS, key)
        }
        record.update(
            {
                "Python PldOrd Available Quantity": available_pldord,
                "Python PldOrd Duplicate Rows Removed": duplicates_removed,
                "Python Effective Current Stock": effective_stock,
                "Python Projection Daily Demand": daily_demand,
                "Python Projection Demand Basis": demand_basis,
                "Python Projection Supply Events JSON": json.dumps(
                    [
                        [event_date.date().isoformat(), quantity]
                        for event_date, quantity in supply_events
                    ],
                    separators=(",", ":"),
                ),
                "Python Projected Safety Stock Depletion Date": (
                    projected_safety_date
                ),
                "Python Projected Actual Shortage Date": (
                    projected_shortage_date
                ),
                "Python Safety Stock Depletion Status": (
                    safety_depletion_status
                ),
                "Python Actual Shortage Status": (
                    actual_shortage_status
                ),
                "Python Projection Horizon End": projection_limit,
                "Python Safety Stock Protection Order By Date": (
                    safety_order_by
                ),
                "Python Hard Shortage Prevention Order By Date": (
                    hard_order_by
                ),
                "Python Projection Confident": projection_confident,
                "Python Projection Confidence": projection_note,
                "Python Projection Horizon Limited": (
                    projection_horizon_limited
                ),
            }
        )
        records.append(record)

    return pd.DataFrame(records)


def attach_material_projection_facts(
    enriched: pd.DataFrame,
    evaluation_date: date,
) -> pd.DataFrame:
    """Attach the isolated projection check to every related SAP line."""
    facts = build_material_projection_facts(enriched, evaluation_date)
    if facts.empty:
        return enriched.copy()
    projection_columns = [
        column
        for column in facts.columns
        if column not in PROJECTION_KEY_COLUMNS
    ]
    clean_enriched = enriched.drop(
        columns=[
            column
            for column in projection_columns
            if column in enriched.columns
        ],
        errors="ignore",
    )
    return clean_enriched.merge(
        facts,
        how="left",
        on=PROJECTION_KEY_COLUMNS,
        validate="m:1",
    )


@st.cache_data(show_spinner=False, max_entries=4)
def build_sap_native_dataset(
    sap_df: pd.DataFrame,
    coverage_df: pd.DataFrame,
    stock_df: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build VantUP's source layer from the three untouched SAP reports."""
    required_sap_columns = {
        "Material",
        "Material Description",
        "Plant",
        "MRP Area",
        "Purch. Grp",
        "MRP elemnt",
        "PR/PO",
        "Item No",
        "Delivery",
        "Supplier",
        "Quantity",
        "Exception",
        "Exception Message Description",
        "Reschedule",
        "Release da",
        "Date",
        "GR Date",
    }
    missing = sorted(required_sap_columns.difference(sap_df.columns))

    if missing:
        raise ValueError(
            "External Procurement Planning is missing required columns: "
            + ", ".join(missing)
        )

    base = sap_df.copy().rename(
        columns={
            "Purch. Grp": "SAP Buyer Code",
            "MRP elemnt": "MRP Element",
        }
    )

    # Keep all PRs, including the many future PRs without an exception code.
    # Release date, not exception 30 alone, determines PO-creation timing.
    base["Material"] = base["Material"].map(normalize_material_identifier)
    base["Plant"] = base["Plant"].map(identifier_text)
    base["MRP Area"] = base["MRP Area"].map(identifier_text)
    base["Supplier"] = base["Supplier"].map(normalize_numeric_identifier)
    base["PR/PO"] = base["PR/PO"].map(identifier_text)
    base["Item No"] = base["Item No"].map(identifier_text)
    base["Delivery"] = base["Delivery"].map(identifier_text)
    base["Exception"] = base["Exception"].map(identifier_text)
    base["MRP Element"] = (
        base["MRP Element"].fillna("").astype(str).str.strip()
    )

    base["__material_key"] = base["Material"].map(
        normalize_material_identifier
    )
    base["__plant_key"] = base["Plant"].map(normalize_numeric_identifier)
    base["__mrp_area_key"] = base["MRP Area"].map(
        normalize_numeric_identifier
    )
    base["__supplier_key"] = base["Supplier"].map(
        normalize_numeric_identifier
    )

    base["Source Buyer Code"] = (
        base["SAP Buyer Code"].fillna("").astype(str).str.strip()
    )
    base["Buyer Code"] = (
        base["Source Buyer Code"].replace("", "UNASSIGNED").fillna(
            "UNASSIGNED"
        )
    )

    quantity_results = base["Quantity"].apply(normalize_sap_quantity)
    base["Quantity_Num"] = quantity_results.apply(lambda item: item[0])
    base["Quantity Parse Method"] = quantity_results.apply(
        lambda item: item[1]
    )

    for date_column in ("Reschedule", "Release da", "Date", "GR Date"):
        base[date_column] = parse_mixed_date_series(base[date_column])

    coverage = prepare_monitor_coverage(coverage_df)
    base = base.merge(
        coverage,
        how="left",
        on=["__material_key", "__plant_key", "__mrp_area_key"],
        validate="m:1",
        indicator="Coverage Merge",
    )
    base["Coverage Match"] = base["Coverage Merge"].eq("both")
    base = base.drop(columns=["Coverage Merge"])

    stock = prepare_stock_snapshot(stock_df)
    base = base.merge(
        stock,
        how="left",
        on=["__material_key", "__plant_key"],
        validate="m:1",
        indicator="Stock Merge",
    )
    base["Stock Match"] = base["Stock Merge"].eq("both")
    base = base.drop(columns=["Stock Merge"])

    base["Current Stock"] = base.get(
        "Coverage Current Stock",
        pd.Series(float("nan"), index=base.index),
    )
    base["Safety Stock (ZMM_INC)"] = base.get(
        "Coverage Safety Stock",
        pd.Series(float("nan"), index=base.index),
    )
    base["SS Coverage Days"] = base.get(
        "Coverage Days Supply Working",
        pd.Series(float("nan"), index=base.index),
    )
    base["Lead Time"] = base.get(
        "Coverage Planned Delivery Time Days",
        pd.Series(float("nan"), index=base.index),
    )
    base["Cost"] = base.get(
        "Stock Unit Value",
        pd.Series(float("nan"), index=base.index),
    )
    base["PO Value"] = base["Quantity_Num"] * base["Cost"]
    base["Delay Days"] = (base["Reschedule"] - base["Date"]).dt.days.abs()

    base["Material-Supplier Key"] = (
        base["Material"].fillna("").astype(str).str.strip()
        + "|"
        + base["Supplier"].fillna("").astype(str).str.strip()
    )

    supported_exceptions = {"", "10", "15", "20", "6", "7", "30"}
    quality_flags: list[str] = []

    for _, row in base.iterrows():
        messages: list[str] = []
        element = str(row.get("MRP Element") or "").strip()
        exception_code = identifier_text(row.get("Exception"))

        if not str(row.get("Material") or "").strip():
            messages.append("Missing material")
        if row.get("Quantity Parse Method") == "Parse error":
            messages.append("Invalid quantity format")
        if exception_code in {"10", "15"} and pd.isna(
            row.get("Reschedule")
        ):
            messages.append("Missing reschedule date")
        if exception_code in {"10", "15", "6", "7"} and pd.isna(
            row.get("Date")
        ):
            messages.append("Missing receipt date")
        if element == "PurRqs" and pd.isna(row.get("Release da")):
            messages.append("Missing SAP release date")
        if exception_code not in supported_exceptions:
            messages.append(f"Unsupported exception code {exception_code}")

        quality_flags.append("; ".join(messages))

    base["Source Data Quality Flag"] = quality_flags
    base.insert(0, "Source Row", range(1, len(base) + 1))

    buyer_codes = sorted(
        {
            str(value).strip()
            for value in base["Source Buyer Code"]
            if pd.notna(value) and str(value).strip()
        }
    )
    readiness = pd.DataFrame(
        [
            {
                "VantUP Buyer": buyer,
                "SAP Buyer Code": buyer,
                "Planning Rows": int(base["Source Buyer Code"].eq(buyer).sum()),
                "Readiness": "SAP-native queue ready",
            }
            for buyer in buyer_codes
        ]
    )

    preferred_columns = [
        "Source Row", "Buyer Code", "Source Buyer Code", "Material",
        "Material Description", "Plant", "MRP Area", "MRP Element",
        "PR/PO", "Item No", "Delivery", "Supplier", "Supplier Name",
        "Quantity", "Quantity_Num", "Exception",
        "Exception Message Description", "Reschedule", "Release da", "Date",
        "GR Date", "Coverage First Shortage On",
        "Coverage Time Till Shortage Days", "Coverage Shortage Quantity",
        "Coverage Shortage Duration Days", "Coverage Days Supply Working",
        "Coverage Planned Delivery Time Days", "Coverage Current Stock",
        "Coverage Safety Stock", "Coverage Shortage Definition ID",
        "Coverage No Shortage Within Horizon",
        "Coverage Horizon Sentinel Days",
        "Coverage Supplier Number", "Coverage Supplier Name", "Coverage Match",
        "Current Stock", "Safety Stock (ZMM_INC)", "SS Coverage Days",
        "Lead Time", "Stock Unrestricted", "Stock Quality Inspection",
        "Stock Blocked", "Stock In Transit", "Stock Unit Value",
        "Stock Currency", "Stock Match", "Cost", "PO Value", "Delay Days",
        "Material-Supplier Key", "Source Data Quality Flag",
        "Quantity Parse Method",
    ]
    output_columns = [
        column for column in preferred_columns if column in base.columns
    ]
    return base[output_columns].copy(), readiness



BUYER_MRP_ELEMENTS = {"POitem", "ShpgNt", "PurRqs"}


def select_buyer_mrp_elements(enriched: pd.DataFrame) -> pd.DataFrame:
    """
    Keep buyer-owned action lines.

    PldOrd remains outside the queue because it is supply evidence, not an
    action for the buyer; its quantity is already attached by the projection
    layer before this filter runs.
    """
    mrp_element = (
        enriched.get(
            "MRP Element",
            pd.Series("", index=enriched.index, dtype=object),
        )
        .fillna("")
        .astype(str)
        .str.strip()
    )
    return enriched[mrp_element.isin(BUYER_MRP_ELEMENTS)].copy()


SIGNAL_RANKS = {
    "Production Stop": 900,
    "Past Due PO": 800,
    "PR Timing Appears Late": 750,
    "Create PO Overdue": 700,
    "Create PO Today": 600,
    "Critical Pull-In": 500,
    "Upcoming PO": 400,
    "Safety-Stock Pull-In": 300,
    "Cancel PO": 200,
    "Cancel PR": 200,
    "PushBack1": 100,
    "PushBack2": 90,
    "Review PR Timing": 80,
    "Check PR Reality": 70,
    # Legacy labels remain available for the frozen benchmark screens.
    "Past Due": 800,
    "Create PO": 600,
    "Depletion of Safety Stock": 300,
    "Inventory OK": 0,
}

BUYER_ACTIONS = {
    "Production Stop": (
        "Pull in / escalate supplier, review full PO package"
    ),
    "Past Due": (
        "Expedite overdue PO, request confirmed delivery date"
    ),
    "Past Due PO": (
        "Expedite overdue PO and obtain a confirmed delivery date"
    ),
    "Create PO Overdue": "Create the overdue PO from the purchase requisition",
    "Create PO Today": "Create the PO from the purchase requisition today",
    "Critical Pull-In": (
        "Pull in supply; SAP safety-stock threshold is within seven days"
    ),
    "Upcoming PO": (
        "Prepare the PO; SAP release date falls within the next seven days"
    ),
    "PR Timing Appears Late": (
        "Review the shortage risk and create or bring forward the PO if needed"
    ),
    "Review PR Timing": (
        "Review demand, MRP settings, lot size and linked requirements before "
        "ordering"
    ),
    "Check PR Reality": (
        "Check stock, demand, dates and lead time in SAP before ordering"
    ),
    "Safety-Stock Pull-In": (
        "Pull in or confirm supply to protect or recover safety stock"
    ),
    "Create PO": "Create PO from purchase requisition",
    "Depletion of Safety Stock": (
        "Pull in or confirm supply, monitor safety stock consumption"
    ),
    "Cancel PO": "Validate demand and cancel if no requirement",
    "Cancel PR": "Validate demand and cancel purchase requisition",
    "PushBack1": "Push out PO >90 days to reduce inventory exposure",
    "PushBack2": "Push out PO 60-90 days to reduce inventory exposure",
    "Inventory OK": "No buyer action required",
}


def combine_quality_messages(*messages: object) -> str:
    unique_messages: list[str] = []

    for message in messages:
        text = str(message or "").strip()

        if not text or text.lower() == "nan":
            continue

        for part in text.split(";"):
            cleaned = part.strip()

            if cleaned and cleaned not in unique_messages:
                unique_messages.append(cleaned)

    return "; ".join(unique_messages)


@st.cache_data(show_spinner=False, max_entries=8)
def build_line_decision_rules(
    enriched: pd.DataFrame,
    evaluation_date: date,
) -> pd.DataFrame:
    """
    Recreate the Excel line-level buyer-signal logic in Python.

    This block deliberately stops before package bundling and queue ranking.
    Block 4 will turn these line decisions into one lead work package.
    """
    result = enriched.copy()
    evaluation_timestamp = pd.Timestamp(evaluation_date).normalize()

    for date_column in ("Reschedule", "Release da", "Date", "GR Date"):
        if date_column in result.columns:
            result[date_column] = pd.to_datetime(
                result[date_column],
                errors="coerce",
            )

    if "Release da" not in result.columns:
        result["Release da"] = pd.NaT

    result["Exception Code"] = result["Exception"].map(identifier_text)
    result["MRP Element"] = (
        result.get(
            "MRP Element",
            pd.Series("", index=result.index, dtype=object),
        )
        .fillna("")
        .astype(str)
        .str.strip()
    )
    is_purchase_requisition = result["MRP Element"].eq("PurRqs")
    is_shipping_notification = result["MRP Element"].eq("ShpgNt")

    for numeric_column in (
        "Consumption_Daily",
        "Safety Stock (ZMM_INC)",
        "Current Stock",
        "Delay Days",
        "SS Coverage Days",
        "PO Value",
        "Quantity_Num",
    ):
        if numeric_column not in result.columns:
            result[numeric_column] = float("nan")
        else:
            result[numeric_column] = pd.to_numeric(
                result[numeric_column],
                errors="coerce",
            )

    result["Python Delay Days"] = (
        result["Reschedule"] - result["Date"]
    ).dt.days.abs()

    result["Rule Evaluation Date"] = evaluation_timestamp
    result["Python Decision Rules"] = 0.0
    result["Python Buyer Signal"] = "Inventory OK"
    result["Python Production Stop Days"] = 0.0
    result["Python Stop Start Date"] = pd.NaT
    result["Python Safety Stock Remaining Days"] = float("nan")
    result["Python Past Due Days"] = 0.0
    result["Python PO Creation Due Days"] = (
        evaluation_timestamp
        - result["Release da"].dt.normalize()
    ).dt.days

    exception_10 = result["Exception Code"].eq("10")
    exception_15 = result["Exception Code"].eq("15")
    exception_20 = result["Exception Code"].eq("20")
    exception_30 = result["Exception Code"].eq("30")
    exception_6_or_7 = result["Exception Code"].isin({"6", "7"})

    valid_delay = result["Python Delay Days"].notna()
    valid_shortage_inputs = (
        exception_10
        & result["Reschedule"].notna()
        & result["Date"].notna()
        & result["Safety Stock (ZMM_INC)"].notna()
        & result["Consumption_Daily"].notna()
        & result["Consumption_Daily"].gt(0)
        & valid_delay
    )

    result.loc[
        valid_shortage_inputs,
        "Python Decision Rules",
    ] = (
        result.loc[
            valid_shortage_inputs,
            "Safety Stock (ZMM_INC)",
        ]
        - (
            result.loc[
                valid_shortage_inputs,
                "Consumption_Daily",
            ]
            * result.loc[valid_shortage_inputs, "Python Delay Days"]
        )
    )

    # Excel uses the date gap itself as Decision Rules for Reschedule-out.
    result.loc[
        exception_15 & valid_delay,
        "Python Decision Rules",
    ] = result.loc[
        exception_15 & valid_delay,
        "Python Delay Days",
    ]

    receipt_past_due_mask = (
        result["Date"].notna()
        & result["Date"].lt(evaluation_timestamp)
        & (
            exception_6_or_7
            | (
                exception_10
                & result["Reschedule"].isna()
            )
        )
    )
    pr_creation_due_mask = (
        is_purchase_requisition
        & exception_30
        & (
            result["Release da"].isna()
            | result["Release da"].le(evaluation_timestamp)
        )
    )
    pr_creation_overdue_mask = (
        is_purchase_requisition
        & exception_30
        & result["Release da"].notna()
        & result["Release da"].lt(evaluation_timestamp)
    )
    pr_creation_now_mask = (
        pr_creation_due_mask
        & ~pr_creation_overdue_mask
    )
    past_due_mask = receipt_past_due_mask | pr_creation_overdue_mask

    production_stop_mask = (
        valid_shortage_inputs
        & result["Python Decision Rules"].lt(0)
        & ~past_due_mask
    )

    safety_stock_mask = (
        valid_shortage_inputs
        & result["Python Decision Rules"].ge(0)
        & ~past_due_mask
    )

    pushback_1_mask = (
        exception_15
        & valid_delay
        & result["Python Delay Days"].gt(90)
    )

    pushback_2_mask = (
        exception_15
        & valid_delay
        & result["Python Delay Days"].gt(60)
        & result["Python Delay Days"].le(90)
    )

    result.loc[
        exception_20 & ~is_purchase_requisition,
        "Python Buyer Signal",
    ] = "Cancel PO"
    result.loc[
        exception_20 & is_purchase_requisition,
        "Python Buyer Signal",
    ] = "Cancel PR"
    result.loc[pushback_2_mask, "Python Buyer Signal"] = "PushBack2"
    result.loc[pushback_1_mask, "Python Buyer Signal"] = "PushBack1"
    result.loc[safety_stock_mask, "Python Buyer Signal"] = (
        "Depletion of Safety Stock"
    )
    result.loc[production_stop_mask, "Python Buyer Signal"] = (
        "Production Stop"
    )
    result.loc[receipt_past_due_mask, "Python Buyer Signal"] = "Past Due"
    result.loc[pr_creation_now_mask, "Python Buyer Signal"] = "Create PO"
    result.loc[pr_creation_overdue_mask, "Python Buyer Signal"] = "Past Due"

    result.loc[
        production_stop_mask,
        "Python Production Stop Days",
    ] = (
        -result.loc[
            production_stop_mask,
            "Python Decision Rules",
        ]
        / result.loc[
            production_stop_mask,
            "Consumption_Daily",
        ]
    )

    result.loc[
        production_stop_mask,
        "Python Stop Start Date",
    ] = (
        result.loc[production_stop_mask, "Date"]
        - pd.to_timedelta(
            result.loc[
                production_stop_mask,
                "Python Production Stop Days",
            ],
            unit="D",
        )
    )

    result.loc[
        safety_stock_mask,
        "Python Safety Stock Remaining Days",
    ] = (
        result.loc[safety_stock_mask, "SS Coverage Days"]
        - result.loc[safety_stock_mask, "Python Delay Days"]
    )

    result.loc[
        receipt_past_due_mask,
        "Python Past Due Days",
    ] = (
        evaluation_timestamp
        - result.loc[receipt_past_due_mask, "Date"].dt.normalize()
    ).dt.days.clip(lower=0)

    result.loc[
        pr_creation_overdue_mask,
        "Python Past Due Days",
    ] = (
        evaluation_timestamp
        - result.loc[
            pr_creation_overdue_mask,
            "Release da",
        ].dt.normalize()
    ).dt.days.clip(lower=0)

    result["Python Signal Rank"] = (
        result["Python Buyer Signal"]
        .map(SIGNAL_RANKS)
        .fillna(0)
        .astype(int)
    )

    result["Python Buyer Action"] = (
        result["Python Buyer Signal"]
        .map(BUYER_ACTIONS)
        .fillna("No buyer action required")
    )

    supplier_present = (
        result.get(
            "Supplier",
            pd.Series("", index=result.index, dtype=object),
        )
        .fillna("")
        .astype(str)
        .str.strip()
        .ne("")
    )
    result["Python Supplier Status"] = "Supplier missing"
    result.loc[
        supplier_present,
        "Python Supplier Status",
    ] = "Supplier assigned"
    result.loc[
        is_purchase_requisition & ~supplier_present,
        "Python Supplier Status",
    ] = "Define supplier at PO creation"

    pr_action_prefix = pd.Series(
        "",
        index=result.index,
        dtype=object,
    )
    pr_action_prefix.loc[is_purchase_requisition & supplier_present] = ""
    pr_action_prefix.loc[
        is_purchase_requisition & ~supplier_present
    ] = "Define supplier, then "

    result.loc[
        is_purchase_requisition
        & result["Python Buyer Signal"].eq("Create PO"),
        "Python Buyer Action",
    ] = (
        pr_action_prefix
        + "create PO from purchase requisition"
    )
    result.loc[
        is_purchase_requisition
        & result["Python Buyer Signal"].eq("Past Due"),
        "Python Buyer Action",
    ] = (
        pr_action_prefix
        + "create overdue PO from purchase requisition now"
    )
    result.loc[
        is_purchase_requisition
        & result["Python Buyer Signal"].eq("Production Stop"),
        "Python Buyer Action",
    ] = (
        pr_action_prefix
        + "create PO immediately and pull in supply"
    )
    result.loc[
        is_purchase_requisition
        & result["Python Buyer Signal"].eq(
            "Depletion of Safety Stock"
        ),
        "Python Buyer Action",
    ] = (
        pr_action_prefix
        + "create PO and confirm delivery before safety-stock depletion"
    )
    result.loc[
        is_purchase_requisition
        & result["Python Buyer Signal"].isin({"PushBack1", "PushBack2"}),
        "Python Buyer Action",
    ] = "Reschedule purchase requisition and defer PO creation"
    result.loc[
        is_purchase_requisition
        & result["Python Buyer Signal"].eq("Cancel PR"),
        "Python Buyer Action",
    ] = "Validate demand and cancel purchase requisition"

    scheduled_pr = (
        is_purchase_requisition
        & exception_30
        & result["Release da"].gt(evaluation_timestamp)
    )
    result.loc[
        scheduled_pr,
        "Python Buyer Action",
    ] = (
        "PO creation scheduled for "
        + result.loc[scheduled_pr, "Release da"].dt.strftime("%Y-%m-%d")
    )

    result.loc[
        is_shipping_notification
        & result["Python Buyer Signal"].ne("Inventory OK"),
        "Python Buyer Action",
    ] = (
        result.loc[
            is_shipping_notification
            & result["Python Buyer Signal"].ne("Inventory OK"),
            "Python Buyer Action",
        ]
        + ". Locate the PO line by material, delivery date and quantity"
    )

    result["Python Document Type"] = "Purchase Order"
    result.loc[
        is_purchase_requisition,
        "Python Document Type",
    ] = "Purchase Requisition"
    result.loc[
        is_shipping_notification,
        "Python Document Type",
    ] = "PO Receipt (ShpgNt)"

    execution_references: list[str] = []
    for _, row in result.iterrows():
        element = str(row.get("MRP Element") or "").strip()
        document = str(row.get("PR/PO") or "").strip()
        item = str(row.get("Item No") or "").strip()
        delivery = str(row.get("Delivery") or "").strip()

        if element == "ShpgNt":
            reference = f"PO {document}; item not provided by SAP"
            if delivery:
                reference += f"; delivery reference {delivery}"
            reference += "; locate by material, date and quantity"
        elif element == "PurRqs":
            reference = f"PR {document}"
            if item:
                reference += f" / item {item}"
        else:
            reference = f"PO {document}"
            if item:
                reference += f" / item {item}"

        execution_references.append(reference)

    result["Python Execution Reference"] = execution_references

    result["Python Work Package ID"] = (
        result["Material-Supplier Key"]
        .fillna("")
        .astype(str)
        .str.strip()
        + "|"
        + result["Python Buyer Signal"]
    )

    risk_display: list[str] = []
    quality_display: list[str] = []

    for _, row in result.iterrows():
        signal = str(row.get("Python Buyer Signal") or "")
        po_value = pd.to_numeric(
            pd.Series([row.get("PO Value")]),
            errors="coerce",
        ).iloc[0]
        delay_days = pd.to_numeric(
            pd.Series([row.get("Delay Days")]),
            errors="coerce",
        ).iloc[0]
        stop_days = pd.to_numeric(
            pd.Series([row.get("Python Production Stop Days")]),
            errors="coerce",
        ).iloc[0]
        remaining_days = pd.to_numeric(
            pd.Series(
                [row.get("Python Safety Stock Remaining Days")]
            ),
            errors="coerce",
        ).iloc[0]
        past_due_days = pd.to_numeric(
            pd.Series([row.get("Python Past Due Days")]),
            errors="coerce",
        ).iloc[0]

        if signal == "Production Stop" and pd.notna(stop_days):
            risk = f"{stop_days:.1f} line production stop days"
        elif signal == "Past Due" and pd.notna(past_due_days):
            risk = f"{int(round(past_due_days))} days past due"
        elif (
            signal == "Depletion of Safety Stock"
            and pd.notna(remaining_days)
        ):
            risk = (
                f"{remaining_days:.1f} safety-stock days remaining"
            )
        elif signal in {"Cancel PO", "Cancel PR"} and pd.notna(po_value):
            risk = f"€{po_value:,.0f} cancel opportunity"
        elif signal == "Create PO":
            risk = "PO creation due now"
        elif signal in {"PushBack1", "PushBack2"}:
            value_text = (
                f"€{po_value:,.0f}"
                if pd.notna(po_value)
                else "Value unavailable"
            )
            delay_text = (
                f"{int(round(delay_days))} days"
                if pd.notna(delay_days)
                else "delay unavailable"
            )
            risk = f"{value_text} / {delay_text} pushback"
        else:
            risk = ""

        risk_display.append(risk)

        extra_quality: list[str] = []

        if not str(row.get("Material") or "").strip():
            extra_quality.append("Missing material")

        if (
            str(row.get("MRP Element") or "").strip() != "PurRqs"
            and not str(row.get("Supplier") or "").strip()
        ):
            extra_quality.append("Missing supplier")

        if pd.isna(row.get("Quantity_Num")):
            extra_quality.append("Invalid quantity")

        if pd.isna(row.get("PO Value")):
            extra_quality.append("Missing cost or PO value")

        if signal in {
            "Production Stop",
            "Depletion of Safety Stock",
        }:
            if pd.isna(row.get("Consumption_Daily")):
                extra_quality.append("Missing consumption/day")

            if pd.isna(row.get("Safety Stock (ZMM_INC)")):
                extra_quality.append("Missing safety stock")

            if pd.isna(row.get("Reschedule")):
                extra_quality.append("Missing reschedule date")

        if (
            str(row.get("Exception Code") or "") in {"10", "15"}
            and pd.isna(row.get("Date"))
        ):
            extra_quality.append("Missing PO date")

        quality_display.append(
            combine_quality_messages(
                row.get("Source Data Quality Flag", ""),
                "; ".join(extra_quality),
            )
        )

    result["Python Package Risk Display"] = risk_display
    result["Python Data Quality Flag"] = quality_display

    preferred_columns = [
        "Source Row",
        "Buyer Code",
        "Source Buyer Code",
        "Material",
        "Material Description",
        "MRP Element",
        "PR/PO",
        "Item No",
        "Delivery",
        "Supplier",
        "Quantity",
        "Quantity_Num",
        "Exception",
        "Exception Code",
        "Exception Message Description",
        "Reschedule",
        "Release da",
        "Date",
        "GR Date",
        "Consumption_Daily",
        "Safety Stock (ZMM_INC)",
        "Current Stock",
        "SS Coverage Days",
        "Delay Days",
        "Python Delay Days",
        "Cost",
        "PO Value",
        "Python Decision Rules",
        "Python Buyer Signal",
        "Python Production Stop Days",
        "Python Stop Start Date",
        "Python Safety Stock Remaining Days",
        "Python Past Due Days",
        "Python PO Creation Due Days",
        "Python Signal Rank",
        "Python Buyer Action",
        "Python Supplier Status",
        "Python Document Type",
        "Python Execution Reference",
        "Python Package Risk Display",
        "Python Data Quality Flag",
        "Material-Supplier Key",
        "Python Work Package ID",
    ]

    output_columns = [
        column
        for column in preferred_columns
        if column in result.columns
    ]

    return result[output_columns].copy()


@st.cache_data(show_spinner=False, max_entries=8)
def parse_projection_supply_events(
    value: object,
) -> list[tuple[pd.Timestamp, float]]:
    """Defensively decode the compact material projection event list."""
    try:
        raw_events = json.loads(str(value or "[]"))
    except (TypeError, ValueError, json.JSONDecodeError):
        return []

    events: list[tuple[pd.Timestamp, float]] = []
    if not isinstance(raw_events, list):
        return events
    for item in raw_events:
        if not isinstance(item, list) or len(item) != 2:
            continue
        event_date = pd.to_datetime(item[0], errors="coerce")
        quantity = pd.to_numeric(
            pd.Series([item[1]]),
            errors="coerce",
        ).iloc[0]
        if pd.isna(event_date) or pd.isna(quantity) or quantity <= 0:
            continue
        events.append(
            (pd.Timestamp(event_date).normalize(), float(quantity))
        )
    return sorted(events)


def projected_stock_on_date(
    evaluation_timestamp: pd.Timestamp,
    target_date: pd.Timestamp,
    initial_stock: float,
    daily_demand: float,
    future_supply_events: list[tuple[pd.Timestamp, float]],
) -> float:
    """Return stock before an unconverted PR is added on its receipt date."""
    if (
        pd.isna(target_date)
        or pd.isna(initial_stock)
        or pd.isna(daily_demand)
        or daily_demand <= 0
    ):
        return float("nan")

    target = max(
        pd.Timestamp(target_date).normalize(),
        evaluation_timestamp,
    )
    cursor = evaluation_timestamp
    stock = float(initial_stock)
    for event_date, event_quantity in future_supply_events:
        if event_date > target:
            break
        elapsed_days = max(0, int((event_date - cursor).days))
        stock -= daily_demand * elapsed_days
        stock += float(event_quantity)
        cursor = event_date
    stock -= daily_demand * max(0, int((target - cursor).days))
    return float(stock)


def validate_purrqs_row(
    row: pd.Series,
    evaluation_timestamp: pd.Timestamp,
) -> dict[str, object]:
    """Validate one SAP PurRqs line without creating a replacement plan."""
    base_signal = str(row.get("Python Buyer Signal") or "Inventory OK")
    result: dict[str, object] = {
        "signal": base_signal,
        "timing_result": "Valid PurRqs",
        "timing_explanation": "",
        "calculated_order_by": pd.NaT,
        "quantity_warning": "",
        "coverage_after_pr_days": float("nan"),
    }

    if str(row.get("MRP Element") or "").strip() != "PurRqs":
        return result
    exception_code = str(row.get("Exception Code") or "").strip()
    if exception_code in {"15", "20"}:
        return result

    release_date = pd.to_datetime(row.get("Release da"), errors="coerce")
    if pd.notna(release_date):
        release_date = pd.Timestamp(release_date).normalize()
    safety_order_by = pd.to_datetime(
        row.get("Python Safety Stock Protection Order By Date"),
        errors="coerce",
    )
    hard_order_by = pd.to_datetime(
        row.get("Python Hard Shortage Prevention Order By Date"),
        errors="coerce",
    )
    valid_order_dates = [
        pd.Timestamp(value).normalize()
        for value in (safety_order_by, hard_order_by)
        if pd.notna(value)
    ]
    calculated_order_by = (
        min(valid_order_dates) if valid_order_dates else pd.NaT
    )
    result["calculated_order_by"] = calculated_order_by

    exception_30_without_date = (
        exception_code == "30" and pd.isna(release_date)
    )
    due_soon = exception_30_without_date or (
        pd.notna(release_date)
        and release_date
        <= evaluation_timestamp + pd.Timedelta(
            days=PR_VALIDATION_TOLERANCE_DAYS
        )
    )
    confidence_value = row.get("Python Projection Confident", False)
    projection_confident = (
        confidence_value is True
        or str(confidence_value).strip().lower() in {"true", "1"}
    )
    safety_status = str(
        row.get("Python Safety Stock Depletion Status") or ""
    ).strip()
    shortage_status = str(
        row.get("Python Actual Shortage Status") or ""
    ).strip()
    no_depletion_within_horizon = (
        safety_status == "not_found_within_horizon"
        and shortage_status == "not_found_within_horizon"
    )

    if (
        projection_confident
        and no_depletion_within_horizon
        and due_soon
    ):
        result.update(
            {
                "signal": "Review PR Timing",
                "timing_result": "Review PR Timing",
                "timing_explanation": (
                    "SAP requests this purchase requisition now, but no "
                    "safety-stock depletion or physical shortage was found "
                    "within the available planning horizon. Review demand, "
                    "MRP parameters, lot size and linked requirements before "
                    "ordering."
                ),
            }
        )
    elif (
        not projection_confident
        or (pd.isna(release_date) and not exception_30_without_date)
        or pd.isna(calculated_order_by)
    ):
        if due_soon:
            result.update(
                {
                    "signal": "Check PR Reality",
                    "timing_result": "Check PR Reality",
                    "timing_explanation": (
                        "Key stock, demand, date or lead-time facts are "
                        "missing or unclear. Check SAP before ordering."
                    ),
                }
            )
    else:
        tolerance = pd.Timedelta(days=PR_VALIDATION_TOLERANCE_DAYS)
        actionable_order_by = (
            evaluation_timestamp + tolerance
        )
        if (
            release_date > calculated_order_by + tolerance
            and calculated_order_by <= actionable_order_by
        ):
            result.update(
                {
                    "signal": "PR Timing Appears Late",
                    "timing_result": "PR Timing Appears Late",
                    "timing_explanation": (
                        "VantUP projects that stock protection is needed by "
                        f"{calculated_order_by.date().isoformat()}, before "
                        f"SAP's PR date {release_date.date().isoformat()}."
                    ),
                }
            )
        elif due_soon and release_date < calculated_order_by - tolerance:
            result.update(
                {
                    "signal": "Review PR Timing",
                    "timing_result": "Review PR Timing",
                    "timing_explanation": (
                        "SAP requests a purchase requisition now, but current "
                        "projected stock appears sufficient beyond the "
                        "relevant lead-time horizon. Review demand, MRP "
                        "parameters, lot size and linked requirements before "
                        "ordering."
                    ),
                }
            )

    pr_quantity = pd.to_numeric(
        pd.Series([row.get("Quantity_Num")]),
        errors="coerce",
    ).iloc[0]
    pr_receipt_date = pd.to_datetime(row.get("Date"), errors="coerce")
    initial_stock = pd.to_numeric(
        pd.Series([row.get("Python Effective Current Stock")]),
        errors="coerce",
    ).iloc[0]
    daily_demand = pd.to_numeric(
        pd.Series([row.get("Python Projection Daily Demand")]),
        errors="coerce",
    ).iloc[0]
    if (
        projection_confident
        and no_depletion_within_horizon
        and due_soon
        and pd.notna(pr_quantity)
        and pr_quantity > 0
    ):
        result["quantity_warning"] = (
            "PR quantity may create excess stock. Review lot size and future "
            "demand."
        )
    elif (
        projection_confident
        and pd.notna(pr_quantity)
        and pr_quantity > 0
        and pd.notna(pr_receipt_date)
        and pd.notna(initial_stock)
        and pd.notna(daily_demand)
        and daily_demand > 0
    ):
        stock_before_pr = projected_stock_on_date(
            evaluation_timestamp,
            pd.Timestamp(pr_receipt_date).normalize(),
            float(initial_stock),
            float(daily_demand),
            parse_projection_supply_events(
                row.get("Python Projection Supply Events JSON")
            ),
        )
        if pd.notna(stock_before_pr):
            coverage_after_pr = max(
                0.0,
                (stock_before_pr + float(pr_quantity)) / float(daily_demand),
            )
            result["coverage_after_pr_days"] = coverage_after_pr
            if coverage_after_pr > PR_EXCESS_COVERAGE_DAYS:
                result["quantity_warning"] = (
                    "PR quantity may create excess stock. Review lot size "
                    "and future demand."
                )

    return result


def apply_purrqs_validation(
    result: pd.DataFrame,
    evaluation_timestamp: pd.Timestamp,
) -> pd.DataFrame:
    """Apply the narrow validation only to SAP purchase requisition lines."""
    output = result.copy()
    is_pr = output["MRP Element"].eq("PurRqs")
    output["Python PR Timing Result"] = ""
    output.loc[is_pr, "Python PR Timing Result"] = "Valid PurRqs"
    output["Python PR Timing Explanation"] = ""
    output["Python PR Quantity Warning"] = ""
    output["Python Projected Coverage After PR Days"] = float("nan")

    order_dates = pd.concat(
        [
            pd.to_datetime(
                output["Python Safety Stock Protection Order By Date"],
                errors="coerce",
            ),
            pd.to_datetime(
                output["Python Hard Shortage Prevention Order By Date"],
                errors="coerce",
            ),
        ],
        axis=1,
    )
    output["Python PR Calculated Order By Date"] = order_dates.min(axis=1)
    release_dates = pd.to_datetime(
        output["Release da"],
        errors="coerce",
    ).dt.normalize()
    exception_30_without_date = (
        output["Exception Code"].eq("30") & release_dates.isna()
    )
    due_soon = (
        release_dates.notna()
        & release_dates.le(
            evaluation_timestamp
            + pd.Timedelta(days=PR_VALIDATION_TOLERANCE_DAYS)
        )
    ) | exception_30_without_date
    calculated_order_by = pd.to_datetime(
        output["Python PR Calculated Order By Date"],
        errors="coerce",
    ).dt.normalize()
    confidence = output.get(
        "Python Projection Confident",
        pd.Series(False, index=output.index),
    ).eq(True)
    safety_status = (
        output.get(
            "Python Safety Stock Depletion Status",
            pd.Series("", index=output.index),
        )
        .fillna("")
        .astype(str)
        .str.strip()
    )
    shortage_status = (
        output.get(
            "Python Actual Shortage Status",
            pd.Series("", index=output.index),
        )
        .fillna("")
        .astype(str)
        .str.strip()
    )
    no_depletion_within_horizon = (
        safety_status.eq("not_found_within_horizon")
        & shortage_status.eq("not_found_within_horizon")
    )
    eligible_pr = (
        is_pr & ~output["Exception Code"].isin({"15", "20"})
    )
    tolerance = pd.Timedelta(days=PR_VALIDATION_TOLERANCE_DAYS)
    actionable_order_by = evaluation_timestamp + tolerance

    check_reality = (
        eligible_pr
        & due_soon
        & (
            ~confidence
            | (
                release_dates.isna()
                & ~exception_30_without_date
            )
            | (
                calculated_order_by.isna()
                & ~no_depletion_within_horizon
            )
        )
    )
    timing_late = (
        eligible_pr
        & confidence
        & release_dates.notna()
        & calculated_order_by.notna()
        & release_dates.gt(calculated_order_by + tolerance)
        & calculated_order_by.le(actionable_order_by)
    )
    timing_premature_from_date = (
        eligible_pr
        & confidence
        & due_soon
        & release_dates.notna()
        & calculated_order_by.notna()
        & release_dates.lt(calculated_order_by - tolerance)
    )
    timing_premature_no_depletion = (
        eligible_pr
        & confidence
        & due_soon
        & no_depletion_within_horizon
    )
    timing_premature = (
        timing_premature_from_date | timing_premature_no_depletion
    )

    output.loc[check_reality, "Python Buyer Signal"] = "Check PR Reality"
    output.loc[
        check_reality,
        "Python PR Timing Result",
    ] = "Check PR Reality"
    output.loc[
        check_reality,
        "Python PR Timing Explanation",
    ] = (
        "Key stock, demand, date or lead-time facts are missing or unclear. "
        "Check SAP before ordering."
    )

    output.loc[timing_late, "Python Buyer Signal"] = (
        "PR Timing Appears Late"
    )
    output.loc[
        timing_late,
        "Python PR Timing Result",
    ] = "PR Timing Appears Late"
    output.loc[
        timing_late,
        "Python PR Timing Explanation",
    ] = (
        "VantUP projects that stock protection is needed by "
        + calculated_order_by.loc[timing_late].dt.strftime("%Y-%m-%d")
        + ", before SAP's PR date "
        + release_dates.loc[timing_late].dt.strftime("%Y-%m-%d")
        + "."
    )

    output.loc[timing_premature, "Python Buyer Signal"] = (
        "Review PR Timing"
    )
    output.loc[
        timing_premature,
        "Python PR Timing Result",
    ] = "Review PR Timing"
    output.loc[
        timing_premature_from_date,
        "Python PR Timing Explanation",
    ] = (
        "SAP requests a purchase requisition now, but current projected stock "
        "appears sufficient beyond the relevant lead-time horizon. Review "
        "demand, MRP parameters, lot size and linked requirements before "
        "ordering."
    )
    output.loc[
        timing_premature_no_depletion,
        "Python PR Timing Explanation",
    ] = (
        "SAP requests this purchase requisition now, but no safety-stock "
        "depletion or physical shortage was found within the available "
        "planning horizon. Review demand, MRP parameters, lot size and linked "
        "requirements before ordering."
    )

    quantity_candidates = (
        eligible_pr
        & confidence
        & (due_soon | timing_late)
    )
    for index in output.index[quantity_candidates]:
        validation = validate_purrqs_row(
            output.loc[index],
            evaluation_timestamp,
        )
        output.at[index, "Python PR Quantity Warning"] = str(
            validation["quantity_warning"]
        )
        output.at[index, "Python Projected Coverage After PR Days"] = float(
            validation["coverage_after_pr_days"]
        )

    timing_difference = (
        pd.to_datetime(output["Release da"], errors="coerce").dt.normalize()
        - pd.to_datetime(
            output["Python PR Calculated Order By Date"],
            errors="coerce",
        ).dt.normalize()
    ).dt.days
    output["Python PR Timing Difference Days"] = timing_difference
    output["Python PR Timing Lateness Days"] = timing_difference.clip(lower=0)
    output["Python PR Timing Prematurity Days"] = (
        -timing_difference
    ).clip(lower=0)
    return output


def build_sap_native_line_decision_rules(
    enriched: pd.DataFrame,
    evaluation_date: date,
) -> pd.DataFrame:
    """Apply the agreed SAP-native buyer priority hierarchy."""
    result = enriched.copy()
    evaluation_timestamp = pd.Timestamp(evaluation_date).normalize()

    for date_column in (
        "Reschedule",
        "Release da",
        "Date",
        "GR Date",
        "Coverage First Shortage On",
        "Python Projected Safety Stock Depletion Date",
        "Python Projected Actual Shortage Date",
        "Python Projection Horizon End",
        "Python Safety Stock Protection Order By Date",
        "Python Hard Shortage Prevention Order By Date",
    ):
        if date_column not in result.columns:
            result[date_column] = pd.NaT
        result[date_column] = pd.to_datetime(
            result[date_column], errors="coerce"
        )

    numeric_columns = (
        "Delay Days",
        "PO Value",
        "Quantity_Num",
        "Coverage Time Till Shortage Days",
        "Coverage Shortage Quantity",
        "Coverage Days Supply Working",
        "Coverage Planned Delivery Time Days",
        "Safety Stock (ZMM_INC)",
        "Current Stock",
        "Python PldOrd Available Quantity",
        "Python Effective Current Stock",
        "Python Projection Daily Demand",
    )
    for column in numeric_columns:
        if column not in result.columns:
            result[column] = float("nan")
        result[column] = pd.to_numeric(result[column], errors="coerce")

    result["Exception Code"] = result["Exception"].map(identifier_text)
    result["MRP Element"] = (
        result["MRP Element"].fillna("").astype(str).str.strip()
    )
    is_pr = result["MRP Element"].eq("PurRqs")
    is_shpgnt = result["MRP Element"].eq("ShpgNt")
    is_po_receipt = result["MRP Element"].isin({"POitem", "ShpgNt"})

    result["Python Delay Days"] = (
        result["Reschedule"] - result["Date"]
    ).dt.days.abs()
    result["Python Delay Days"] = result["Python Delay Days"].fillna(
        result["Delay Days"]
    )
    result["Python PO Creation Due Days"] = (
        evaluation_timestamp - result["Release da"].dt.normalize()
    ).dt.days
    result["Python Days Until Release"] = (
        result["Release da"].dt.normalize() - evaluation_timestamp
    ).dt.days

    time_till_shortage = result[
        "Coverage Time Till Shortage Days"
    ].copy()
    shortage_date_gap = (
        result["Coverage First Shortage On"].dt.normalize()
        - evaluation_timestamp
    ).dt.days
    time_till_shortage = time_till_shortage.fillna(shortage_date_gap)
    projected_safety_gap = (
        result["Python Projected Safety Stock Depletion Date"]
        - evaluation_timestamp
    ).dt.days
    projection_confident = (
        result.get(
            "Python Projection Confident",
            pd.Series(False, index=result.index),
        )
        .eq(True)
    )
    no_safety_depletion_within_horizon = (
        result.get(
            "Python Safety Stock Depletion Status",
            pd.Series("", index=result.index),
        )
        .fillna("")
        .astype(str)
        .str.strip()
        .eq("not_found_within_horizon")
    )
    time_till_shortage.loc[
        projection_confident & no_safety_depletion_within_horizon
    ] = float("nan")
    projection_override = (
        projection_confident
        & result["Python Projected Safety Stock Depletion Date"].notna()
        & result["Python PldOrd Available Quantity"].fillna(0).gt(0)
    )
    time_till_shortage.loc[projection_override] = (
        projected_safety_gap.loc[projection_override]
    )
    result["Python Days to Shortage"] = time_till_shortage
    result["Python Planned Delivery Time Days"] = result[
        "Coverage Planned Delivery Time Days"
    ]
    result["Python Coverage Tie Rank"] = (
        -time_till_shortage
    ).fillna(-1_000_000.0)
    result["Python Lead Time Tie Rank"] = result[
        "Python Planned Delivery Time Days"
    ].fillna(-1.0)

    exception_10 = result["Exception Code"].eq("10")
    exception_15 = result["Exception Code"].eq("15")
    exception_20 = result["Exception Code"].eq("20")
    exception_30 = result["Exception Code"].eq("30")
    exception_6_or_7 = result["Exception Code"].isin({"6", "7"})

    coverage_active = (
        time_till_shortage.notna() & time_till_shortage.le(0)
    )
    coverage_critical = time_till_shortage.gt(0) & time_till_shortage.le(7)

    # Monitor Material Coverage evaluates the configured shortage definition.
    # In this pilot that threshold includes safety stock, so an active shortage
    # does not by itself prove that physical inventory is exhausted.  Reserve
    # the Production Stop label for an active shortage with current physical
    # stock at or below zero; otherwise exception 10 remains a safety-stock
    # pull-in signal.
    current_stock = result["Python Effective Current Stock"].fillna(
        result["Current Stock"]
    )
    physical_stockout_confirmed = (
        current_stock.notna() & current_stock.le(0)
    )
    safety_stock_breach_active = (
        coverage_active & ~physical_stockout_confirmed
    )

    receipt_past_due = (
        is_po_receipt
        & result["Date"].notna()
        & result["Date"].lt(evaluation_timestamp)
        & (exception_6_or_7 | (exception_10 & result["Reschedule"].isna()))
    )
    pr_not_reschedule_or_cancel = is_pr & ~exception_15 & ~exception_20
    pr_overdue = (
        pr_not_reschedule_or_cancel
        & result["Release da"].notna()
        & result["Release da"].lt(evaluation_timestamp)
    )
    pr_today = (
        pr_not_reschedule_or_cancel
        & result["Release da"].notna()
        & result["Release da"].eq(evaluation_timestamp)
    ) | (
        pr_not_reschedule_or_cancel
        & exception_30
        & result["Release da"].isna()
    )
    pr_upcoming = (
        pr_not_reschedule_or_cancel
        & result["Python Days Until Release"].between(1, 7, inclusive="both")
    )

    production_stop = coverage_active & physical_stockout_confirmed & (
        (is_po_receipt & (receipt_past_due | exception_10))
        | (pr_not_reschedule_or_cancel & (pr_overdue | pr_today))
    )
    critical_pull_in = (
        exception_10 & coverage_critical & ~receipt_past_due & ~production_stop
    )
    standard_pull_in = (
        exception_10
        & ~receipt_past_due
        & ~production_stop
        & ~critical_pull_in
        & ~(
            projection_confident
            & no_safety_depletion_within_horizon
        )
    )
    pushback_1 = exception_15 & result["Python Delay Days"].gt(90)
    pushback_2 = exception_15 & ~pushback_1

    result["Rule Evaluation Date"] = evaluation_timestamp
    result["Python Decision Rules"] = 0.0
    result["Python Buyer Signal"] = "Inventory OK"
    result["Python Physical Stockout Confirmed"] = (
        physical_stockout_confirmed
    )
    result["Python Safety Stock Breach Active"] = (
        safety_stock_breach_active
    )
    result["Python Production Stop Days"] = 0.0
    result["Python Stop Start Date"] = pd.NaT
    result["Python Safety Stock Remaining Days"] = time_till_shortage
    result["Python Past Due Days"] = 0.0

    result.loc[exception_20 & ~is_pr, "Python Buyer Signal"] = "Cancel PO"
    result.loc[exception_20 & is_pr, "Python Buyer Signal"] = "Cancel PR"
    result.loc[pushback_2, "Python Buyer Signal"] = "PushBack2"
    result.loc[pushback_1, "Python Buyer Signal"] = "PushBack1"
    result.loc[standard_pull_in, "Python Buyer Signal"] = (
        "Safety-Stock Pull-In"
    )
    result.loc[pr_upcoming, "Python Buyer Signal"] = "Upcoming PO"
    result.loc[critical_pull_in, "Python Buyer Signal"] = "Critical Pull-In"
    result.loc[pr_today, "Python Buyer Signal"] = "Create PO Today"
    result.loc[pr_overdue, "Python Buyer Signal"] = "Create PO Overdue"
    result.loc[receipt_past_due, "Python Buyer Signal"] = "Past Due PO"
    result.loc[production_stop, "Python Buyer Signal"] = "Production Stop"

    result.loc[receipt_past_due, "Python Past Due Days"] = (
        evaluation_timestamp
        - result.loc[receipt_past_due, "Date"].dt.normalize()
    ).dt.days.clip(lower=0)
    result.loc[pr_overdue, "Python Past Due Days"] = result.loc[
        pr_overdue, "Python PO Creation Due Days"
    ].clip(lower=0)
    result.loc[production_stop, "Python Production Stop Days"] = (
        -time_till_shortage.loc[production_stop]
    ).clip(lower=0)
    result.loc[production_stop, "Python Stop Start Date"] = result.loc[
        production_stop, "Python Projected Actual Shortage Date"
    ].fillna(
        result.loc[production_stop, "Coverage First Shortage On"]
    )

    result = apply_purrqs_validation(
        result,
        evaluation_timestamp,
    )

    result["Python Signal Rank"] = (
        result["Python Buyer Signal"].map(SIGNAL_RANKS).fillna(0).astype(int)
    )
    result["Python Buyer Action"] = (
        result["Python Buyer Signal"]
        .map(BUYER_ACTIONS)
        .fillna("No buyer action required")
    )

    supplier_present = (
        result["Supplier"].fillna("").astype(str).str.strip().ne("")
    )
    result["Python Supplier Status"] = "Supplier missing"
    result.loc[supplier_present, "Python Supplier Status"] = "Supplier assigned"
    result.loc[is_pr & ~supplier_present, "Python Supplier Status"] = (
        "Define supplier at PO creation"
    )
    pr_prefix = pd.Series("", index=result.index, dtype=object)
    pr_prefix.loc[is_pr & ~supplier_present] = "Define supplier, then "

    result.loc[is_pr & result["Python Buyer Signal"].eq("Create PO Overdue"),
               "Python Buyer Action"] = (
        pr_prefix + "create the overdue PO from the purchase requisition now"
    )
    result.loc[is_pr & result["Python Buyer Signal"].eq("Create PO Today"),
               "Python Buyer Action"] = (
        pr_prefix + "create the PO from the purchase requisition today"
    )
    result.loc[is_pr & result["Python Buyer Signal"].eq("Upcoming PO"),
               "Python Buyer Action"] = (
        pr_prefix
        + "prepare the PO for SAP release on "
        + result["Release da"].dt.strftime("%Y-%m-%d").fillna("the due date")
    )
    result.loc[is_pr & result["Python Buyer Signal"].eq("Production Stop"),
               "Python Buyer Action"] = (
        pr_prefix + "create the PO immediately and escalate supply"
    )
    result.loc[is_pr & result["Python Buyer Signal"].eq("Critical Pull-In"),
               "Python Buyer Action"] = (
        pr_prefix
        + "bring forward PO creation; SAP safety-stock threshold is within seven days"
    )
    result.loc[is_pr & result["Python Buyer Signal"].eq(
        "Safety-Stock Pull-In"
    ), "Python Buyer Action"] = (
        pr_prefix + "review the PR and bring forward PO creation"
    )
    result.loc[is_pr & result["Python Buyer Signal"].isin(
        {"PushBack1", "PushBack2"}
    ), "Python Buyer Action"] = (
        "Reschedule the purchase requisition and defer PO creation"
    )
    result.loc[is_pr & result["Python Buyer Signal"].eq("Cancel PR"),
               "Python Buyer Action"] = (
        "Validate demand and cancel the purchase requisition"
    )

    scheduled_future_pr = (
        is_pr
        & result["Release da"].notna()
        & result["Python Days Until Release"].gt(7)
        & result["Python Buyer Signal"].eq("Inventory OK")
    )
    result.loc[scheduled_future_pr, "Python Buyer Action"] = (
        "No action yet; SAP release date is "
        + result.loc[scheduled_future_pr, "Release da"].dt.strftime("%Y-%m-%d")
    )

    result.loc[
        is_shpgnt & result["Python Buyer Signal"].ne("Inventory OK"),
        "Python Buyer Action",
    ] = (
        result.loc[
            is_shpgnt & result["Python Buyer Signal"].ne("Inventory OK"),
            "Python Buyer Action",
        ]
        + ". Locate the PO item by material, delivery date and quantity"
    )

    result["Python Document Type"] = "Purchase Order"
    result.loc[is_pr, "Python Document Type"] = "Purchase Requisition"
    result.loc[is_shpgnt, "Python Document Type"] = "PO Receipt (ShpgNt)"

    execution_references: list[str] = []
    for _, row in result.iterrows():
        element = str(row.get("MRP Element") or "").strip()
        document = str(row.get("PR/PO") or "").strip()
        item = str(row.get("Item No") or "").strip()
        delivery = str(row.get("Delivery") or "").strip()

        if element == "ShpgNt":
            reference = f"PO {document}; item not supplied in EPP"
            if delivery:
                reference += f"; delivery reference {delivery}"
            reference += "; locate by material, date and quantity"
        elif element == "PurRqs":
            reference = f"PR {document}"
            if item:
                reference += f" / item {item}"
        else:
            reference = f"PO {document}"
            if item:
                reference += f" / item {item}"
        execution_references.append(reference)

    result["Python Execution Reference"] = execution_references
    result["Python Work Package ID"] = (
        result["Material-Supplier Key"].fillna("").astype(str).str.strip()
        + "|"
        + result["Python Buyer Signal"]
    )

    risk_display: list[str] = []
    quality_display: list[str] = []
    for _, row in result.iterrows():
        signal = str(row.get("Python Buyer Signal") or "")
        days_to_shortage = pd.to_numeric(
            pd.Series([row.get("Python Days to Shortage")]), errors="coerce"
        ).iloc[0]
        past_due_days = pd.to_numeric(
            pd.Series([row.get("Python Past Due Days")]), errors="coerce"
        ).iloc[0]
        create_due_days = pd.to_numeric(
            pd.Series([row.get("Python PO Creation Due Days")]),
            errors="coerce",
        ).iloc[0]
        days_until_release = pd.to_numeric(
            pd.Series([row.get("Python Days Until Release")]), errors="coerce"
        ).iloc[0]
        po_value = pd.to_numeric(
            pd.Series([row.get("PO Value")]), errors="coerce"
        ).iloc[0]
        delay_days = pd.to_numeric(
            pd.Series([row.get("Python Delay Days")]), errors="coerce"
        ).iloc[0]
        calculated_order_by = pd.to_datetime(
            row.get("Python PR Calculated Order By Date"),
            errors="coerce",
        )

        if signal == "Production Stop":
            risk = "Physical stock exhausted; SAP shortage active"
        elif signal == "Past Due PO" and pd.notna(past_due_days):
            risk = f"{int(round(past_due_days))} days past due"
        elif signal == "Create PO Overdue" and pd.notna(create_due_days):
            risk = f"PO creation overdue by {int(round(create_due_days))} days"
        elif signal == "Create PO Today":
            risk = "SAP release date is today"
        elif signal == "Critical Pull-In" and pd.notna(days_to_shortage):
            risk = f"Shortage in {int(round(days_to_shortage))} days"
        elif signal == "Upcoming PO" and pd.notna(days_until_release):
            risk = f"SAP release due in {int(round(days_until_release))} days"
        elif signal == "PR Timing Appears Late":
            risk = (
                "Stock protection may be needed by "
                f"{pd.Timestamp(calculated_order_by).date().isoformat()}"
                if pd.notna(calculated_order_by)
                else "SAP PR timing may be late"
            )
        elif signal == "Review PR Timing":
            if bool(
                row.get("Python Projection Confident", False)
            ) and str(
                row.get("Python Safety Stock Depletion Status") or ""
            ).strip() == "not_found_within_horizon":
                risk = (
                    "No safety-stock depletion or physical shortage was found "
                    "within the planning horizon"
                )
            else:
                risk = (
                    "Stock protection appears sufficient until "
                    f"{pd.Timestamp(calculated_order_by).date().isoformat()}"
                    if pd.notna(calculated_order_by)
                    else "SAP PR timing needs review"
                )
        elif signal == "Check PR Reality":
            risk = "SAP PR could not be checked safely"
        elif signal == "Safety-Stock Pull-In" and pd.notna(days_to_shortage):
            if days_to_shortage <= 0:
                risk = (
                    "Safety-stock threshold crossed "
                    f"{int(abs(round(days_to_shortage)))} days ago"
                )
            else:
                risk = f"Safety-stock threshold in {int(round(days_to_shortage))} days"
        elif signal in {"Cancel PO", "Cancel PR"} and pd.notna(po_value):
            risk = f"€{po_value:,.0f} cancel opportunity"
        elif signal in {"PushBack1", "PushBack2"}:
            value_text = f"€{po_value:,.0f}" if pd.notna(po_value) else "Value unavailable"
            delay_text = (
                f"{int(round(delay_days))} days"
                if pd.notna(delay_days)
                else "date gap unavailable"
            )
            risk = f"{value_text} / {delay_text} pushback"
        else:
            risk = ""
        risk_display.append(risk)

        extra_quality: list[str] = []
        if not str(row.get("Material") or "").strip():
            extra_quality.append("Missing material")
        if pd.isna(row.get("Quantity_Num")):
            extra_quality.append("Invalid quantity")
        if signal in {"Critical Pull-In", "Safety-Stock Pull-In"} and pd.isna(
            row.get("Reschedule")
        ):
            extra_quality.append("Missing reschedule date")
        quality_display.append(
            combine_quality_messages(
                row.get("Source Data Quality Flag", ""),
                "; ".join(extra_quality),
            )
        )

    result["Python Package Risk Display"] = risk_display
    result["Python Data Quality Flag"] = quality_display

    preferred_columns = [
        "Source Row", "Buyer Code", "Source Buyer Code", "Material",
        "Material Description", "Plant", "MRP Area", "MRP Element", "PR/PO",
        "Item No", "Delivery", "Supplier", "Quantity", "Quantity_Num",
        "Exception", "Exception Code", "Exception Message Description",
        "Reschedule", "Release da", "Date", "GR Date",
        "Coverage First Shortage On", "Coverage Time Till Shortage Days",
        "Coverage Shortage Quantity", "Coverage Days Supply Working",
        "Coverage Planned Delivery Time Days", "Safety Stock (ZMM_INC)",
        "Coverage No Shortage Within Horizon",
        "Coverage Horizon Sentinel Days",
        "Current Stock", "SS Coverage Days", "Lead Time", "Delay Days",
        "Python Delay Days", "Cost", "PO Value", "Python Decision Rules",
        "Python Buyer Signal", "Python Physical Stockout Confirmed",
        "Python Safety Stock Breach Active", "Python Production Stop Days",
        "Python Stop Start Date", "Python Safety Stock Remaining Days",
        "Python Past Due Days", "Python PO Creation Due Days",
        "Python Days Until Release", "Python Days to Shortage",
        "Python Planned Delivery Time Days", "Python Coverage Tie Rank",
        "Python Lead Time Tie Rank", "Python Signal Rank", "Python Buyer Action",
        "Python PldOrd Available Quantity",
        "Python PldOrd Duplicate Rows Removed",
        "Python Effective Current Stock",
        "Python Projection Daily Demand",
        "Python Projection Demand Basis",
        "Python Projection Supply Events JSON",
        "Python Projected Safety Stock Depletion Date",
        "Python Projected Actual Shortage Date",
        "Python Safety Stock Depletion Status",
        "Python Actual Shortage Status",
        "Python Projection Horizon End",
        "Python Safety Stock Protection Order By Date",
        "Python Hard Shortage Prevention Order By Date",
        "Python Projection Confident",
        "Python Projection Confidence",
        "Python Projection Horizon Limited",
        "Python PR Timing Result",
        "Python PR Timing Explanation",
        "Python PR Calculated Order By Date",
        "Python PR Timing Difference Days",
        "Python PR Timing Lateness Days",
        "Python PR Timing Prematurity Days",
        "Python PR Quantity Warning",
        "Python Projected Coverage After PR Days",
        "Python Supplier Status", "Python Document Type",
        "Python Execution Reference", "Python Package Risk Display",
        "Python Data Quality Flag", "Material-Supplier Key",
        "Python Work Package ID",
    ]
    output_columns = [
        column for column in preferred_columns if column in result.columns
    ]
    return result[output_columns].copy()


def coerce_date_series(series: pd.Series) -> pd.Series:
    """Parse either true datetime cells, Excel serials, or date text."""
    if pd.api.types.is_datetime64_any_dtype(series):
        return pd.to_datetime(series, errors="coerce")

    nonblank = series.dropna()

    if not nonblank.empty:
        sample = nonblank.iloc[0]

        if isinstance(sample, (pd.Timestamp, datetime, date)):
            return pd.to_datetime(series, errors="coerce")

    return parse_mixed_date_series(series)


def infer_benchmark_evaluation_date(
    benchmark_df: pd.DataFrame,
) -> date | None:
    """
    Infer the Excel calculation date from Past Due Date + Past Due Days.

    This avoids a one-day mismatch when the workbook was saved on a date
    different from the current day.
    """
    signal_col = find_column(benchmark_df, ["Buyer Signal"])
    date_col = find_column(benchmark_df, ["Date"])
    past_due_col = find_column(benchmark_df, ["Past Due Days"])

    if not signal_col or not date_col or not past_due_col:
        return None

    past_due_rows = benchmark_df[
        benchmark_df[signal_col]
        .fillna("")
        .astype(str)
        .str.strip()
        .eq("Past Due")
    ].copy()

    if past_due_rows.empty:
        return None

    dates = coerce_date_series(past_due_rows[date_col])
    days = pd.to_numeric(
        past_due_rows[past_due_col],
        errors="coerce",
    )

    inferred = (
        dates.dt.normalize()
        + pd.to_timedelta(days, unit="D")
    ).dropna()

    if inferred.empty:
        return None

    mode_values = inferred.dt.date.mode()

    if mode_values.empty:
        return inferred.iloc[0].date()

    return mode_values.iloc[0]


def comparison_base_key(dataframe: pd.DataFrame) -> pd.Series:
    """Create a stable row key shared by raw-source and benchmark data."""
    material_col = find_column(dataframe, ["Material"])
    po_col = find_column(dataframe, ["PR/PO", "PO"])
    item_col = find_column(dataframe, ["Item No", "Item"])
    supplier_col = find_column(dataframe, ["Supplier"])
    exception_col = find_column(
        dataframe,
        ["Exception Code", "Exception"],
    )
    date_col = find_column(dataframe, ["Date"])
    reschedule_col = find_column(dataframe, ["Reschedule"])

    index = dataframe.index

    def normalized_series(
        column: str | None,
        normalizer,
    ) -> pd.Series:
        if column is None:
            return pd.Series("", index=index, dtype=object)

        return dataframe[column].map(normalizer)

    material = normalized_series(
        material_col,
        normalize_material_identifier,
    )
    po = normalized_series(
        po_col,
        normalize_numeric_identifier,
    )
    item = normalized_series(
        item_col,
        normalize_numeric_identifier,
    )
    supplier = normalized_series(
        supplier_col,
        normalize_numeric_identifier,
    )
    exception = normalized_series(
        exception_col,
        identifier_text,
    )

    if date_col is None:
        date_text = pd.Series("", index=index, dtype=object)
    else:
        parsed_date = coerce_date_series(dataframe[date_col])
        date_text = parsed_date.dt.strftime("%Y-%m-%d").fillna("")

    if reschedule_col is None:
        reschedule_text = pd.Series("", index=index, dtype=object)
    else:
        parsed_reschedule = coerce_date_series(dataframe[reschedule_col])
        reschedule_text = (
            parsed_reschedule.dt.strftime("%Y-%m-%d").fillna("")
        )

    return (
        material
        + "|"
        + po
        + "|"
        + item
        + "|"
        + supplier
        + "|"
        + exception
        + "|"
        + date_text
        + "|"
        + reschedule_text
    )


def add_occurrence_match_key(dataframe: pd.DataFrame) -> pd.DataFrame:
    """
    Add a deterministic occurrence number when a base key repeats.
    """
    result = dataframe.copy()
    result["__comparison_base_key"] = comparison_base_key(result)

    sort_columns = [
        column
        for column in (
            find_column(result, ["Reschedule"]),
            find_column(result, ["Quantity_Num"]),
            find_column(result, ["Quantity"]),
        )
        if column is not None
    ]

    if sort_columns:
        result = result.sort_values(
            ["__comparison_base_key", *sort_columns],
            na_position="last",
        )

    result["__comparison_occurrence"] = (
        result.groupby(
            "__comparison_base_key",
            dropna=False,
        ).cumcount()
    )

    result["__comparison_key"] = (
        result["__comparison_base_key"]
        + "|"
        + result["__comparison_occurrence"].astype(str)
    )

    return result


def compare_block_3_replay_to_benchmark(
    benchmark_df: pd.DataFrame,
    evaluation_date: date,
) -> tuple[dict[str, float | int], pd.DataFrame, pd.DataFrame]:
    """
    Replay Python rules on the exact Excel benchmark inputs.

    This separates rule correctness from differences between the current raw
    source refresh and the older Excel snapshot.
    """
    benchmark = benchmark_df.reset_index(drop=True).copy()
    replay = build_line_decision_rules(
        enriched=benchmark.copy(),
        evaluation_date=evaluation_date,
    ).reset_index(drop=True)

    comparison = pd.DataFrame(index=benchmark.index)

    reference_columns = [
        "Material",
        "PR/PO",
        "Item No",
        "Supplier",
        "Exception",
        "Date",
        "Reschedule",
        "Delay Days",
        "Decision Rules",
        "Buyer Signal",
        "Production Stop Days",
        "Safety Stock Remaining Days",
        "Past Due Days",
        "Signal Rank",
    ]

    for column in reference_columns:
        if column in benchmark.columns:
            comparison[f"Excel {column}"] = benchmark[column]

    python_columns = [
        "Python Delay Days",
        "Python Decision Rules",
        "Python Buyer Signal",
        "Python Production Stop Days",
        "Python Safety Stock Remaining Days",
        "Python Past Due Days",
        "Python Signal Rank",
    ]

    for column in python_columns:
        if column in replay.columns:
            comparison[column] = replay[column]

    excel_signal = (
        benchmark.get(
            "Buyer Signal",
            pd.Series("", index=benchmark.index),
        )
        .fillna("")
        .astype(str)
        .str.strip()
    )
    python_signal = (
        replay.get(
            "Python Buyer Signal",
            pd.Series("", index=replay.index),
        )
        .fillna("")
        .astype(str)
        .str.strip()
    )

    comparison["Buyer Signal Match"] = python_signal.eq(excel_signal)

    exception_code = benchmark.get(
        "Exception",
        pd.Series("", index=benchmark.index),
    ).map(identifier_text)

    reschedule = coerce_date_series(
        benchmark.get(
            "Reschedule",
            pd.Series(pd.NaT, index=benchmark.index),
        )
    )
    po_date = coerce_date_series(
        benchmark.get(
            "Date",
            pd.Series(pd.NaT, index=benchmark.index),
        )
    )

    def numeric_check(
        python_column: str,
        excel_column: str,
        applicable: pd.Series,
        tolerance: float = 0.01,
    ) -> tuple[pd.Series, pd.Series]:
        python_values = pd.to_numeric(
            replay.get(
                python_column,
                pd.Series(float("nan"), index=replay.index),
            ),
            errors="coerce",
        )
        excel_values = pd.to_numeric(
            benchmark.get(
                excel_column,
                pd.Series(float("nan"), index=benchmark.index),
            ),
            errors="coerce",
        )

        comparable = (
            applicable.fillna(False)
            & python_values.notna()
            & excel_values.notna()
        )
        matches = comparable & (
            python_values.sub(excel_values).abs().le(tolerance)
        )
        return comparable, matches

    all_rows = pd.Series(True, index=benchmark.index)

    # The Excel "Delay Days" helper is zero on the reschedule-out rows even
    # though Excel's Decision Rules column correctly stores the actual date
    # gap. Validate the exception-15 reschedule gap against Decision Rules.
    # Exception-10 timing is validated through Decision Rules and the derived
    # Production Stop / Safety Stock Remaining outputs.
    delay_applicable = (
        reschedule.notna()
        & po_date.notna()
        & exception_code.eq("15")
    )
    decision_applicable = (
        (
            exception_code.eq("15")
            & reschedule.notna()
            & po_date.notna()
        )
        | (
            exception_code.eq("10")
            & reschedule.notna()
            & po_date.notna()
            & excel_signal.ne("Past Due")
        )
    )
    stop_applicable = excel_signal.eq("Production Stop")
    remaining_applicable = excel_signal.eq(
        "Depletion of Safety Stock"
    )
    past_due_applicable = excel_signal.eq("Past Due")
    rank_applicable = all_rows

    delay_compared, delay_matches = numeric_check(
        "Python Delay Days",
        "Decision Rules",
        delay_applicable,
    )
    decision_compared, decision_matches = numeric_check(
        "Python Decision Rules",
        "Decision Rules",
        decision_applicable,
    )
    stop_compared, stop_matches = numeric_check(
        "Python Production Stop Days",
        "Production Stop Days",
        stop_applicable,
    )
    remaining_compared, remaining_matches = numeric_check(
        "Python Safety Stock Remaining Days",
        "Safety Stock Remaining Days",
        remaining_applicable,
    )
    past_due_compared, past_due_matches = numeric_check(
        "Python Past Due Days",
        "Past Due Days",
        past_due_applicable,
    )
    rank_compared, rank_matches = numeric_check(
        "Python Signal Rank",
        "Signal Rank",
        rank_applicable,
    )

    comparison["Reschedule Gap Match"] = delay_matches
    comparison["Decision Rules Match"] = decision_matches
    comparison["Production Stop Days Match"] = stop_matches
    comparison["Safety Stock Remaining Match"] = remaining_matches
    comparison["Past Due Days Match"] = past_due_matches
    comparison["Signal Rank Match"] = rank_matches

    applicable_checks = pd.DataFrame(
        {
            "Signal": all_rows,
            "Delay": delay_compared,
            "Decision": decision_compared,
            "Stop": stop_compared,
            "Remaining": remaining_compared,
            "Past Due": past_due_compared,
            "Rank": rank_compared,
        }
    )

    match_checks = pd.DataFrame(
        {
            "Signal": comparison["Buyer Signal Match"],
            "Delay": comparison["Reschedule Gap Match"],
            "Decision": comparison["Decision Rules Match"],
            "Stop": comparison["Production Stop Days Match"],
            "Remaining": comparison["Safety Stock Remaining Match"],
            "Past Due": comparison["Past Due Days Match"],
            "Rank": comparison["Signal Rank Match"],
        }
    )

    mismatch_mask = (
        applicable_checks
        & ~match_checks
    ).any(axis=1)

    metrics: dict[str, float | int] = {
        "rows": int(len(benchmark)),
        "signal_matches": int(
            comparison["Buyer Signal Match"].sum()
        ),
        "delay_compared": int(delay_compared.sum()),
        "delay_matches": int(delay_matches.sum()),
        "decision_compared": int(decision_compared.sum()),
        "decision_matches": int(decision_matches.sum()),
        "stop_compared": int(stop_compared.sum()),
        "stop_matches": int(stop_matches.sum()),
        "remaining_compared": int(remaining_compared.sum()),
        "remaining_matches": int(remaining_matches.sum()),
        "past_due_compared": int(past_due_compared.sum()),
        "past_due_matches": int(past_due_matches.sum()),
        "rank_compared": int(rank_compared.sum()),
        "rank_matches": int(rank_matches.sum()),
        "mismatch_rows": int(mismatch_mask.sum()),
    }

    mismatches = comparison.loc[mismatch_mask].copy()
    return metrics, mismatches, comparison


def compare_block_3_to_benchmark(
    engine_df: pd.DataFrame,
    benchmark_df: pd.DataFrame,
) -> tuple[dict[str, float | int], pd.DataFrame, pd.DataFrame]:
    """Compare Python line decisions against the frozen Excel Signal1 values."""
    engine = add_occurrence_match_key(engine_df)
    benchmark = add_occurrence_match_key(benchmark_df)

    benchmark_signal_col = find_column(
        benchmark,
        ["Buyer Signal"],
    )
    benchmark_decision_col = find_column(
        benchmark,
        ["Decision Rules"],
    )
    benchmark_stop_col = find_column(
        benchmark,
        ["Production Stop Days"],
    )
    benchmark_remaining_col = find_column(
        benchmark,
        ["Safety Stock Remaining Days"],
    )
    benchmark_past_due_col = find_column(
        benchmark,
        ["Past Due Days"],
    )
    benchmark_rank_col = find_column(
        benchmark,
        ["Signal Rank"],
    )

    benchmark_columns = [
        "__comparison_key",
        "__comparison_base_key",
        "__comparison_occurrence",
    ]

    rename_map: dict[str, str] = {}

    for column, output_name in (
        (benchmark_signal_col, "Excel Buyer Signal"),
        (benchmark_decision_col, "Excel Decision Rules"),
        (benchmark_stop_col, "Excel Production Stop Days"),
        (
            benchmark_remaining_col,
            "Excel Safety Stock Remaining Days",
        ),
        (benchmark_past_due_col, "Excel Past Due Days"),
        (benchmark_rank_col, "Excel Signal Rank"),
    ):
        if column is not None:
            benchmark_columns.append(column)
            rename_map[column] = output_name

    benchmark_compare = benchmark[
        benchmark_columns
    ].rename(columns=rename_map)

    engine_columns = [
        "__comparison_key",
        "Source Row",
        "Material",
        "PR/PO",
        "Item No",
        "Supplier",
        "Exception Code",
        "Date",
        "Reschedule",
        "Python Buyer Signal",
        "Python Decision Rules",
        "Python Production Stop Days",
        "Python Safety Stock Remaining Days",
        "Python Past Due Days",
        "Python Signal Rank",
    ]

    engine_columns = [
        column
        for column in engine_columns
        if column in engine.columns
    ]

    comparison = engine[engine_columns].merge(
        benchmark_compare,
        how="inner",
        on="__comparison_key",
        validate="1:1",
    )

    comparison["Signal Match"] = (
        comparison.get(
            "Python Buyer Signal",
            pd.Series("", index=comparison.index),
        )
        .fillna("")
        .astype(str)
        .str.strip()
        .eq(
            comparison.get(
                "Excel Buyer Signal",
                pd.Series("", index=comparison.index),
            )
            .fillna("")
            .astype(str)
            .str.strip()
        )
    )

    def numeric_match(
        python_column: str,
        excel_column: str,
        tolerance: float,
    ) -> tuple[pd.Series, pd.Series]:
        if (
            python_column not in comparison.columns
            or excel_column not in comparison.columns
        ):
            comparable = pd.Series(
                False,
                index=comparison.index,
            )
            matches = pd.Series(
                False,
                index=comparison.index,
            )
            return comparable, matches

        python_values = pd.to_numeric(
            comparison[python_column],
            errors="coerce",
        )
        excel_values = pd.to_numeric(
            comparison[excel_column],
            errors="coerce",
        )
        comparable = python_values.notna() & excel_values.notna()
        matches = comparable & (
            python_values.sub(excel_values).abs().le(tolerance)
        )
        return comparable, matches

    decision_comparable, decision_matches = numeric_match(
        "Python Decision Rules",
        "Excel Decision Rules",
        0.01,
    )
    stop_comparable, stop_matches = numeric_match(
        "Python Production Stop Days",
        "Excel Production Stop Days",
        0.01,
    )
    remaining_comparable, remaining_matches = numeric_match(
        "Python Safety Stock Remaining Days",
        "Excel Safety Stock Remaining Days",
        0.01,
    )
    past_due_comparable, past_due_matches = numeric_match(
        "Python Past Due Days",
        "Excel Past Due Days",
        0.01,
    )
    rank_comparable, rank_matches = numeric_match(
        "Python Signal Rank",
        "Excel Signal Rank",
        0.01,
    )

    comparison["Decision Rules Match"] = decision_matches
    comparison["Production Stop Days Match"] = stop_matches
    comparison["Safety Stock Remaining Match"] = remaining_matches
    comparison["Past Due Days Match"] = past_due_matches
    comparison["Signal Rank Match"] = rank_matches

    comparable_checks = pd.DataFrame(
        {
            "Signal": pd.Series(True, index=comparison.index),
            "Decision": decision_comparable,
            "Stop": stop_comparable,
            "Remaining": remaining_comparable,
            "Past Due": past_due_comparable,
            "Rank": rank_comparable,
        }
    )

    matching_checks = pd.DataFrame(
        {
            "Signal": comparison["Signal Match"],
            "Decision": comparison["Decision Rules Match"],
            "Stop": comparison["Production Stop Days Match"],
            "Remaining": comparison["Safety Stock Remaining Match"],
            "Past Due": comparison["Past Due Days Match"],
            "Rank": comparison["Signal Rank Match"],
        }
    )

    row_mismatch = (
        comparable_checks
        & ~matching_checks
    ).any(axis=1)

    mismatches = comparison.loc[row_mismatch].copy()

    matched_rows = len(comparison)
    signal_matches_count = int(comparison["Signal Match"].sum())

    metrics: dict[str, float | int] = {
        "engine_rows": int(len(engine)),
        "benchmark_rows": int(len(benchmark)),
        "matched_rows": int(matched_rows),
        "signal_matches": signal_matches_count,
        "signal_rate": (
            signal_matches_count / matched_rows * 100
            if matched_rows
            else 0.0
        ),
        "decision_compared": int(decision_comparable.sum()),
        "decision_matches": int(decision_matches.sum()),
        "stop_compared": int(stop_comparable.sum()),
        "stop_matches": int(stop_matches.sum()),
        "remaining_compared": int(remaining_comparable.sum()),
        "remaining_matches": int(remaining_matches.sum()),
        "past_due_compared": int(past_due_comparable.sum()),
        "past_due_matches": int(past_due_matches.sum()),
        "rank_compared": int(rank_comparable.sum()),
        "rank_matches": int(rank_matches.sum()),
        "mismatch_rows": int(row_mismatch.sum()),
    }

    return metrics, mismatches, comparison



SHORTAGE_SIGNALS = {
    "Production Stop",
    "Past Due",
    "Past Due PO",
    "Create PO",
    "Create PO Overdue",
    "Create PO Today",
    "PR Timing Appears Late",
    "Critical Pull-In",
    "Upcoming PO",
    "Depletion of Safety Stock",
    "Safety-Stock Pull-In",
}

INVENTORY_REDUCTION_SIGNALS = {
    "Cancel PO",
    "Cancel PR",
    "PushBack1",
    "PushBack2",
}


def nonblank_text(value: object) -> str:
    if pd.isna(value):
        return ""
    return str(value).strip()


def normalized_flag_text(value: object) -> str:
    text = nonblank_text(value)
    return text if text else ""


def package_risk_text(row: pd.Series) -> str:
    signal = nonblank_text(row.get("Signal"))
    po_value = pd.to_numeric(
        pd.Series([row.get("PO Value")]),
        errors="coerce",
    ).iloc[0]
    severity = pd.to_numeric(
        pd.Series(
            [
                row.get(
                    "Python Package Severity",
                    row.get("Package Severity"),
                )
            ]
        ),
        errors="coerce",
    ).iloc[0]
    delay_days = pd.to_numeric(
        pd.Series([row.get("Python Delay Days")]),
        errors="coerce",
    ).iloc[0]
    remaining_days = pd.to_numeric(
        pd.Series(
            [row.get("Python Safety Stock Remaining Days")]
        ),
        errors="coerce",
    ).iloc[0]
    past_due_days = pd.to_numeric(
        pd.Series([row.get("Python Past Due Days")]),
        errors="coerce",
    ).iloc[0]
    stop_days = pd.to_numeric(
        pd.Series([row.get("Python Production Stop Days")]),
        errors="coerce",
    ).iloc[0]

    if signal == "Production Stop":
        return "Physical stock exhausted; SAP shortage active"

    if signal in {"Past Due", "Past Due PO"} and pd.notna(past_due_days):
        return f"{int(round(past_due_days))} days past due"

    if (
        signal == "Depletion of Safety Stock"
        and pd.notna(remaining_days)
    ):
        return f"{remaining_days:.1f} safety-stock days remaining"

    if signal in {"Cancel PO", "Cancel PR"} and pd.notna(po_value):
        return f"€{po_value:.0f} cancel opportunity"

    if signal in {"Create PO", "Create PO Today"}:
        return "PO creation due now"

    if signal == "Create PO Overdue":
        due_days = pd.to_numeric(
            pd.Series([row.get("Python PO Creation Due Days")]),
            errors="coerce",
        ).iloc[0]
        if pd.notna(due_days):
            return f"PO creation overdue by {int(round(due_days))} days"

    if signal in {"Critical Pull-In", "Safety-Stock Pull-In"}:
        shortage_days = pd.to_numeric(
            pd.Series([row.get("Python Days to Shortage")]),
            errors="coerce",
        ).iloc[0]
        if pd.notna(shortage_days):
            if signal == "Safety-Stock Pull-In" and shortage_days <= 0:
                return (
                    "Safety-stock threshold crossed "
                    f"{int(abs(round(shortage_days)))} days ago"
                )
            return (
                "Safety-stock threshold in "
                f"{int(round(shortage_days))} days"
            )

    if signal == "Upcoming PO":
        release_days = pd.to_numeric(
            pd.Series([row.get("Python Days Until Release")]),
            errors="coerce",
        ).iloc[0]
        if pd.notna(release_days):
            return f"SAP release due in {int(round(release_days))} days"

    if signal in {
        "PR Timing Appears Late",
        "Review PR Timing",
        "Check PR Reality",
    }:
        no_depletion_within_horizon = (
            str(
                row.get("Python Safety Stock Depletion Status") or ""
            ).strip() == "not_found_within_horizon"
            and str(
                row.get("Python Actual Shortage Status") or ""
            ).strip() == "not_found_within_horizon"
        )
        if signal == "Review PR Timing" and no_depletion_within_horizon:
            return (
                "No safety-stock depletion or physical shortage found within "
                "the planning horizon"
            )
        order_by = pd.to_datetime(
            row.get("Python PR Calculated Order By Date"),
            errors="coerce",
        )
        if signal == "PR Timing Appears Late" and pd.notna(order_by):
            return (
                "Stock protection may be needed by "
                f"{pd.Timestamp(order_by).date().isoformat()}"
            )
        if signal == "Review PR Timing" and pd.notna(order_by):
            return (
                "Stock protection appears sufficient until "
                f"{pd.Timestamp(order_by).date().isoformat()}"
            )
        return "SAP PR needs a buyer check"

    if signal in {"PushBack1", "PushBack2"}:
        value_text = (
            f"€{po_value:.0f}"
            if pd.notna(po_value)
            else "Value unavailable"
        )
        delay_text = (
            f"{int(round(delay_days))} days"
            if pd.notna(delay_days)
            else "delay unavailable"
        )
        return f"{value_text} / {delay_text} pushback"

    if pd.notna(severity):
        return f"Severity {severity:.2f}"

    return ""


PACKAGE_FINGERPRINT_COLUMNS = (
    "Material",
    "Supplier",
    "MRP Element",
    "PR/PO",
    "Item No",
    "Delivery",
    "Quantity_Num",
    "Exception",
    "Exception Message Description",
    "Reschedule",
    "Release da",
    "Date",
    "GR Date",
    "Coverage First Shortage On",
    "Coverage Shortage Quantity",
    "Coverage Days Supply Working",
    "Safety Stock (ZMM_INC)",
    "Current Stock",
    "Lead Time",
    "PO Value",
    "Python PldOrd Available Quantity",
    "Python Effective Current Stock",
    "Python Projected Safety Stock Depletion Date",
    "Python Projected Actual Shortage Date",
    "Python PR Calculated Order By Date",
    "Python PR Quantity Warning",
    "Python Buyer Signal",
    "Python Supplier Status",
)

PACKAGE_STATE_FIELDS = (
    (
        "signal",
        "Recommendation",
        "decision",
        "text",
        ("Signal", "Python Buyer Signal"),
    ),
    (
        "action",
        "Required action",
        "decision",
        "text",
        ("Buyer Action", "Python Buyer Action"),
    ),
    (
        "physical_shortage",
        "Physical shortage",
        "decision",
        "boolean",
        ("Python Physical Stockout Confirmed",),
    ),
    (
        "safety_status",
        "Safety-stock condition",
        "decision",
        "status",
        ("Python Safety Stock Depletion Status",),
    ),
    (
        "shortage_status",
        "Actual-shortage condition",
        "decision",
        "status",
        ("Python Actual Shortage Status",),
    ),
    (
        "delivery_date",
        "Delivery date",
        "business",
        "date",
        ("Date",),
    ),
    (
        "release_date",
        "SAP create date",
        "business",
        "date",
        ("Release da",),
    ),
    (
        "reschedule_date",
        "Reschedule date",
        "business",
        "date",
        ("Reschedule",),
    ),
    (
        "quantity",
        "Quantity",
        "business",
        "number",
        ("Quantity_Num",),
    ),
    (
        "stock",
        "Stock",
        "business",
        "number",
        ("Current Stock", "Python Effective Current Stock"),
    ),
    (
        "pldord_available",
        "PldOrd available supply",
        "business",
        "number",
        ("Python PldOrd Available Quantity",),
    ),
    (
        "safety_stock",
        "Safety stock",
        "business",
        "number",
        ("Safety Stock (ZMM_INC)",),
    ),
    (
        "sap_shortage_date",
        "SAP shortage date",
        "business",
        "date",
        ("Coverage First Shortage On",),
    ),
    (
        "sap_coverage_days",
        "SAP coverage",
        "business",
        "days",
        ("Coverage Time Till Shortage Days",),
    ),
    (
        "no_shortage_in_horizon",
        "No shortage within horizon",
        "business",
        "boolean",
        ("Coverage No Shortage Within Horizon",),
    ),
    (
        "projected_safety_date",
        "Projected safety-stock depletion",
        "decision",
        "date",
        ("Python Projected Safety Stock Depletion Date",),
    ),
    (
        "projected_shortage_date",
        "Projected actual shortage",
        "decision",
        "date",
        ("Python Projected Actual Shortage Date",),
    ),
    (
        "order_by_date",
        "Calculated order-by date",
        "decision",
        "date",
        (
            "Python PR Calculated Order By Date",
            "Python Safety Stock Protection Order By Date",
        ),
    ),
    (
        "quantity_warning",
        "Quantity warning",
        "decision",
        "text",
        ("Python PR Quantity Warning",),
    ),
    (
        "supplier",
        "Supplier",
        "business",
        "text",
        ("Supplier",),
    ),
    (
        "document",
        "PO / request",
        "business",
        "text",
        ("Document", "PR/PO", "PO"),
    ),
    (
        "mrp_element",
        "MRP element",
        "business",
        "text",
        ("MRP Element",),
    ),
    (
        "value",
        "Value",
        "business",
        "currency",
        ("PO Value",),
    ),
)


def first_nonblank_row_value(
    row: pd.Series,
    columns: tuple[str, ...],
) -> object:
    """Return the first present field value without treating numeric zero as blank."""
    for column in columns:
        if column not in row.index:
            continue
        value = row.get(column)
        try:
            if bool(pd.isna(value)):
                continue
        except (TypeError, ValueError):
            pass
        if isinstance(value, str) and not value.strip():
            continue
        return value
    return None


def normalize_package_state_value(value: object, value_type: str) -> object:
    """Normalize one meaningful fact so formatting-only changes disappear."""
    if value is None:
        return None
    try:
        if bool(pd.isna(value)):
            return None
    except (TypeError, ValueError):
        pass

    if value_type == "date":
        parsed = pd.to_datetime(value, errors="coerce")
        if pd.isna(parsed):
            return None
        return pd.Timestamp(parsed).normalize().date().isoformat()

    if value_type in {"number", "days", "currency"}:
        numeric_value = value
        if isinstance(value, str):
            numeric_value = (
                value.strip()
                .replace(",", "")
                .replace("€", "")
                .replace("days", "")
                .strip()
            )
        parsed = pd.to_numeric(
            pd.Series([numeric_value]),
            errors="coerce",
        ).iloc[0]
        if pd.isna(parsed):
            return None
        return float(format(float(parsed), ".12g"))

    if value_type == "boolean":
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"true", "yes", "1"}:
                return True
            if normalized in {"false", "no", "0", ""}:
                return False
        return bool(value)

    return " ".join(str(value).strip().split())


def build_package_state_snapshot(row: pd.Series) -> dict[str, object]:
    """Capture the decision-driving business state shown when work is saved."""
    facts: dict[str, object] = {}
    for key, label, category, value_type, columns in PACKAGE_STATE_FIELDS:
        value = first_nonblank_row_value(row, columns)
        facts[key] = {
            "label": label,
            "category": category,
            "type": value_type,
            "value": normalize_package_state_value(value, value_type),
        }
    return {
        "schema_version": 1,
        "engine_version": APP_VERSION,
        "projection_config": PROJECTION_CONFIG_VERSION,
        "facts": facts,
    }


def package_state_json(row: pd.Series) -> str:
    """Serialize one normalized completion snapshot for database storage."""
    return json.dumps(
        build_package_state_snapshot(row),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def parse_package_state_json(value: object) -> dict[str, object] | None:
    if isinstance(value, dict):
        parsed = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
    if not isinstance(parsed, dict) or not isinstance(
        parsed.get("facts"), dict
    ):
        return None
    return parsed


def format_package_state_value(
    key: str,
    value: object,
    value_type: str,
) -> str:
    if value is None or value == "":
        return ""
    if value_type == "boolean":
        return "Yes" if bool(value) else "No"
    if value_type == "status":
        return {
            "calculated": "Calculated",
            "not_found_within_horizon": "Not found within horizon",
            "unavailable": "Unavailable",
        }.get(str(value), str(value))
    if value_type in {"number", "days", "currency"}:
        number = float(value)
        if value_type == "currency":
            return f"€{number:,.0f}"
        number_text = (
            f"{number:,.0f}"
            if float(number).is_integer()
            else f"{number:,.2f}".rstrip("0").rstrip(".")
        )
        return f"{number_text} days" if value_type == "days" else number_text
    return str(value)


def compare_package_state_snapshots(
    saved_value: object,
    current_value: object,
) -> dict[str, object]:
    """
    Compare normalized business facts and VantUP decisions separately.

    This distinction prevents a software-only recommendation change from being
    described as an SAP change.
    """
    saved = parse_package_state_json(saved_value)
    current = parse_package_state_json(current_value)
    if saved is None or current is None:
        return {
            "available": False,
            "changed": False,
            "source": "legacy",
            "summary": "",
            "details": [],
        }

    saved_facts = saved["facts"]
    current_facts = current["facts"]
    changes: list[dict[str, str]] = []
    for key, default_label, default_category, default_type, _ in (
        PACKAGE_STATE_FIELDS
    ):
        old_fact = saved_facts.get(key, {})
        new_fact = current_facts.get(key, {})
        if not isinstance(old_fact, dict):
            old_fact = {}
        if not isinstance(new_fact, dict):
            new_fact = {}
        old_value = old_fact.get("value")
        new_value = new_fact.get("value")
        if old_value == new_value:
            continue

        label = str(
            new_fact.get("label")
            or old_fact.get("label")
            or default_label
        )
        category = str(
            new_fact.get("category")
            or old_fact.get("category")
            or default_category
        )
        value_type = str(
            new_fact.get("type")
            or old_fact.get("type")
            or default_type
        )
        old_text = format_package_state_value(
            key, old_value, value_type
        )
        new_text = format_package_state_value(
            key, new_value, value_type
        )
        if old_text and not new_text:
            text = f"{label} was removed"
        elif new_text and not old_text:
            text = f"{label} added: {new_text}"
        else:
            text = f"{label} {old_text} → {new_text}"
        changes.append(
            {
                "key": key,
                "category": category,
                "text": text,
            }
        )

    business_changes = [
        change for change in changes if change["category"] == "business"
    ]
    decision_changes = [
        change for change in changes if change["category"] != "business"
    ]
    if not changes:
        return {
            "available": True,
            "changed": False,
            "source": "none",
            "summary": "",
            "details": [],
        }

    change_source = "SAP" if business_changes else "VantUP"
    prefix = (
        "Changed since Done: "
        if change_source == "SAP"
        else "VantUP changed since Done: "
    )
    visible = changes[:3]
    summary = prefix + "; ".join(change["text"] for change in visible)
    if len(changes) > len(visible):
        summary += f"; +{len(changes) - len(visible)} more"
    return {
        "available": True,
        "changed": True,
        "source": change_source,
        "summary": summary,
        "details": [change["text"] for change in changes],
        "business_changes": business_changes,
        "decision_changes": decision_changes,
    }


def normalized_fingerprint_value(value: object) -> str:
    """Return one deterministic representation for an SAP package fact."""
    if value is None:
        return ""

    try:
        if bool(pd.isna(value)):
            return ""
    except (TypeError, ValueError):
        pass

    if isinstance(value, (pd.Timestamp, datetime, date)):
        return pd.Timestamp(value).isoformat()

    if isinstance(value, float):
        return format(value, ".12g")

    return " ".join(str(value).strip().split())


def build_package_fingerprints(detail: pd.DataFrame) -> dict[str, str]:
    """Fingerprint the material SAP facts behind every work package."""
    if detail.empty or "Python Package Key" not in detail.columns:
        return {}

    fact_columns = [
        column
        for column in PACKAGE_FINGERPRINT_COLUMNS
        if column in detail.columns
    ]
    fingerprints: dict[str, str] = {}

    for package_key, package_rows in detail.groupby(
        "Python Package Key",
        dropna=False,
    ):
        line_facts: list[list[str]] = []
        for _, row in package_rows.iterrows():
            mrp_element = normalized_fingerprint_value(
                row.get("MRP Element")
            )
            normalized_line: list[str] = []
            for column in fact_columns:
                value = row.get(column)
                if (
                    mrp_element in {"POitem", "ShpgNt"}
                    and column == "MRP Element"
                ):
                    value = "PO_RECEIPT"
                elif (
                    mrp_element in {"POitem", "ShpgNt"}
                    and column == "Item No"
                ):
                    # SAP routinely converts the next POitem into ShpgNt
                    # about 21 days before delivery and drops the item number.
                    # That representation change is not a new buyer problem.
                    value = ""
                normalized_line.append(
                    normalized_fingerprint_value(value)
                )
            line_facts.append(normalized_line)
        line_facts.sort()
        payload = {
            "columns": fact_columns,
            "lines": line_facts,
        }
        serialized = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        fingerprints[str(package_key)] = hashlib.sha256(
            serialized.encode("utf-8")
        ).hexdigest()

    return fingerprints


@st.cache_data(show_spinner=False, max_entries=8)
def build_python_work_packages(
    line_decisions: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Convert line-level decisions into one prioritized buyer work package.

    The package key is Buyer Code + Material-Supplier Key. Inventory OK rows
    remain available in package detail but never become Main Queue tasks.
    """
    detail = line_decisions.copy().reset_index(drop=True)

    if "Buyer Code" not in detail.columns:
        detail["Buyer Code"] = "B1"

    if "Source Row" not in detail.columns:
        detail["Source Row"] = detail.index + 1

    required_columns = {
        "Material-Supplier Key",
        "Python Buyer Signal",
        "Python Signal Rank",
        "PO Value",
    }
    missing = sorted(required_columns.difference(detail.columns))

    if missing:
        raise ValueError(
            "Block 4 cannot build packages because these columns are missing: "
            + ", ".join(missing)
        )

    detail["Buyer Code"] = (
        detail["Buyer Code"]
        .fillna("B1")
        .astype(str)
        .str.strip()
        .replace("", "B1")
    )
    detail["Material-Supplier Key"] = (
        detail["Material-Supplier Key"]
        .fillna("")
        .astype(str)
        .str.strip()
    )
    detail["Python Buyer Signal"] = (
        detail["Python Buyer Signal"]
        .fillna("Inventory OK")
        .astype(str)
        .str.strip()
    )
    detail["Python Signal Rank"] = pd.to_numeric(
        detail["Python Signal Rank"],
        errors="coerce",
    ).fillna(0).astype(int)
    detail["PO Value"] = pd.to_numeric(
        detail["PO Value"],
        errors="coerce",
    )

    for column in (
        "Python Production Stop Days",
        "Python Safety Stock Remaining Days",
        "Python Past Due Days",
        "Python Delay Days",
        "Python PO Creation Due Days",
        "Python Days Until Release",
        "Python Days to Shortage",
        "Python Planned Delivery Time Days",
        "Python Coverage Tie Rank",
        "Python Lead Time Tie Rank",
        "Python PR Timing Lateness Days",
        "Python PR Timing Prematurity Days",
    ):
        if column not in detail.columns:
            detail[column] = float("nan")
        else:
            detail[column] = pd.to_numeric(
                detail[column],
                errors="coerce",
            )

    detail["Python Package Key"] = (
        detail["Buyer Code"]
        + "|"
        + detail["Material-Supplier Key"]
    )
    package_fingerprints = build_package_fingerprints(detail)
    detail["Python Package Fingerprint"] = detail[
        "Python Package Key"
    ].map(package_fingerprints).fillna("")

    detail["Package Severity"] = -1.0

    production_stop = detail["Python Buyer Signal"].eq("Production Stop")
    past_due = detail["Python Buyer Signal"].isin({"Past Due", "Past Due PO"})
    safety_stock = detail["Python Buyer Signal"].isin(
        {"Depletion of Safety Stock", "Safety-Stock Pull-In"}
    )
    critical_pull_in = detail["Python Buyer Signal"].eq("Critical Pull-In")
    upcoming_po = detail["Python Buyer Signal"].eq("Upcoming PO")
    pr_timing_late = detail["Python Buyer Signal"].eq(
        "PR Timing Appears Late"
    )
    pr_timing_review = detail["Python Buyer Signal"].eq(
        "Review PR Timing"
    )
    pr_reality_check = detail["Python Buyer Signal"].eq(
        "Check PR Reality"
    )
    cancel = detail["Python Buyer Signal"].isin({"Cancel PO", "Cancel PR"})
    create_po = detail["Python Buyer Signal"].isin(
        {"Create PO", "Create PO Today", "Create PO Overdue"}
    )
    pushback = detail["Python Buyer Signal"].isin(
        {"PushBack1", "PushBack2"}
    )

    detail.loc[
        production_stop,
        "Package Severity",
    ] = detail.loc[
        production_stop,
        "Python Production Stop Days",
    ]

    detail.loc[
        past_due,
        "Package Severity",
    ] = detail.loc[
        past_due,
        "Python Past Due Days",
    ]

    detail.loc[
        safety_stock,
        "Package Severity",
    ] = (
        1000.0
        - detail.loc[
            safety_stock,
            "Python Safety Stock Remaining Days",
        ]
    )

    detail.loc[critical_pull_in, "Package Severity"] = (
        7.0 - detail.loc[critical_pull_in, "Python Days to Shortage"]
    )

    detail.loc[upcoming_po, "Package Severity"] = (
        7.0 - detail.loc[upcoming_po, "Python Days Until Release"]
    )

    detail.loc[pr_timing_late, "Package Severity"] = detail.loc[
        pr_timing_late,
        "Python PR Timing Lateness Days",
    ].fillna(0)

    detail.loc[pr_timing_review, "Package Severity"] = detail.loc[
        pr_timing_review,
        "Python PR Timing Prematurity Days",
    ].fillna(0)

    detail.loc[pr_reality_check, "Package Severity"] = 0.0

    detail.loc[
        cancel,
        "Package Severity",
    ] = detail.loc[cancel, "PO Value"]

    detail.loc[
        create_po,
        "Package Severity",
    ] = detail.loc[
        create_po,
        "Python PO Creation Due Days",
    ].fillna(0)

    detail.loc[
        pushback,
        "Package Severity",
    ] = (
        detail.loc[pushback, "PO Value"]
        * detail.loc[pushback, "Python Delay Days"]
    )

    group = detail.groupby(
        "Python Package Key",
        dropna=False,
    )

    detail["Python Dominant Signal Rank"] = group[
        "Python Signal Rank"
    ].transform("max")

    detail["Python Package Action Count"] = (
        detail["Python Buyer Signal"]
        .ne("Inventory OK")
        .groupby(detail["Python Package Key"])
        .transform("sum")
        .astype(int)
    )

    # Queue ranking uses the strongest severity anywhere in the dominant
    # signal package, while the selected lead line may be a different row.
    # This mirrors Excel's Production Stop Package Days / severity behavior.
    detail["Python Package Severity"] = -1.0

    for _, package_rows in group:
        dominant_rank = int(
            package_rows["Python Dominant Signal Rank"].max()
        )

        dominant_rows = package_rows[
            package_rows["Python Signal Rank"].eq(dominant_rank)
        ]

        package_severity = pd.to_numeric(
            dominant_rows["Package Severity"],
            errors="coerce",
        ).max()

        if pd.isna(package_severity):
            package_severity = -1.0

        detail.loc[
            package_rows.index,
            "Python Package Severity",
        ] = float(package_severity)

    detail["Python Package Coverage Tie Rank"] = group[
        "Python Coverage Tie Rank"
    ].transform("max")
    detail["Python Package Lead Time Tie Rank"] = group[
        "Python Lead Time Tie Rank"
    ].transform("max")

    mixed_flags: dict[str, str] = {}
    package_quality: dict[str, str] = {}

    for package_key, package_rows in group:
        signal_set = set(
            package_rows["Python Buyer Signal"]
            .dropna()
            .astype(str)
            .str.strip()
        )

        mixed_flags[package_key] = (
            "MIXED PACKAGE - REVIEW FULL PO CHAIN"
            if (
                signal_set.intersection(SHORTAGE_SIGNALS)
                and signal_set.intersection(
                    INVENTORY_REDUCTION_SIGNALS
                )
            )
            else ""
        )

        quality_messages: list[str] = []

        if "Python Data Quality Flag" in package_rows.columns:
            for value in package_rows["Python Data Quality Flag"]:
                for part in nonblank_text(value).split(";"):
                    cleaned = part.strip()
                    if cleaned and cleaned not in quality_messages:
                        quality_messages.append(cleaned)

        package_quality[package_key] = "; ".join(quality_messages)

    detail["Python Mixed Signal Flag"] = detail[
        "Python Package Key"
    ].map(mixed_flags)
    detail["Python Package Data Quality Flag"] = detail[
        "Python Package Key"
    ].map(package_quality)

    lead_indices: list[int] = []

    for _, package_rows in group:
        dominant_rank = int(
            package_rows["Python Dominant Signal Rank"].max()
        )

        if dominant_rank <= 0:
            continue

        candidates = package_rows[
            package_rows["Python Signal Rank"].eq(dominant_rank)
        ].copy()

        candidates["__severity_sort"] = pd.to_numeric(
            candidates["Package Severity"],
            errors="coerce",
        ).fillna(-1)
        candidates["__value_sort"] = pd.to_numeric(
            candidates["PO Value"],
            errors="coerce",
        ).fillna(-1)
        candidates["__coverage_sort"] = pd.to_numeric(
            candidates["Python Coverage Tie Rank"],
            errors="coerce",
        ).fillna(-1_000_000)
        candidates["__lead_time_sort"] = pd.to_numeric(
            candidates["Python Lead Time Tie Rank"],
            errors="coerce",
        ).fillna(-1)
        candidates["__source_sort"] = pd.to_numeric(
            candidates["Source Row"],
            errors="coerce",
        ).fillna(10**12)

        if dominant_rank == SIGNAL_RANKS["Production Stop"]:
            candidates["__stop_start_sort"] = pd.to_datetime(
                candidates.get(
                    "Python Stop Start Date",
                    pd.Series(pd.NaT, index=candidates.index),
                ),
                errors="coerce",
            )
            candidates = candidates.sort_values(
                [
                    "__stop_start_sort",
                    "__severity_sort",
                    "__value_sort",
                    "__source_sort",
                ],
                ascending=[True, False, False, True],
                na_position="last",
                kind="stable",
            )
        else:
            candidates = candidates.sort_values(
                [
                    "__severity_sort",
                    "__coverage_sort",
                    "__lead_time_sort",
                    "__value_sort",
                    "__source_sort",
                ],
                ascending=[False, False, False, False, True],
                kind="stable",
            )

        lead_indices.append(int(candidates.index[0]))

    detail["Python Line Role"] = "NORMAL"
    detail["Python Main Queue Flag"] = "NO"

    lead_index_set = set(lead_indices)

    for index, row in detail.iterrows():
        signal = nonblank_text(row.get("Python Buyer Signal"))

        if index in lead_index_set:
            detail.at[index, "Python Main Queue Flag"] = "YES"

            if signal == "Production Stop":
                detail.at[index, "Python Line Role"] = (
                    "PRODUCTION STOP LEAD"
                )
            elif signal in {"Past Due", "Past Due PO"}:
                detail.at[index, "Python Line Role"] = (
                    "PAST DUE LEAD"
                )
            else:
                detail.at[index, "Python Line Role"] = "LEAD"
        else:
            if signal == "Production Stop":
                detail.at[index, "Python Line Role"] = (
                    "PRODUCTION STOP BUNDLE"
                )
            elif signal in {"Past Due", "Past Due PO"}:
                detail.at[index, "Python Line Role"] = (
                    "PAST DUE BUNDLE"
                )

    queue = detail.loc[lead_indices].copy()

    if queue.empty:
        return queue, detail

    queue["Signal"] = queue["Python Buyer Signal"]
    queue["Buyer Action"] = queue["Python Buyer Action"]
    queue["Action Count"] = queue[
        "Python Package Action Count"
    ].astype(int)
    queue["Mixed Signal Flag"] = queue[
        "Python Mixed Signal Flag"
    ]
    queue["Data Quality Flag"] = queue[
        "Python Package Data Quality Flag"
    ]
    queue["Source Work Package ID"] = (
        queue["Material-Supplier Key"]
        + "|"
        + queue["Signal"]
    )
    queue["Work Package ID"] = (
        queue["Buyer Code"]
        + "|"
        + queue["Material-Supplier Key"]
    )

    queue["Line Severity"] = queue["Package Severity"]
    queue["Package Severity"] = queue["Python Package Severity"]

    queue["Package Risk Display"] = queue.apply(
        package_risk_text,
        axis=1,
    )

    queue = queue.sort_values(
        [
            "Python Dominant Signal Rank",
            "Package Severity",
            "Python Package Coverage Tie Rank",
            "Python Package Lead Time Tie Rank",
            "PO Value",
            "Source Row",
        ],
        ascending=[False, False, False, False, False, True],
        kind="stable",
    ).reset_index(drop=True)

    queue.insert(0, "Priority", range(1, len(queue) + 1))

    queue["Description"] = queue.get(
        "Material Description",
        pd.Series("", index=queue.index),
    )
    queue["PO"] = queue.get(
        "PR/PO",
        pd.Series("", index=queue.index),
    )
    queue["Item"] = queue.get(
        "Item No",
        pd.Series("", index=queue.index),
    )
    queue["Document Type"] = queue.get(
        "Python Document Type",
        pd.Series("", index=queue.index),
    )
    queue["Document"] = queue.get(
        "PR/PO",
        pd.Series("", index=queue.index),
    )
    queue["Execution Reference"] = queue.get(
        "Python Execution Reference",
        pd.Series("", index=queue.index),
    )
    queue["Package State JSON"] = queue.apply(
        package_state_json,
        axis=1,
    )

    queue_columns = [
        "Priority",
        "Buyer Code",
        "Signal",
        "Material",
        "Description",
        "Supplier",
        "Document Type",
        "Document",
        "PO",
        "Item",
        "Execution Reference",
        "Buyer Action",
        "Package Risk Display",
        "Release da",
        "Date",
        "Quantity_Num",
        "Lead Time",
        "Python PldOrd Available Quantity",
        "Python Effective Current Stock",
        "Python Projected Safety Stock Depletion Date",
        "Python Projected Actual Shortage Date",
        "Python Safety Stock Depletion Status",
        "Python Actual Shortage Status",
        "Python Projection Horizon End",
        "Python Safety Stock Protection Order By Date",
        "Python Hard Shortage Prevention Order By Date",
        "Python PR Timing Result",
        "Python PR Timing Explanation",
        "Python PR Calculated Order By Date",
        "Python PR Quantity Warning",
        "Python Projected Coverage After PR Days",
        "Python Projection Confidence",
        "PO Value",
        "Action Count",
        "Material-Supplier Key",
        "Mixed Signal Flag",
        "Data Quality Flag",
        "Work Package ID",
        "Source Work Package ID",
        "Python Package Fingerprint",
        "Package State JSON",
        "Package Severity",
        "Line Severity",
        "Python Dominant Signal Rank",
        "Source Row",
    ]

    queue_columns = [
        column
        for column in queue_columns
        if column in queue.columns
    ]

    queue = queue.rename(
        columns={
            "Python Package Fingerprint": "Package Fingerprint",
        }
    )
    queue_columns = [
        "Package Fingerprint" if column == "Python Package Fingerprint"
        else column
        for column in queue_columns
    ]

    detail["Python Source Work Package ID"] = (
        detail["Material-Supplier Key"]
        + "|"
        + detail["Python Buyer Signal"]
    )
    detail["Python Work Package ID"] = (
        detail["Buyer Code"]
        + "|"
        + detail["Material-Supplier Key"]
    )

    return queue[queue_columns].copy(), detail


@st.cache_data(show_spinner=False)
def read_benchmark_main_queue(file_bytes: bytes) -> pd.DataFrame:
    excel_file = pd.ExcelFile(
        io.BytesIO(file_bytes),
        engine="openpyxl",
    )

    if "Main Queue" not in excel_file.sheet_names:
        raise ValueError(
            "The benchmark workbook has no Main Queue sheet."
        )

    return clean_dataframe(
        pd.read_excel(
            excel_file,
            sheet_name="Main Queue",
        )
    )


def normalize_work_package_id(value: object) -> str:
    text = nonblank_text(value)

    if text.startswith("B1|"):
        return text[3:]

    if text.startswith("B2|") or text.startswith("B3|"):
        return text[3:]

    return text


def compare_block_4_to_main_queue(
    python_queue: pd.DataFrame,
    excel_queue: pd.DataFrame,
) -> tuple[dict[str, float | int], pd.DataFrame]:
    python = python_queue.copy()
    excel = excel_queue.copy()

    python["__package_id"] = python[
        "Source Work Package ID"
    ].map(normalize_work_package_id)

    excel_work_package_col = find_column(
        excel,
        ["Work Package ID", "Work package ID"],
    )

    if excel_work_package_col is None:
        raise ValueError(
            "The benchmark Main Queue has no Work Package ID column."
        )

    excel["__package_id"] = excel[
        excel_work_package_col
    ].map(normalize_work_package_id)

    excel = excel[
        excel["__package_id"].ne("")
    ].copy()

    python_columns = {
        "Priority": "Python Priority",
        "Signal": "Python Signal",
        "Material": "Python Material",
        "Supplier": "Python Supplier",
        "PO": "Python PO",
        "Item": "Python Item",
        "PO Value": "Python PO Value",
        "Action Count": "Python Action Count",
        "Mixed Signal Flag": "Python Mixed Signal Flag",
        "Data Quality Flag": "Python Data Quality Flag",
        "Package Risk Display": "Python Package Risk Display",
        "Package Severity": "Python Package Severity",
    }

    python_compare = python[
        ["__package_id", *python_columns.keys()]
    ].rename(columns=python_columns)

    excel_map: dict[str, str] = {}

    for target, candidates in (
        ("Excel Priority", ["Priority"]),
        ("Excel Signal", ["Signal"]),
        ("Excel Material", ["Material"]),
        ("Excel Supplier", ["Supplier"]),
        ("Excel PO", ["PO", "PR/PO"]),
        ("Excel Item", ["Item", "Item No"]),
        ("Excel PO Value", ["PO Value"]),
        ("Excel Action Count", ["Action Count", "Package Action Count"]),
        ("Excel Mixed Signal Flag", ["Mixed Signal Flag"]),
        ("Excel Data Quality Flag", ["Data Quality Flag"]),
        ("Excel Package Risk Display", ["Package Risk Display"]),
    ):
        column = find_column(excel, candidates)
        if column is not None:
            excel_map[column] = target

    excel_compare = excel[
        ["__package_id", *excel_map.keys()]
    ].rename(columns=excel_map)

    comparison = python_compare.merge(
        excel_compare,
        how="outer",
        on="__package_id",
        indicator=True,
        validate="1:1",
    )

    comparison["Package ID Match"] = comparison["_merge"].eq("both")

    def text_match(
        left_column: str,
        right_column: str,
    ) -> pd.Series:
        if (
            left_column not in comparison.columns
            or right_column not in comparison.columns
        ):
            return pd.Series(True, index=comparison.index)

        return (
            comparison[left_column]
            .fillna("")
            .astype(str)
            .str.strip()
            .eq(
                comparison[right_column]
                .fillna("")
                .astype(str)
                .str.strip()
            )
        )

    def identifier_match(
        left_column: str,
        right_column: str,
        blank_equals_zero: bool = False,
    ) -> pd.Series:
        if (
            left_column not in comparison.columns
            or right_column not in comparison.columns
        ):
            return pd.Series(True, index=comparison.index)

        left_values = comparison[left_column].map(
            normalize_numeric_identifier
        )
        right_values = comparison[right_column].map(
            normalize_numeric_identifier
        )

        if blank_equals_zero:
            left_values = left_values.replace("", "0")
            right_values = right_values.replace("", "0")

        return left_values.eq(right_values)

    def numeric_match(
        left_column: str,
        right_column: str,
        tolerance: float = 0.01,
    ) -> pd.Series:
        if (
            left_column not in comparison.columns
            or right_column not in comparison.columns
        ):
            return pd.Series(True, index=comparison.index)

        left = pd.to_numeric(
            comparison[left_column],
            errors="coerce",
        )
        right = pd.to_numeric(
            comparison[right_column],
            errors="coerce",
        )

        both_blank = left.isna() & right.isna()
        comparable = left.notna() & right.notna()

        return both_blank | (
            comparable
            & left.sub(right).abs().le(tolerance)
        )

    comparison["Signal Match"] = text_match(
        "Python Signal",
        "Excel Signal",
    )
    comparison["Lead PO Match"] = identifier_match(
        "Python PO",
        "Excel PO",
    )
    comparison["Lead Item Match"] = identifier_match(
        "Python Item",
        "Excel Item",
        blank_equals_zero=True,
    )
    comparison["PO Value Match"] = numeric_match(
        "Python PO Value",
        "Excel PO Value",
    )
    comparison["Action Count Match"] = numeric_match(
        "Python Action Count",
        "Excel Action Count",
        tolerance=0.0,
    )
    comparison["Mixed Flag Match"] = text_match(
        "Python Mixed Signal Flag",
        "Excel Mixed Signal Flag",
    )
    comparison["Priority Match"] = numeric_match(
        "Python Priority",
        "Excel Priority",
        tolerance=0.0,
    )

    match_columns = [
        "Package ID Match",
        "Signal Match",
        "Lead PO Match",
        "Lead Item Match",
        "PO Value Match",
        "Action Count Match",
        "Mixed Flag Match",
        "Priority Match",
    ]

    comparison["Package Match"] = comparison[
        match_columns
    ].all(axis=1)

    matched_package_ids = int(
        comparison["Package ID Match"].sum()
    )
    exact_package_matches = int(
        comparison["Package Match"].sum()
    )

    metrics: dict[str, float | int] = {
        "python_packages": int(len(python)),
        "excel_packages": int(len(excel)),
        "matched_package_ids": matched_package_ids,
        "exact_package_matches": exact_package_matches,
        "signal_matches": int(
            (
                comparison["Package ID Match"]
                & comparison["Signal Match"]
            ).sum()
        ),
        "lead_po_matches": int(
            (
                comparison["Package ID Match"]
                & comparison["Lead PO Match"]
            ).sum()
        ),
        "lead_item_matches": int(
            (
                comparison["Package ID Match"]
                & comparison["Lead Item Match"]
            ).sum()
        ),
        "action_count_matches": int(
            (
                comparison["Package ID Match"]
                & comparison["Action Count Match"]
            ).sum()
        ),
        "mixed_flag_matches": int(
            (
                comparison["Package ID Match"]
                & comparison["Mixed Flag Match"]
            ).sum()
        ),
        "priority_matches": int(
            (
                comparison["Package ID Match"]
                & comparison["Priority Match"]
            ).sum()
        ),
        "mismatch_rows": int(
            (~comparison["Package Match"]).sum()
        ),
    }

    mismatches = comparison[
        ~comparison["Package Match"]
    ].copy()

    return metrics, mismatches


def run_multisource_builder() -> None:
    st.subheader("Live Multi-Source Build")
    st.caption(
        "Upload the five untouched source files. VantUP builds one enriched "
        "exception dataset without relying on the calculated Signal1 sheet."
    )

    st.markdown("### Source files")

    upload_col_1, upload_col_2 = st.columns(2)

    with upload_col_1:
        sap_file = st.file_uploader(
            "SAP planning report",
            type=["xlsx"],
            key="multisource_sap",
            help=(
                "Upload the untouched External Procurement Planning export. "
                "Both EPP report.xlsx and the former SAP Report.xlsx are "
                "accepted."
            ),
        )
        inventory_file = st.file_uploader(
            "Inventory / cost",
            type=["xlsx"],
            key="multisource_inventory",
        )
        consumption_file = st.file_uploader(
            "Consumption",
            type=["xlsx"],
            key="multisource_consumption",
        )

    with upload_col_2:
        open_po_file = st.file_uploader(
            "Open purchase orders",
            type=["xlsx"],
            key="multisource_open_po",
        )
        materials_file = st.file_uploader(
            "Stock detail",
            type=["xlsx"],
            key="multisource_materials",
            help=(
                "Used as a storage-location stock reconciliation source. "
                "It does not overwrite Inventory Cost Current Units."
            ),
        )

    required_files = {
        "SAP planning report": sap_file,
        "Munich Inventory Status": inventory_file,
        "Material Consumption Munich": consumption_file,
        "Open Purchase Orders Munich": open_po_file,
        "Materials stock": materials_file,
    }

    missing_files = [
        name
        for name, uploaded in required_files.items()
        if uploaded is None
    ]

    if missing_files:
        st.info(
            "Upload all five files to build the live source dataset. "
            "Still missing: "
            + ", ".join(missing_files)
        )
        return

    try:
        sap_df = read_sap_planning_report(sap_file.getvalue())
        inventory_df = read_source_sheet(
            inventory_file.getvalue(),
            "Inventory Cost_3",
            header_row=3,
        )
        consumption_year_df = read_source_sheet(
            consumption_file.getvalue(),
            "YearTotals_2",
            header_row=4,
        )
        consumption_weekly_df = read_source_sheet(
            consumption_file.getvalue(),
            "Weekly Summary_1",
            header_row=3,
        )
        open_po_df = read_source_sheet(
            open_po_file.getvalue(),
            "Details_1",
            header_row=2,
        )
        materials_df = read_source_sheet(
            materials_file.getvalue(),
            "SAPUI5 Export",
            header_row=0,
        )

        enriched, readiness = build_multisource_dataset(
            sap_df=sap_df,
            inventory_df=inventory_df,
            consumption_year_df=consumption_year_df,
            consumption_weekly_df=consumption_weekly_df,
            open_po_df=open_po_df,
            materials_df=materials_df,
            b1_source_code="",
        )

    except Exception as error:
        st.error("VantUP could not build the multi-source dataset.")
        st.exception(error)
        return

    st.success(
        "All five source files loaded and joined into the VantUP source layer."
    )

    exception_rows = len(enriched)
    unique_materials = int(enriched["Material"].nunique(dropna=True))
    master_matches = int(
        enriched.get(
            "Cost",
            pd.Series(index=enriched.index, dtype=float),
        ).notna().sum()
    )

    poitem_mask = (
        enriched.get(
            "MRP Element",
            pd.Series(index=enriched.index, dtype=object),
        )
        .fillna("")
        .astype(str)
        .str.strip()
        .eq("POitem")
    )
    poitem_rows = int(poitem_mask.sum())
    open_po_matches = int(
        (
            poitem_mask
            & enriched.get(
                "Open PO Match",
                pd.Series(False, index=enriched.index),
            ).fillna(False)
        ).sum()
    )

    quality_rows = int(
        enriched["Source Data Quality Flag"]
        .fillna("")
        .astype(str)
        .str.strip()
        .ne("")
        .sum()
    )

    metric_1, metric_2, metric_3, metric_4 = st.columns(4)
    metric_1.metric("Exception rows", f"{exception_rows:,}")
    metric_2.metric("Unique materials", f"{unique_materials:,}")
    metric_3.metric(
        "Inventory enrichment",
        f"{master_matches:,}/{exception_rows:,}",
    )
    metric_4.metric(
        "PO-item matches",
        f"{open_po_matches:,}/{poitem_rows:,}",
    )

    st.markdown("### Buyer-source readiness")
    safe_dataframe(
        readiness,
        width="stretch",
        hide_index=True,
    )


    st.markdown("### Source mapping used")

    mapping_table = pd.DataFrame(
        [
            {
                "VantUP field": "Exception line / dates / supplier",
                "Source": "External Procurement Planning report",
            },
            {
                "VantUP field": (
                    "Buyer assignment / cost / consumption / safety stock / "
                    "current stock"
                ),
                "Source": (
                    "Munich Inventory Status — Inventory Cost_3"
                ),
            },
            {
                "VantUP field": "Confirmation / open quantity / overdue data",
                "Source": (
                    "Open Purchase Orders Munich — Details_1"
                ),
            },
            {
                "VantUP field": "Actual consumption reference",
                "Source": (
                    "Material Consumption Munich — YearTotals_2 + "
                    "Weekly Summary_1"
                ),
            },
            {
                "VantUP field": "Storage-location stock reconciliation",
                "Source": "Materials — SAPUI5 Export",
            },
        ]
    )

    safe_dataframe(
        mapping_table,
        width="stretch",
        hide_index=True,
    )

    if button_switch(
        "Show enriched source preview",
        value=False,
        key="show_enriched_preview",
    ):
        st.markdown("### Enriched VantUP source preview")
        safe_dataframe(
            enriched.head(30),
            width="stretch",
            hide_index=True,
            height=420,
        )

    if quality_rows:
        if button_switch(
            f"Load source-quality report ({quality_rows:,} rows)",
            value=False,
            key="load_source_quality_report",
        ):
            quality_report = enriched[
                enriched["Source Data Quality Flag"]
                .fillna("")
                .astype(str)
                .str.strip()
                .ne("")
            ].copy()

            safe_dataframe(
                quality_report.head(40),
                width="stretch",
                hide_index=True,
                height=420,
            )

            st.download_button(
                "Download full source-quality report",
                data=dataframe_to_csv_bytes(quality_report),
                file_name="VantUP_Source_Quality_Report.csv",
                mime="text/csv",
            )
    else:
        st.success("No source-quality flags were generated.")

    st.download_button(
        "Download enriched VantUP source dataset",
        data=dataframe_to_csv_bytes(enriched),
        file_name="VantUP_Enriched_Source.csv",
        mime="text/csv",
    )

    st.divider()
    st.markdown("## Engine Migration — Block 3")
    st.caption(
        "Python now converts each enriched SAP exception line into a buyer "
        "signal. Block 4 below converts these lines into buyer work packages "
        "and a Python-generated Main Queue."
    )

    evaluation_date = st.date_input(
        "Live-source rule evaluation date",
        value=date.today(),
        key="block3_evaluation_date",
        help=(
            "Past Due Days for the current raw-source build depend on this "
            "date. Benchmark replay uses the date inferred from Signal1."
        ),
    )

    buyer_enriched = select_buyer_mrp_elements(enriched)
    excluded_planned_orders = int(
        enriched.get(
            "MRP Element",
            pd.Series("", index=enriched.index, dtype=object),
        )
        .fillna("")
        .astype(str)
        .str.strip()
        .eq("PldOrd")
        .sum()
    )
    st.caption(
        f"Buyer scope: {len(buyer_enriched):,} POitem, ShpgNt and PurRqs "
        f"exception rows. {excluded_planned_orders:,} PldOrd rows are "
        "excluded from buyer decisions."
    )

    rule_output = build_line_decision_rules(
        enriched=buyer_enriched,
        evaluation_date=evaluation_date,
    )

    signal_counts = (
        rule_output["Python Buyer Signal"]
        .value_counts(dropna=False)
        .rename_axis("Buyer Signal")
        .reset_index(name="Rows")
    )

    action_rows = int(
        rule_output["Python Buyer Signal"]
        .ne("Inventory OK")
        .sum()
    )
    critical_rows = int(
        rule_output["Python Buyer Signal"]
        .isin({"Production Stop", "Past Due"})
        .sum()
    )
    cash_rows = int(
        rule_output["Python Buyer Signal"]
        .isin({"Cancel PO", "Cancel PR", "PushBack1", "PushBack2"})
        .sum()
    )
    decision_quality_rows = int(
        rule_output["Python Data Quality Flag"]
        .fillna("")
        .astype(str)
        .str.strip()
        .ne("")
        .sum()
    )

    block3_metric_1, block3_metric_2, block3_metric_3, block3_metric_4 = (
        st.columns(4)
    )
    block3_metric_1.metric("Actionable lines", f"{action_rows:,}")
    block3_metric_2.metric(
        "Production Stop / Past Due",
        f"{critical_rows:,}",
    )
    block3_metric_3.metric(
        "Cancel / Pushback lines",
        f"{cash_rows:,}",
    )
    block3_metric_4.metric(
        "Lines with quality flags",
        f"{decision_quality_rows:,}",
    )

    st.markdown("### Python signal distribution")
    safe_dataframe(
        signal_counts,
        width="stretch",
        hide_index=True,
    )

    if button_switch(
        "Show Python line-decision preview",
        value=False,
        key="show_line_decision_preview",
    ):
        st.markdown("### Python line-decision preview")
        safe_dataframe(
            rule_output.head(30),
            width="stretch",
            hide_index=True,
            height=460,
        )

    st.download_button(
        "Download Block 3 Python line decisions",
        data=dataframe_to_csv_bytes(rule_output),
        file_name="VantUP_Block3_Line_Decisions.csv",
        mime="text/csv",
        type="primary",
    )

    st.divider()
    st.markdown("## Engine Migration — Block 4")
    st.caption(
        "Python now groups repeated SAP lines into buyer work packages, "
        "selects one lead line, calculates package severity and creates the "
        "prioritized Main Queue."
    )

    try:
        python_queue, python_package_detail = (
            build_python_work_packages(rule_output)
        )
    except Exception as error:
        st.error("Block 4 could not build Python work packages.")
        st.exception(error)
        python_queue = pd.DataFrame()
        python_package_detail = pd.DataFrame()

    if not python_queue.empty:
        st.markdown("### Queue")
        st.caption(
            "Lean cloud mode is active: large interactive data grids are "
            "disabled, previews are capped, and full data remains available "
            "through downloads. This keeps the Streamlit container stable on "
            "the tablet."
        )
        st.caption(
            "The Python Main Queue is now the operational queue. Buyer "
            "validation, status, ownership and follow-up are linked directly "
            "to each Python-generated work package."
        )
        if DATABASE_HEALTH["backend"] == "Turso Cloud":
            st.success(
                "Persistent Action Database connected: Turso Cloud. Buyer "
                "validations and history now survive Streamlit redeployments."
            )
        else:
            st.warning(
                "Local SQLite fallback is active. Add the Turso secrets in "
                "Streamlit Cloud to enable persistent storage."
            )

        current_actions = load_current_actions()
        action_history = load_all_action_history()

        validation_columns = [
            "work_package_id",
            "buyer_verdict",
            "status",
            "owner",
            "validation_notes",
            "next_follow_up_date",
            "updated_at",
        ]

        if current_actions.empty:
            live_queue = python_queue.copy()
            live_queue["App Verdict"] = ""
            live_queue["App Status"] = ""
            live_queue["App Owner"] = ""
            live_queue["App Notes"] = ""
            live_queue["App Follow-Up"] = ""
            live_queue["App Last Updated"] = ""
        else:
            validation_view = current_actions[
                validation_columns
            ].rename(
                columns={
                    "work_package_id": "Work Package ID",
                    "buyer_verdict": "App Verdict",
                    "status": "App Status",
                    "owner": "App Owner",
                    "validation_notes": "App Notes",
                    "next_follow_up_date": "App Follow-Up",
                    "updated_at": "App Last Updated",
                }
            )

            live_queue = python_queue.merge(
                validation_view,
                how="left",
                on="Work Package ID",
                validate="1:1",
            )

        buyer_codes = sorted(
            value
            for value in live_queue["Buyer Code"]
            .dropna()
            .astype(str)
            .str.strip()
            .unique()
            if value
        )
        buyer_options = ["All Buyers", *buyer_codes]

        operation_filter_1, operation_filter_2, operation_filter_3 = (
            st.columns(3)
        )

        with operation_filter_1:
            active_live_buyer = st.selectbox(
                "Active Buyer",
                options=buyer_options,
                index=(
                    buyer_options.index("B1")
                    if "B1" in buyer_options
                    else 0
                ),
                key="live_operations_buyer",
            )

        with operation_filter_2:
            live_signal_filter = st.multiselect(
                "Signal",
                options=sorted(
                    live_queue["Signal"]
                    .dropna()
                    .astype(str)
                    .unique()
                ),
                key="live_operations_signal",
            )

        with operation_filter_3:
            live_status_filter = st.multiselect(
                "Workflow status",
                options=[
                    "Not Reviewed",
                    *WORKFLOW_STATUSES,
                ],
                key="live_operations_status",
            )

        operation_filter_4, operation_filter_5 = st.columns(2)

        with operation_filter_4:
            live_supplier_filter = st.multiselect(
                "Supplier",
                options=sorted(
                    live_queue["Supplier"]
                    .dropna()
                    .astype(str)
                    .unique()
                ),
                key="live_operations_supplier",
            )

        with operation_filter_5:
            live_queue_search = st.text_input(
                "Search queue",
                placeholder="Material, PO, supplier, action...",
                key="live_operations_search",
            )

        buyer_queue = live_queue.copy()

        if active_live_buyer != "All Buyers":
            buyer_queue = buyer_queue[
                buyer_queue["Buyer Code"]
                .astype(str)
                .eq(active_live_buyer)
            ]

        if live_signal_filter:
            buyer_queue = buyer_queue[
                buyer_queue["Signal"].isin(live_signal_filter)
            ]

        if live_supplier_filter:
            buyer_queue = buyer_queue[
                buyer_queue["Supplier"]
                .astype(str)
                .isin(live_supplier_filter)
            ]

        if live_status_filter:
            normalized_status = (
                buyer_queue["App Status"]
                .fillna("")
                .astype(str)
                .str.strip()
                .replace("", "Not Reviewed")
            )
            buyer_queue = buyer_queue[
                normalized_status.isin(live_status_filter)
            ]

        if live_queue_search:
            live_search_mask = (
                buyer_queue
                .astype(str)
                .apply(
                    lambda column: column.str.contains(
                        live_queue_search,
                        case=False,
                        na=False,
                        regex=False,
                    )
                )
                .any(axis=1)
            )
            buyer_queue = buyer_queue.loc[live_search_mask]

        if active_live_buyer == "All Buyers":
            buyer_actions = current_actions.copy()
        else:
            buyer_actions = current_actions[
                current_actions["buyer_code"]
                .astype(str)
                .eq(active_live_buyer)
            ].copy()

        package_metric_1, package_metric_2, package_metric_3, package_metric_4 = (
            st.columns(4)
        )
        package_metric_1.metric(
            "Work packages",
            f"{len(buyer_queue):,}",
        )
        package_metric_2.metric(
            "Critical packages",
            f"{int(buyer_queue['Signal'].isin({'Production Stop', 'Past Due'}).sum()):,}",
        )
        package_metric_3.metric(
            "Queue value",
            f"€{pd.to_numeric(buyer_queue['PO Value'], errors='coerce').fillna(0).sum():,.0f}",
        )
        package_metric_4.metric(
            "Action lines in packages",
            f"{pd.to_numeric(buyer_queue['Action Count'], errors='coerce').fillna(0).sum():,.0f}",
        )

        st.markdown("#### Pilot Evidence")
        evidence_1, evidence_2, evidence_3, evidence_4 = st.columns(4)

        validated_count = len(buyer_actions)
        correct_count = (
            int(buyer_actions["buyer_verdict"].eq("Correct").sum())
            if not buyer_actions.empty
            else 0
        )
        completed_count = (
            int(buyer_actions["status"].eq("Done").sum())
            if not buyer_actions.empty
            else 0
        )
        reviewed_value = (
            pd.to_numeric(
                buyer_actions["po_value"],
                errors="coerce",
            ).fillna(0).sum()
            if not buyer_actions.empty
            else 0
        )

        evidence_1.metric("Validated packages", f"{validated_count:,}")
        evidence_2.metric(
            "Correct recommendations",
            f"{correct_count:,}",
        )
        evidence_3.metric(
            "Completed packages",
            f"{completed_count:,}",
        )
        evidence_4.metric(
            "Value reviewed",
            f"€{reviewed_value:,.0f}",
        )

        with st.expander("Action Log backup and restore"):
            if current_actions.empty:
                st.caption("No saved buyer validations yet.")
            else:
                st.caption(
                    f"{len(current_actions):,} active Action Log records are "
                    "stored in the database. Download the backup to inspect "
                    "the complete table."
                )

                st.download_button(
                    "Download current Action Log backup",
                    data=dataframe_to_csv_bytes(current_actions),
                    file_name="VantUP_Action_Log_Backup.csv",
                    mime="text/csv",
                    type="primary",
                )

            if not action_history.empty:
                st.download_button(
                    "Download full validation history",
                    data=dataframe_to_csv_bytes(action_history),
                    file_name="VantUP_Action_History.csv",
                    mime="text/csv",
                )

            st.markdown("**Restore Action Log backup**")
            st.caption(
                "All file types are visible in the picker because Android "
                "may label a downloaded CSV as a generic document. VantUP "
                "checks the file contents after selection."
            )

            restore_file = st.file_uploader(
                "Choose the downloaded Action Log backup",
                type=None,
                accept_multiple_files=False,
                key="restore_action_log_file_v10_1",
                help=(
                    "Choose VantUP_Action_Log_Backup.csv. Files with names "
                    "such as VantUP_Action_Log_Backup (1).csv are also valid."
                ),
            )

            if restore_file is not None:
                st.success(
                    f"Selected: {restore_file.name} "
                    f"({restore_file.size / 1024:.1f} KB)"
                )

            restore_submit = st.button(
                "Restore selected backup",
                key="restore_action_log_button_v10_1",
                type="primary",
                width="stretch",
                disabled=restore_file is None,
            )

            if restore_submit and restore_file is not None:
                try:
                    restored_count = restore_current_actions_backup(
                        restore_file
                    )
                    st.session_state["save_success"] = (
                        f"Restored {restored_count:,} Action Log records."
                    )
                    st.rerun()
                except Exception as error:
                    st.error("The Action Log backup could not be restored.")
                    st.exception(error)

        st.markdown("#### Packages")

        queue_display_columns = [
            "Priority",
            "Buyer Code",
            "Signal",
            "Material",
            "Description",
            "Supplier",
            "Document Type",
            "Document",
            "Item",
            "Buyer Action",
            "Package Risk Display",
            "PO Value",
            "Action Count",
            "App Verdict",
            "App Status",
            "App Owner",
            "App Follow-Up",
            "App Last Updated",
            "Mixed Signal Flag",
            "Data Quality Flag",
            "Work Package ID",
        ]
        queue_display_columns = [
            column
            for column in queue_display_columns
            if column in buyer_queue.columns
        ]

        st.write(
            f"Showing **{len(buyer_queue):,}** work packages"
        )
        safe_dataframe(
            buyer_queue[queue_display_columns].head(40),
            width="stretch",
            hide_index=True,
            height=520,
        )

        st.download_button(
            "Download live Main Queue",
            data=dataframe_to_csv_bytes(live_queue),
            file_name="VantUP_Live_Main_Queue.csv",
            mime="text/csv",
        )

        if buyer_queue.empty:
            st.warning("No work package matches the current filters.")
        else:
            st.markdown("#### Action Pack Detail")

            selected_live_package = st.selectbox(
                "Select work package",
                options=buyer_queue["Work Package ID"].tolist(),
                format_func=lambda package_id: (
                    buyer_queue.loc[
                        buyer_queue["Work Package ID"].eq(package_id),
                        [
                            "Priority",
                            "Signal",
                            "Material",
                            "Supplier",
                        ],
                    ]
                    .astype(str)
                    .agg(" | ".join, axis=1)
                    .iloc[0]
                ),
                key="live_operations_selected_package",
            )

            selected_queue_row = buyer_queue[
                buyer_queue["Work Package ID"].eq(
                    selected_live_package
                )
            ].iloc[0]

            selected_package_key = (
                str(selected_queue_row["Buyer Code"]).strip()
                + "|"
                + str(
                    selected_queue_row["Material-Supplier Key"]
                ).strip()
            )

            live_package_rows = python_package_detail[
                python_package_detail["Python Package Key"].eq(
                    selected_package_key
                )
            ].copy()

            action_summary_1, action_summary_2 = st.columns([1, 2])

            with action_summary_1:
                st.metric(
                    "Priority",
                    f"#{int(selected_queue_row['Priority'])}",
                )
                st.metric(
                    "Signal",
                    str(selected_queue_row["Signal"]),
                )
                st.metric(
                    "Package value",
                    f"€{float(pd.to_numeric(pd.Series([selected_queue_row['PO Value']]), errors='coerce').fillna(0).iloc[0]):,.0f}",
                )
                st.metric(
                    "Lines in package",
                    f"{int(pd.to_numeric(pd.Series([selected_queue_row['Action Count']]), errors='coerce').fillna(0).iloc[0])}",
                )

            with action_summary_2:
                st.markdown("**Recommended buyer action**")
                st.info(
                    str(selected_queue_row["Buyer Action"])
                )

                risk_text = str(
                    selected_queue_row.get(
                        "Package Risk Display",
                        "",
                    )
                    or ""
                ).strip()
                if risk_text:
                    st.markdown("**Why this matters**")
                    st.write(risk_text)

                for warning_column in (
                    "Mixed Signal Flag",
                    "Data Quality Flag",
                ):
                    warning_text = str(
                        selected_queue_row.get(
                            warning_column,
                            "",
                        )
                        or ""
                    ).strip()
                    if warning_text:
                        st.warning(warning_text)

            detail_columns = [
                "Source Row",
                "Buyer Code",
                "Material",
                "Material Description",
                "MRP Element",
                "PR/PO",
                "Item No",
                "Delivery",
                "Supplier",
                "Quantity_Num",
                "Exception",
                "Exception Message Description",
                "Reschedule",
                "Release da",
                "Date",
                "Python Buyer Signal",
                "Python Line Role",
                "Python Production Stop Days",
                "Python Safety Stock Remaining Days",
                "Python Past Due Days",
                "Python PO Creation Due Days",
                "PO Value",
                "Python Buyer Action",
                "Python Supplier Status",
                "Python Execution Reference",
                "Python Data Quality Flag",
            ]
            detail_columns = [
                column
                for column in detail_columns
                if column in live_package_rows.columns
            ]

            safe_dataframe(
                live_package_rows[detail_columns],
                width="stretch",
                hide_index=True,
                height=400,
            )

            st.markdown("#### Buyer Validation")

            selected_package_id = str(
                selected_queue_row["Work Package ID"]
            ).strip()
            selected_source_package_id = str(
                selected_queue_row["Source Work Package ID"]
            ).strip()
            selected_buyer_code = str(
                selected_queue_row["Buyer Code"]
            ).strip()

            saved_record = load_current_action(
                selected_package_id
            )

            verdict_options = [
                "Needs Check",
                "Correct",
                "Wrong",
                "Already Resolved",
            ]
            status_options = WORKFLOW_STATUSES

            saved_verdict = (
                saved_record.get("buyer_verdict")
                if saved_record
                else None
            )
            saved_status = (
                saved_record.get("status")
                if saved_record
                else None
            )
            saved_owner = (
                str(saved_record.get("owner") or "")
                if saved_record
                else ""
            )
            saved_notes = (
                str(saved_record.get("validation_notes") or "")
                if saved_record
                else ""
            )
            saved_follow_up = (
                saved_record.get("next_follow_up_date")
                if saved_record
                else None
            )

            follow_up_toggle_key = (
                f"live_follow_up_enabled_{selected_package_id}"
            )
            follow_up_date_key = (
                f"live_follow_up_date_{selected_package_id}"
            )

            if follow_up_toggle_key not in st.session_state:
                st.session_state[follow_up_toggle_key] = bool(
                    saved_follow_up
                )

            use_follow_up = button_switch(
                "Set a next follow-up date",
                key=follow_up_toggle_key,
                help=(
                    "This control sits outside the save form so the date "
                    "field can appear immediately when selected."
                ),
            )

            with st.form(
                f"live_validation_{selected_package_id}",
                clear_on_submit=False,
            ):
                validation_1, validation_2, validation_3 = st.columns(3)

                with validation_1:
                    buyer_verdict = st.selectbox(
                        "Buyer verdict",
                        verdict_options,
                        index=option_index(
                            verdict_options,
                            saved_verdict,
                            "Needs Check",
                        ),
                    )

                with validation_2:
                    workflow_status = st.selectbox(
                        "Status",
                        status_options,
                        index=option_index(
                            status_options,
                            saved_status,
                            "Open",
                        ),
                    )

                with validation_3:
                    owner = st.text_input(
                        "Action Owner",
                        value=saved_owner,
                    )

                validation_notes = st.text_area(
                    "Validation notes",
                    value=saved_notes,
                )

                next_follow_up = None

                if use_follow_up:
                    next_follow_up = st.date_input(
                        "Next follow-up date",
                        value=parse_saved_date(saved_follow_up),
                        key=follow_up_date_key,
                    )
                else:
                    st.caption(
                        "No follow-up date will be saved for this package."
                    )

                submitted = st.form_submit_button(
                    "Save validation",
                    type="primary",
                )

            if submitted:
                source_file_label = " | ".join(
                    [
                        sap_file.name,
                        inventory_file.name,
                        consumption_file.name,
                        open_po_file.name,
                        materials_file.name,
                    ]
                )

                validation_record = {
                    "work_package_id": selected_package_id,
                    "source_work_package_id": (
                        selected_source_package_id
                    ),
                    "buyer_code": selected_buyer_code,
                    "source_file": source_file_label,
                    "priority": float(
                        selected_queue_row["Priority"]
                    ),
                    "signal": str(
                        selected_queue_row["Signal"]
                    ),
                    "material": str(
                        selected_queue_row["Material"]
                    ),
                    "supplier": str(
                        selected_queue_row["Supplier"]
                    ),
                    "po": str(
                        selected_queue_row["PO"]
                    ),
                    "recommended_action": str(
                        selected_queue_row["Buyer Action"]
                    ),
                    "po_value": float(
                        pd.to_numeric(
                            pd.Series(
                                [selected_queue_row["PO Value"]]
                            ),
                            errors="coerce",
                        ).fillna(0).iloc[0]
                    ),
                    "buyer_verdict": buyer_verdict,
                    "validation_notes": (
                        validation_notes.strip()
                    ),
                    "status": workflow_status,
                    "owner": owner.strip(),
                    "next_follow_up_date": (
                        next_follow_up.isoformat()
                        if next_follow_up is not None
                        else None
                    ),
                }

                save_validation(validation_record)
                st.session_state["save_success"] = (
                    f"Saved validation for {selected_package_id}."
                )
                st.rerun()

            package_history = load_action_history(
                selected_package_id
            )

            with st.expander(
                "Validation history for this work package"
            ):
                if package_history.empty:
                    st.caption(
                        "No saved validation history for this package."
                    )
                else:
                    safe_dataframe(
                        package_history,
                        width="stretch",
                        hide_index=True,
                    )

    st.divider()
    st.markdown("### Optional Excel benchmark validation")
    st.caption(
        "The benchmark is no longer processed immediately when selected. "
        "Choose the file inside the form and press Run validation. This avoids "
        "a heavy six-file rerun during upload."
    )

    with st.form("benchmark_validation_form", clear_on_submit=False):
        benchmark_upload = st.file_uploader(
            "Current VantUP workbook containing Signal1",
            type=["xlsx"],
            key="benchmark_validation_upload",
        )
        validation_submitted = st.form_submit_button(
            "Run benchmark validation",
            type="primary",
        )

    if validation_submitted:
        if benchmark_upload is None:
            st.warning("Choose the VantUP benchmark workbook first.")
        else:
            st.session_state["benchmark_validation_bytes"] = (
                benchmark_upload.getvalue()
            )
            st.session_state["benchmark_validation_name"] = (
                benchmark_upload.name
            )

    if "benchmark_validation_bytes" in st.session_state:
        clear_col, file_col = st.columns([1, 4])

        with clear_col:
            if st.button("Clear benchmark"):
                st.session_state.pop(
                    "benchmark_validation_bytes",
                    None,
                )
                st.session_state.pop(
                    "benchmark_validation_name",
                    None,
                )
                gc.collect()
                st.rerun()

        with file_col:
            st.caption(
                "Loaded benchmark: "
                + st.session_state.get(
                    "benchmark_validation_name",
                    "VantUP workbook",
                )
            )

        try:
            with st.spinner("Reading Signal1 and replaying Python rules..."):
                benchmark_df = read_benchmark_signal1(
                    st.session_state["benchmark_validation_bytes"]
                )
                inferred_evaluation_date = (
                    infer_benchmark_evaluation_date(benchmark_df)
                )
                replay_date = (
                    inferred_evaluation_date
                    if inferred_evaluation_date is not None
                    else evaluation_date
                )

                (
                    replay_metrics,
                    replay_mismatches,
                    replay_comparison,
                ) = compare_block_3_replay_to_benchmark(
                    benchmark_df=benchmark_df,
                    evaluation_date=replay_date,
                )

            st.markdown("### Block 3A — Logic replay on Excel inputs")
            st.caption(
                "Python reruns the rules on the exact Signal1 inputs. "
                "Current-source refresh differences cannot create false "
                "mismatches here."
            )
            st.info(
                "Excel's Delay Days helper is zero on many Reschedule-out "
                "rows. For exception 15, Python validates the date gap against "
                "Excel Decision Rules, which is the field used for PushBack1 "
                "and PushBack2."
            )

            if inferred_evaluation_date is not None:
                st.caption(
                    "Benchmark calculation date inferred as "
                    f"{inferred_evaluation_date.isoformat()}."
                )

            replay_rows = int(replay_metrics["rows"])
            replay_signal_matches = int(
                replay_metrics["signal_matches"]
            )
            replay_signal_rate = (
                replay_signal_matches / replay_rows * 100
                if replay_rows
                else 0.0
            )

            replay_metric_1, replay_metric_2, replay_metric_3, replay_metric_4 = (
                st.columns(4)
            )
            replay_metric_1.metric(
                "Benchmark rows replayed",
                f"{replay_rows:,}",
            )
            replay_metric_2.metric(
                "Buyer Signal match",
                f"{replay_signal_rate:.2f}%",
                delta=f"{replay_signal_matches:,}/{replay_rows:,}",
            )

            replay_rank_compared = int(
                replay_metrics["rank_compared"]
            )
            replay_rank_matches = int(
                replay_metrics["rank_matches"]
            )
            replay_rank_rate = (
                replay_rank_matches / replay_rank_compared * 100
                if replay_rank_compared
                else 0.0
            )
            replay_metric_3.metric(
                "Signal Rank match",
                (
                    f"{replay_rank_rate:.2f}%"
                    if replay_rank_compared
                    else "N/A"
                ),
                delta=(
                    f"{replay_rank_matches:,}/"
                    f"{replay_rank_compared:,}"
                ),
            )
            replay_metric_4.metric(
                "True logic mismatch rows",
                f"{int(replay_metrics['mismatch_rows']):,}",
            )

            replay_secondary = pd.DataFrame(
                [
                    {
                        "Calculation": (
                            "Reschedule Gap — Exception 15"
                        ),
                        "Matches": int(
                            replay_metrics["delay_matches"]
                        ),
                        "Compared": int(
                            replay_metrics["delay_compared"]
                        ),
                    },
                    {
                        "Calculation": "Decision Rules",
                        "Matches": int(
                            replay_metrics["decision_matches"]
                        ),
                        "Compared": int(
                            replay_metrics["decision_compared"]
                        ),
                    },
                    {
                        "Calculation": "Production Stop Days",
                        "Matches": int(
                            replay_metrics["stop_matches"]
                        ),
                        "Compared": int(
                            replay_metrics["stop_compared"]
                        ),
                    },
                    {
                        "Calculation": (
                            "Safety Stock Remaining Days"
                        ),
                        "Matches": int(
                            replay_metrics["remaining_matches"]
                        ),
                        "Compared": int(
                            replay_metrics["remaining_compared"]
                        ),
                    },
                    {
                        "Calculation": "Past Due Days",
                        "Matches": int(
                            replay_metrics["past_due_matches"]
                        ),
                        "Compared": int(
                            replay_metrics["past_due_compared"]
                        ),
                    },
                ]
            )

            replay_secondary["Match Rate"] = replay_secondary.apply(
                lambda row: (
                    row["Matches"] / row["Compared"] * 100
                    if row["Compared"]
                    else float("nan")
                ),
                axis=1,
            )

            safe_dataframe(
                replay_secondary,
                width="stretch",
                hide_index=True,
            )

            if int(replay_metrics["mismatch_rows"]) == 0:
                st.success(
                    "Block 3 logic replay passed. Python reproduces the "
                    "Excel line-level decisions."
                )
            else:
                st.warning(
                    f"Block 3 logic replay still has "
                    f"{int(replay_metrics['mismatch_rows']):,} true "
                    "mismatched rows."
                )

            if not replay_mismatches.empty:
                if button_switch(
                    "Load true logic mismatch preview",
                    value=False,
                    key="load_true_mismatch_preview",
                ):
                    safe_dataframe(
                        replay_mismatches.head(30),
                        width="stretch",
                        hide_index=True,
                        height=450,
                    )

                st.download_button(
                    "Download true Block 3 mismatch report",
                    data=replay_mismatches.to_csv(
                        index=False
                    ).encode("utf-8"),
                    file_name=(
                        "VantUP_Block3_True_Logic_Mismatches.csv"
                    ),
                    mime="text/csv",
                )

            st.markdown("### Block 4A — Work-package replay")
            st.caption(
                "Python rebuilds the Main Queue from the exact Signal1 "
                "benchmark inputs and compares package IDs, lead PO lines, "
                "action counts, mixed-signal flags and priority."
            )

            benchmark_rule_output = build_line_decision_rules(
                enriched=benchmark_df.copy(),
                evaluation_date=replay_date,
            )
            benchmark_python_queue, _ = build_python_work_packages(
                benchmark_rule_output
            )
            benchmark_excel_queue = read_benchmark_main_queue(
                st.session_state["benchmark_validation_bytes"]
            )

            block4_metrics, block4_mismatches = (
                compare_block_4_to_main_queue(
                    python_queue=benchmark_python_queue,
                    excel_queue=benchmark_excel_queue,
                )
            )

            block4_metric_1, block4_metric_2, block4_metric_3, block4_metric_4 = (
                st.columns(4)
            )
            block4_metric_1.metric(
                "Python packages",
                f"{int(block4_metrics['python_packages']):,}",
            )
            block4_metric_2.metric(
                "Excel packages",
                f"{int(block4_metrics['excel_packages']):,}",
            )
            block4_metric_3.metric(
                "Package IDs matched",
                f"{int(block4_metrics['matched_package_ids']):,}",
            )
            block4_metric_4.metric(
                "Block 4 mismatch rows",
                f"{int(block4_metrics['mismatch_rows']):,}",
            )

            block4_matched = int(
                block4_metrics["matched_package_ids"]
            )
            block4_secondary = pd.DataFrame(
                [
                    {
                        "Check": "Signal",
                        "Matches": int(
                            block4_metrics["signal_matches"]
                        ),
                        "Compared": block4_matched,
                    },
                    {
                        "Check": "Lead PO",
                        "Matches": int(
                            block4_metrics["lead_po_matches"]
                        ),
                        "Compared": block4_matched,
                    },
                    {
                        "Check": "Lead Item",
                        "Matches": int(
                            block4_metrics["lead_item_matches"]
                        ),
                        "Compared": block4_matched,
                    },
                    {
                        "Check": "Action Count",
                        "Matches": int(
                            block4_metrics["action_count_matches"]
                        ),
                        "Compared": block4_matched,
                    },
                    {
                        "Check": "Mixed Signal Flag",
                        "Matches": int(
                            block4_metrics["mixed_flag_matches"]
                        ),
                        "Compared": block4_matched,
                    },
                    {
                        "Check": "Priority",
                        "Matches": int(
                            block4_metrics["priority_matches"]
                        ),
                        "Compared": block4_matched,
                    },
                ]
            )
            block4_secondary["Match Rate"] = block4_secondary.apply(
                lambda row: (
                    row["Matches"] / row["Compared"] * 100
                    if row["Compared"]
                    else float("nan")
                ),
                axis=1,
            )

            safe_dataframe(
                block4_secondary,
                width="stretch",
                hide_index=True,
            )

            if int(block4_metrics["mismatch_rows"]) == 0:
                st.success(
                    "Block 4 passed. Python reproduces the Excel work "
                    "packages and priority queue."
                )
            else:
                st.warning(
                    f"Block 4 found "
                    f"{int(block4_metrics['mismatch_rows']):,} package "
                    "differences. Review the report before activating the "
                    "Python Main Queue as the production queue."
                )

                if button_switch(
                    "Load Block 4 mismatch preview",
                    value=False,
                    key="load_block4_mismatch_preview",
                ):
                    safe_dataframe(
                        block4_mismatches.head(30),
                        width="stretch",
                        hide_index=True,
                        height=500,
                    )

                st.download_button(
                    "Download Block 4 mismatch report",
                    data=block4_mismatches.to_csv(
                        index=False
                    ).encode("utf-8"),
                    file_name="VantUP_Block4_Mismatches.csv",
                    mime="text/csv",
                )

            run_drift = button_switch(
                "Run current-source vs Excel snapshot diagnostic",
                value=False,
                key="run_source_snapshot_diagnostic",
                help=(
                    "Optional and memory-intensive. It compares the current "
                    "five raw files with the older Excel snapshot."
                ),
            )

            if run_drift:
                with st.spinner("Comparing current source with Excel snapshot..."):
                    (
                        block3_metrics,
                        block3_mismatches,
                        block3_comparison,
                    ) = compare_block_3_to_benchmark(
                        engine_df=rule_output,
                        benchmark_df=benchmark_df,
                    )

                st.markdown(
                    "### Block 3B — Current source vs Excel snapshot"
                )
                st.caption(
                    "Diagnostic only. Changed dates, safety stock or "
                    "consumption represent source drift, not rule failure."
                )

                matched_rows = int(block3_metrics["matched_rows"])
                signal_rate = float(block3_metrics["signal_rate"])

                snapshot_metric_1, snapshot_metric_2, snapshot_metric_3 = (
                    st.columns(3)
                )
                snapshot_metric_1.metric(
                    "Exact snapshot rows matched",
                    f"{matched_rows:,}",
                    delta=(
                        f"{matched_rows:,}/"
                        f"{int(block3_metrics['engine_rows']):,}"
                    ),
                )
                snapshot_metric_2.metric(
                    "Signal match on overlap",
                    f"{signal_rate:.2f}%",
                    delta=(
                        f"{int(block3_metrics['signal_matches']):,}/"
                        f"{matched_rows:,}"
                    ),
                )
                snapshot_metric_3.metric(
                    "Drift / mismatch rows",
                    f"{int(block3_metrics['mismatch_rows']):,}",
                )

                if not block3_mismatches.empty:
                    if button_switch(
                        "Load source-drift preview",
                        value=False,
                        key="load_source_drift_preview",
                    ):
                        safe_dataframe(
                            block3_mismatches.head(30),
                            width="stretch",
                            hide_index=True,
                            height=450,
                        )

                    st.download_button(
                        "Download source-snapshot drift report",
                        data=block3_mismatches.to_csv(
                            index=False
                        ).encode("utf-8"),
                        file_name=(
                            "VantUP_Block3_Source_Snapshot_Drift.csv"
                        ),
                        mime="text/csv",
                    )

                if button_switch(
                    "Load full matched-row comparison preview",
                    value=False,
                    key="load_full_snapshot_comparison",
                ):
                    safe_dataframe(
                        block3_comparison.head(30),
                        width="stretch",
                        hide_index=True,
                        height=500,
                    )

                del block3_comparison
                gc.collect()

            del replay_comparison
            gc.collect()

        except Exception as error:
            st.error(
                "Benchmark validation failed safely. The live source build "
                "is still available."
            )
            st.exception(error)


def row_text(row: pd.Series, column: str | None) -> str:
    if column is None:
        return ""

    value = row.get(column)

    if pd.isna(value):
        return ""

    return str(value).strip()


def row_number(row: pd.Series, column: str | None) -> float:
    if column is None:
        return 0.0

    value = pd.to_numeric(
        pd.Series([row.get(column)]),
        errors="coerce",
    ).fillna(0).iloc[0]

    return float(value)


def option_index(options: list[str], saved_value: object, default: str) -> int:
    value = str(saved_value or default)
    return options.index(value) if value in options else options.index(default)


def parse_action_types(value: object) -> list[str]:
    """Return valid action tags from the persisted JSON representation."""
    if isinstance(value, list):
        candidates = value
    else:
        raw_value = str(value or "").strip()
        if not raw_value:
            return []
        try:
            parsed = json.loads(raw_value)
        except (TypeError, ValueError, json.JSONDecodeError):
            parsed = [part.strip() for part in raw_value.split("|")]
        candidates = parsed if isinstance(parsed, list) else []

    return [
        str(action)
        for action in candidates
        if str(action) in ACTION_TYPES
    ]


def parse_saved_date(value: object) -> date:
    if not value:
        return date.today()

    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return date.today()


def start_review_timer(timer_key: str) -> str:
    if timer_key not in st.session_state:
        st.session_state[timer_key] = datetime.now().isoformat(
            timespec="seconds"
        )
    return str(st.session_state[timer_key])


def elapsed_review_seconds(review_started_at: object) -> float:
    try:
        started = datetime.fromisoformat(str(review_started_at))
    except (TypeError, ValueError):
        return 0.0

    elapsed = (datetime.now() - started).total_seconds()
    return float(max(0.0, min(elapsed, 8 * 60 * 60)))


def choose_demo_packages(
    queue_df: pd.DataFrame,
    signal_col: str | None,
    priority_col: str | None,
    count: int = 6,
) -> pd.DataFrame:
    """
    Select a small, deterministic sample with varied signals where possible.
    """
    candidate = queue_df.copy()

    if priority_col:
        candidate[priority_col] = pd.to_numeric(
            candidate[priority_col],
            errors="coerce",
        )
        candidate = candidate.sort_values(priority_col, na_position="last")

    if signal_col:
        varied = candidate.drop_duplicates(subset=[signal_col]).head(count)

        if len(varied) < count:
            remaining = candidate.loc[~candidate.index.isin(varied.index)]
            varied = pd.concat(
                [varied, remaining.head(count - len(varied))],
                ignore_index=False,
            )

        return varied.head(count).copy()

    return candidate.head(count).copy()


def add_demo_buyers(
    queue_df: pd.DataFrame,
    signal_df: pd.DataFrame,
    work_package_col: str,
    signal_package_col: str | None,
    signal_col: str | None,
    priority_col: str | None,
    queue_description_col: str | None,
    signal_description_col: str | None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Keep the uploaded data as B1 and create small dummy B2/B3 datasets.

    No workbook file is changed. Dummy rows exist only during the app session.
    """
    queue_b1 = queue_df.copy()
    signal_b1 = signal_df.copy()

    queue_b1["Buyer Code"] = "B1"
    signal_b1["Buyer Code"] = "B1"

    sample_queue = choose_demo_packages(
        queue_b1,
        signal_col=signal_col,
        priority_col=priority_col,
        count=6,
    )

    sample_source_ids = (
        sample_queue[work_package_col]
        .astype(str)
        .str.strip()
        .tolist()
    )

    if signal_package_col:
        sample_signal = signal_b1[
            signal_b1[signal_package_col]
            .astype(str)
            .str.strip()
            .isin(sample_source_ids)
        ].copy()
    else:
        sample_signal = signal_b1.head(20).copy()

    queue_frames = [queue_b1]
    signal_frames = [signal_b1]

    for buyer_code in ("B2", "B3"):
        queue_dummy = sample_queue.copy()
        signal_dummy = sample_signal.copy()

        queue_dummy["Buyer Code"] = buyer_code
        signal_dummy["Buyer Code"] = buyer_code

        if queue_description_col:
            queue_dummy[queue_description_col] = (
                queue_dummy[queue_description_col]
                .fillna("")
                .astype(str)
                + f" [DUMMY {buyer_code}]"
            )

        if signal_description_col:
            signal_dummy[signal_description_col] = (
                signal_dummy[signal_description_col]
                .fillna("")
                .astype(str)
                + f" [DUMMY {buyer_code}]"
            )

        queue_frames.append(queue_dummy)
        signal_frames.append(signal_dummy)

    combined_queue = pd.concat(queue_frames, ignore_index=True)
    combined_signal = pd.concat(signal_frames, ignore_index=True)

    combined_queue["__source_work_package_id"] = (
        combined_queue[work_package_col]
        .astype(str)
        .str.strip()
    )

    if signal_package_col:
        combined_signal["__source_work_package_id"] = (
            combined_signal[signal_package_col]
            .astype(str)
            .str.strip()
        )
    else:
        combined_signal["__source_work_package_id"] = ""

    combined_queue["__app_work_package_id"] = (
        combined_queue["Buyer Code"]
        + "|"
        + combined_queue["__source_work_package_id"]
    )

    combined_signal["__app_work_package_id"] = (
        combined_signal["Buyer Code"]
        + "|"
        + combined_signal["__source_work_package_id"]
    )

    return combined_queue, combined_signal



def run_sap_native_validation() -> None:
    """Show the three-report source joins and calculated queue for review."""
    st.subheader("SAP-Native Validation")
    st.caption(
        "Upload the same three untouched full SAP exports used in Work. "
        "This view exposes source coverage and line decisions for validation."
    )

    col_1, col_2, col_3 = st.columns(3)
    with col_1:
        sap_file = st.file_uploader(
            "External Procurement Planning (EPP)",
            type=["xlsx"],
            key="validation_epp",
        )
    with col_2:
        coverage_file = st.file_uploader(
            "Monitor Material Coverage",
            type=["xlsx"],
            key="validation_coverage",
        )
    with col_3:
        stock_file = st.file_uploader(
            "Stock - Multiple Materials",
            type=["xlsx"],
            key="validation_stock",
        )

    evaluation_date = st.date_input(
        "Evaluation date", value=date.today(), key="validation_date"
    )

    if any(file is None for file in (sap_file, coverage_file, stock_file)):
        st.info("Upload all three reports to inspect the SAP-native build.")
        return

    try:
        sap_df = read_sap_planning_report(sap_file.getvalue())
        coverage_df = read_monitor_material_coverage(coverage_file.getvalue())
        stock_df = read_stock_multiple_materials(stock_file.getvalue())
        enriched, readiness = build_sap_native_dataset(
            sap_df, coverage_df, stock_df
        )
        enriched = attach_material_projection_facts(
            enriched,
            evaluation_date,
        )
        buyer_rows = select_buyer_mrp_elements(enriched)
        decisions = build_sap_native_line_decision_rules(
            buyer_rows, evaluation_date
        )
        queue, detail = build_python_work_packages(decisions)
    except Exception as error:
        st.error("VantUP could not validate the three SAP reports.")
        st.exception(error)
        return

    metric_1, metric_2, metric_3, metric_4 = st.columns(4)
    metric_1.metric("EPP buyer rows", f"{len(buyer_rows):,}")
    metric_2.metric(
        "Coverage matches",
        f"{int(enriched.get('Coverage Match', pd.Series(False, index=enriched.index)).sum()):,}",
    )
    metric_3.metric(
        "Stock matches",
        f"{int(enriched.get('Stock Match', pd.Series(False, index=enriched.index)).sum()):,}",
    )
    metric_4.metric("Work packages", f"{len(queue):,}")

    st.markdown("### Buyer readiness")
    safe_dataframe(readiness, hide_index=True, height=260)

    st.markdown("### Calculated queue")
    preview_columns = [
        "Priority", "Buyer Code", "Signal", "Material", "Supplier",
        "Document Type", "Document", "Buyer Action", "Package Risk Display",
        "PO Value",
    ]
    preview_columns = [column for column in preview_columns if column in queue]
    safe_dataframe(queue[preview_columns], hide_index=True, height=500)

    download_1, download_2 = st.columns(2)
    with download_1:
        st.download_button(
            "Download calculated queue",
            dataframe_to_csv_bytes(queue),
            "VantUP_SAP_Native_Queue.csv",
            "text/csv",
            width="stretch",
        )
    with download_2:
        st.download_button(
            "Download line decisions",
            dataframe_to_csv_bytes(detail),
            "VantUP_SAP_Native_Line_Decisions.csv",
            "text/csv",
            width="stretch",
        )


@st.cache_data(show_spinner=False, max_entries=2)
def build_fast_operational_queue(
    sap_bytes: bytes,
    coverage_bytes: bytes,
    stock_bytes: bytes,
    evaluation_date_iso: str,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, object]]:
    """Build the queue from three untouched, full SAP exports."""
    sap_df = read_sap_planning_report(sap_bytes)
    coverage_df = read_monitor_material_coverage(coverage_bytes)
    stock_df = read_stock_multiple_materials(stock_bytes)

    enriched, _ = build_sap_native_dataset(
        sap_df=sap_df,
        coverage_df=coverage_df,
        stock_df=stock_df,
    )
    evaluation_date = date.fromisoformat(evaluation_date_iso)
    enriched = attach_material_projection_facts(
        enriched,
        evaluation_date,
    )

    mrp_element = (
        enriched.get(
            "MRP Element",
            pd.Series("", index=enriched.index, dtype=object),
        )
        .fillna("")
        .astype(str)
        .str.strip()
    )
    mrp_element_counts = {
        str(element): int(count)
        for element, count in mrp_element.value_counts().items()
    }

    buyer_enriched = select_buyer_mrp_elements(enriched)

    if buyer_enriched.empty:
        raise ValueError(
            "The SAP planning report contains no POitem, ShpgNt or PurRqs "
            "rows for the buyer decision engine."
        )

    decisions = build_sap_native_line_decision_rules(
        enriched=buyer_enriched,
        evaluation_date=evaluation_date,
    )
    queue, detail = build_python_work_packages(decisions)

    keep_detail = [
        "Python Package Key", "Python Package Fingerprint", "Source Row",
        "Buyer Code",
        "Material", "Material Description", "MRP Element", "PR/PO",
        "Item No", "Delivery", "Supplier", "Quantity_Num", "Exception",
        "Exception Message Description", "Reschedule", "Release da", "Date",
        "GR Date", "Python Buyer Signal", "Python Line Role",
        "Python Production Stop Days",
        "Python Physical Stockout Confirmed",
        "Python Safety Stock Breach Active",
        "Python Safety Stock Remaining Days", "Python Past Due Days",
        "Python PO Creation Due Days", "Python Days Until Release",
        "Python Days to Shortage", "Python Planned Delivery Time Days",
        "Python PldOrd Available Quantity",
        "Python PldOrd Duplicate Rows Removed",
        "Python Effective Current Stock",
        "Python Projection Daily Demand",
        "Python Projection Demand Basis",
        "Python Projected Safety Stock Depletion Date",
        "Python Projected Actual Shortage Date",
        "Python Safety Stock Protection Order By Date",
        "Python Hard Shortage Prevention Order By Date",
        "Python Projection Confident",
        "Python Projection Confidence",
        "Python Projection Horizon Limited",
        "Python PR Timing Result",
        "Python PR Timing Explanation",
        "Python PR Calculated Order By Date",
        "Python PR Timing Difference Days",
        "Python PR Timing Lateness Days",
        "Python PR Timing Prematurity Days",
        "Python PR Quantity Warning",
        "Python Projected Coverage After PR Days",
        "Coverage First Shortage On", "Coverage Shortage Quantity",
        "Coverage Days Supply Working", "Safety Stock (ZMM_INC)",
        "Current Stock", "Lead Time", "PO Value", "Python Buyer Action",
        "Python Supplier Status", "Python Document Type",
        "Python Execution Reference",
        "Python Data Quality Flag", "Material-Supplier Key",
    ]
    keep_detail = [column for column in keep_detail if column in detail.columns]
    detail = detail[keep_detail].copy()

    metadata = {
        "source_exception_rows": int(len(enriched)),
        "exception_rows": int(len(buyer_enriched)),
        "excluded_planned_order_rows": int(mrp_element.eq("PldOrd").sum()),
        "pldord_supply_rows": int(mrp_element.eq("PldOrd").sum()),
        "excluded_other_element_rows": int(
            (~mrp_element.isin(BUYER_MRP_ELEMENTS | {"PldOrd"})).sum()
        ),
        "mrp_element_counts": mrp_element_counts,
        "work_packages": int(len(queue)),
        "critical_packages": int(
            queue["Signal"].isin({"Production Stop", "Past Due PO"}).sum()
        ),
        "queue_po_value": float(
            pd.to_numeric(queue["PO Value"], errors="coerce")
            .fillna(0).sum()
        ),
        "action_lines": int(
            pd.to_numeric(queue["Action Count"], errors="coerce")
            .fillna(0).sum()
        ),
        "evaluation_date": evaluation_date_iso,
        "projection_config": PROJECTION_CONFIG_VERSION,
        "buyer_codes": sorted(
            queue["Buyer Code"].dropna().astype(str).unique().tolist()
        ),
        "buyer_count": int(queue["Buyer Code"].nunique(dropna=True)),
        "coverage_matched_rows": int(
            buyer_enriched.get(
                "Coverage Match",
                pd.Series(False, index=buyer_enriched.index),
            ).fillna(False).sum()
        ),
        "stock_matched_rows": int(
            buyer_enriched.get(
                "Stock Match",
                pd.Series(False, index=buyer_enriched.index),
            ).fillna(False).sum()
        ),
        "valued_rows": int(
            pd.to_numeric(
                buyer_enriched.get(
                    "PO Value",
                    pd.Series(float("nan"), index=buyer_enriched.index),
                ),
                errors="coerce",
            ).notna().sum()
        ),
    }

    del sap_df, coverage_df, stock_df
    del enriched, buyer_enriched, decisions
    gc.collect()
    return queue, detail, metadata


def baseline_existing_done_package_fingerprints(
    queue: pd.DataFrame,
) -> int:
    """
    Anchor pre-v8.1 Done records once to the currently loaded SAP facts.

    Records that are not present in this first complete queue stay unanchored
    and will therefore be surfaced for review if they appear later.
    """
    migration_name = "v8_1_done_package_fingerprint_baseline"
    connection = get_database_connection()

    try:
        already_applied = connection.execute(
            """
            SELECT 1
            FROM app_migrations
            WHERE migration_name = ?
            """,
            (migration_name,),
        ).fetchone()
        if already_applied is not None:
            return 0

        fingerprint_map = {
            str(row["Work Package ID"]).strip(): str(
                row.get("Package Fingerprint") or ""
            ).strip()
            for _, row in queue.iterrows()
            if str(row.get("Work Package ID") or "").strip()
            and str(row.get("Package Fingerprint") or "").strip()
        }
        updated = 0

        rows = connection.execute(
            """
            SELECT work_package_id
            FROM current_actions
            WHERE status = 'Done'
              AND (
                    package_fingerprint IS NULL
                    OR TRIM(package_fingerprint) = ''
              )
            """
        ).fetchall()
        for (work_package_id,) in rows:
            package_id = str(work_package_id or "").strip()
            package_fingerprint = fingerprint_map.get(package_id, "")
            if not package_fingerprint:
                continue
            connection.execute(
                """
                UPDATE current_actions
                SET package_fingerprint = ?
                WHERE work_package_id = ?
                  AND status = 'Done'
                  AND (
                        package_fingerprint IS NULL
                        OR TRIM(package_fingerprint) = ''
                  )
                """,
                (package_fingerprint, package_id),
            )
            updated += 1

        connection.execute(
            """
            INSERT INTO app_migrations (migration_name, applied_at)
            VALUES (?, ?)
            """,
            (
                migration_name,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        connection.commit()
        return updated
    finally:
        close_database_connection(connection)


def add_completion_visibility_columns(
    live_queue: pd.DataFrame,
) -> pd.DataFrame:
    """Classify completed packages and explain meaningful state changes."""
    result = live_queue.copy()
    for column in (
        "App Status",
        "App Package Fingerprint",
        "App Package State JSON",
        "Package Fingerprint",
        "Package State JSON",
    ):
        if column not in result.columns:
            result[column] = ""

    saved_status = (
        result["App Status"]
        .fillna("")
        .astype(str)
        .str.strip()
    )
    saved_fingerprint = (
        result["App Package Fingerprint"]
        .fillna("")
        .astype(str)
        .str.strip()
    )
    current_fingerprint = (
        result["Package Fingerprint"]
        .fillna("")
        .astype(str)
        .str.strip()
    )
    is_done = saved_status.eq("Done")
    changed_since_completion = pd.Series(
        False,
        index=result.index,
        dtype=bool,
    )
    change_summaries = pd.Series("", index=result.index, dtype=object)
    change_details = pd.Series("", index=result.index, dtype=object)
    change_sources = pd.Series("", index=result.index, dtype=object)

    for index in result.index[is_done]:
        comparison = compare_package_state_snapshots(
            result.at[index, "App Package State JSON"],
            result.at[index, "Package State JSON"],
        )
        if bool(comparison.get("available", False)):
            changed = bool(comparison.get("changed", False))
            changed_since_completion.at[index] = changed
            if changed:
                change_summaries.at[index] = str(
                    comparison.get("summary") or ""
                )
                change_details.at[index] = "\n".join(
                    str(value)
                    for value in comparison.get("details", [])
                )
                change_sources.at[index] = str(
                    comparison.get("source") or ""
                )
            continue

        legacy_changed = bool(
            not saved_fingerprint.at[index]
            or not current_fingerprint.at[index]
            or (
                saved_fingerprint.at[index]
                != current_fingerprint.at[index]
            )
        )
        changed_since_completion.at[index] = legacy_changed
        if legacy_changed:
            change_summaries.at[index] = (
                "This item changed after it was marked Done. Detailed change "
                "information was not stored for this older action."
            )
            change_sources.at[index] = "legacy"

    completed_unchanged = is_done & ~changed_since_completion

    result["Changed Since Completion"] = changed_since_completion
    result["Changed Since Completion Summary"] = change_summaries
    result["Changed Since Completion Details"] = change_details
    result["Changed Since Completion Source"] = change_sources
    result["Completed Unchanged"] = completed_unchanged
    result["Queue Status"] = saved_status.replace("", "Not Reviewed")
    result.loc[
        changed_since_completion,
        "Queue Status",
    ] = "Changed since completion"
    return result


def clear_fast_database_cache() -> None:
    """Refresh shared workflow data only after an actual database change."""
    for key in (
        "fast_current_actions_cache",
        "fast_pilot_outcomes_cache",
    ):
        st.session_state.pop(key, None)


def fast_current_actions() -> pd.DataFrame:
    if "fast_current_actions_cache" not in st.session_state:
        st.session_state["fast_current_actions_cache"] = (
            load_current_actions()
        )
    return st.session_state["fast_current_actions_cache"].copy()


def fast_pilot_outcomes() -> pd.DataFrame:
    if "fast_pilot_outcomes_cache" not in st.session_state:
        st.session_state["fast_pilot_outcomes_cache"] = (
            load_pilot_outcomes()
        )
    return st.session_state["fast_pilot_outcomes_cache"].copy()


def dataframe_record(
    dataframe: pd.DataFrame,
    key_column: str,
    key_value: object,
) -> dict[str, object] | None:
    if dataframe.empty or key_column not in dataframe.columns:
        return None
    matches = dataframe[
        dataframe[key_column].astype(str).eq(str(key_value))
    ]
    return matches.iloc[0].to_dict() if not matches.empty else None


def clear_fast_workspace() -> None:
    for key in (
        "fast_live_queue",
        "fast_package_detail",
        "fast_build_metadata",
        "fast_source_names",
        "fast_refresh_id",
        "active_review_package",
        "active_follow_up_package",
        "review_started_at::bulk",
        "fast_bulk_review_enabled",
    ):
        st.session_state.pop(key, None)

    st.session_state["fast_upload_generation"] = (
        int(st.session_state.get("fast_upload_generation", 0)) + 1
    )


@st.fragment
def render_fast_operations_fragment() -> None:
    queue = st.session_state["fast_live_queue"].copy()
    detail = st.session_state["fast_package_detail"].copy()

    if (
        "Package Fingerprint" not in queue.columns
        or queue["Package Fingerprint"].fillna("").astype(str).str.strip().eq("").all()
    ):
        package_fingerprints = build_package_fingerprints(detail)
        queue["Package Fingerprint"] = queue["Work Package ID"].map(
            package_fingerprints
        ).fillna("")
        if "Python Package Key" in detail.columns:
            detail["Python Package Fingerprint"] = detail[
                "Python Package Key"
            ].map(package_fingerprints).fillna("")
        st.session_state["fast_live_queue"] = queue
        st.session_state["fast_package_detail"] = detail

    if (
        "Package State JSON" not in queue.columns
        or queue["Package State JSON"]
        .fillna("")
        .astype(str)
        .str.strip()
        .eq("")
        .all()
    ):
        queue["Package State JSON"] = queue.apply(
            package_state_json,
            axis=1,
        )
        st.session_state["fast_live_queue"] = queue

    if not st.session_state.get("fast_done_baseline_checked", False):
        if baseline_existing_done_package_fingerprints(queue):
            clear_fast_database_cache()
        st.session_state["fast_done_baseline_checked"] = True

    if "fast_fragment_message" in st.session_state:
        st.success(st.session_state.pop("fast_fragment_message"))

    current_actions = fast_current_actions()
    pilot_outcomes = fast_pilot_outcomes()
    if not {"ignore_reason", "ignored_at"}.issubset(
        current_actions.columns
    ):
        clear_fast_database_cache()
        current_actions = fast_current_actions()
        pilot_outcomes = fast_pilot_outcomes()
    validation_columns = [
        "work_package_id", "buyer_verdict", "status", "owner",
        "validation_notes", "next_follow_up_date", "updated_at",
        "package_fingerprint", "package_state_json",
    ]

    if current_actions.empty:
        live_queue = queue.copy()
        for column in (
            "App Verdict", "App Status", "App Owner", "App Notes",
            "App Follow-Up", "App Last Updated",
            "App Package Fingerprint", "App Package State JSON",
        ):
            live_queue[column] = ""
    else:
        validation_view = current_actions[validation_columns].rename(
            columns={
                "work_package_id": "Work Package ID",
                "buyer_verdict": "App Verdict",
                "status": "App Status",
                "owner": "App Owner",
                "validation_notes": "App Notes",
                "next_follow_up_date": "App Follow-Up",
                "updated_at": "App Last Updated",
                "package_fingerprint": "App Package Fingerprint",
                "package_state_json": "App Package State JSON",
            }
        )
        live_queue = queue.merge(
            validation_view,
            how="left",
            on="Work Package ID",
            validate="1:1",
        )

    live_queue = add_completion_visibility_columns(live_queue)
    current_package_fingerprints = dict(
        zip(
            live_queue["Work Package ID"].astype(str),
            live_queue["Package Fingerprint"].fillna("").astype(str),
        )
    )

    follow_up_dates = pd.to_datetime(
        live_queue["App Follow-Up"], errors="coerce"
    ).dt.normalize()
    workflow_status = (
        live_queue["App Status"]
        .fillna("")
        .astype(str)
        .str.strip()
        .replace("", "Not Reviewed")
    )
    today_timestamp = pd.Timestamp(date.today()).normalize()
    live_queue["Follow-Up State"] = "None"
    live_queue.loc[follow_up_dates.gt(today_timestamp), "Follow-Up State"] = (
        "Scheduled"
    )
    live_queue.loc[follow_up_dates.eq(today_timestamp), "Follow-Up State"] = (
        "Due Today"
    )
    live_queue.loc[follow_up_dates.lt(today_timestamp), "Follow-Up State"] = (
        "Overdue"
    )
    live_queue.loc[
        workflow_status.eq("Done") & follow_up_dates.isna(),
        "Follow-Up State",
    ] = "Completed"
    live_queue.loc[
        live_queue["Changed Since Completion"],
        "Follow-Up State",
    ] = "None"

    st.markdown("### Priority queue")
    filter_1, filter_2, filter_visibility = st.columns([1, 2, 1])

    with filter_1:
        buyer_options = ["All Buyers"] + sorted(
            live_queue["Buyer Code"].dropna().astype(str).unique()
        )
        active_buyer = st.selectbox(
            "Active Buyer",
            buyer_options,
            index=(
                buyer_options.index("M06")
                if "M06" in buyer_options
                else 0
            ),
            key="fast_active_buyer",
        )

    with filter_2:
        search_text = st.text_input(
            "Search",
            placeholder="Material, PO, supplier or action",
            key="fast_search",
        )

    with filter_visibility:
        show_completed = st.checkbox(
            "Show completed",
            value=False,
            key="fast_show_completed",
            help=(
                "Completed packages stay hidden while their SAP facts are "
                "unchanged. A material change brings them back automatically."
            ),
        )

    buyer_scope = live_queue.copy()
    if active_buyer != "All Buyers":
        buyer_scope = buyer_scope[
            buyer_scope["Buyer Code"].astype(str).eq(active_buyer)
        ]
    hidden_completed_count = int(
        buyer_scope["Completed Unchanged"].fillna(False).sum()
    )
    if hidden_completed_count:
        st.caption(
            f"{hidden_completed_count:,} completed package"
            f"{'s' if hidden_completed_count != 1 else ''} hidden."
        )

    with st.expander("More filters"):
        filter_3, filter_4, filter_5, filter_6 = st.columns(4)
        with filter_3:
            signal_filter = st.multiselect(
                "Signal",
                sorted(
                    live_queue["Signal"].dropna().astype(str).unique()
                ),
                key="fast_signal_filter",
            )
        with filter_4:
            status_filter = st.multiselect(
                "Status",
                [
                    "Not Reviewed",
                    *WORKFLOW_STATUSES,
                    "Changed since completion",
                ],
                key="fast_status_filter",
            )
        with filter_5:
            supplier_filter = st.multiselect(
                "Supplier",
                sorted(
                    live_queue["Supplier"].dropna().astype(str).unique()
                ),
                key="fast_supplier_filter",
            )
        with filter_6:
            follow_up_filter = st.multiselect(
                "Follow-up",
                ["Overdue", "Due Today", "Scheduled", "None", "Completed"],
                key="fast_follow_up_filter",
            )

    filtered = buyer_scope.copy()

    if not show_completed:
        filtered = filtered[~filtered["Completed Unchanged"]]

    if signal_filter:
        filtered = filtered[filtered["Signal"].isin(signal_filter)]

    if supplier_filter:
        filtered = filtered[
            filtered["Supplier"].astype(str).isin(supplier_filter)
        ]

    if follow_up_filter:
        filtered = filtered[
            filtered["Follow-Up State"].isin(follow_up_filter)
        ]

    if status_filter:
        filtered = filtered[
            filtered["Queue Status"].isin(status_filter)
        ]

    if search_text:
        search_columns = [
            column
            for column in (
                "Material", "Description", "Supplier", "Document",
                "PO", "Buyer Action", "Signal",
            )
            if column in filtered.columns
        ]
        search_blob = (
            filtered[search_columns]
            .fillna("")
            .astype(str)
            .agg(" ".join, axis=1)
        )
        mask = search_blob.str.contains(
            search_text,
            case=False,
            na=False,
            regex=False,
        )
        filtered = filtered.loc[mask]

    if active_buyer == "All Buyers":
        buyer_actions = current_actions
    elif current_actions.empty:
        buyer_actions = current_actions
    else:
        buyer_actions = current_actions[
            current_actions["buyer_code"]
            .astype(str)
            .eq(active_buyer)
        ]

    follow_up_actions = current_actions.copy()
    if not follow_up_actions.empty:
        follow_up_action_dates = pd.to_datetime(
            follow_up_actions["next_follow_up_date"],
            errors="coerce",
        ).dt.normalize()
        follow_up_actions = follow_up_actions[
            follow_up_action_dates.notna()
            & ~follow_up_actions["status"].eq("Done")
        ].copy()
        follow_up_action_dates = pd.to_datetime(
            follow_up_actions["next_follow_up_date"],
            errors="coerce",
        ).dt.normalize()
        follow_up_actions["Follow-Up State"] = "Scheduled"
        follow_up_actions.loc[
            follow_up_action_dates.eq(today_timestamp),
            "Follow-Up State",
        ] = "Due Today"
        follow_up_actions.loc[
            follow_up_action_dates.lt(today_timestamp),
            "Follow-Up State",
        ] = "Overdue"
        follow_up_actions["__follow_up_order"] = (
            follow_up_actions["Follow-Up State"]
            .map({"Overdue": 0, "Due Today": 1, "Scheduled": 2})
            .fillna(3)
        )
        if active_buyer != "All Buyers":
            follow_up_actions = follow_up_actions[
                follow_up_actions["buyer_code"]
                .astype(str)
                .eq(active_buyer)
            ]
        follow_up_actions = follow_up_actions.sort_values(
            ["__follow_up_order", "next_follow_up_date", "priority"],
            ascending=[True, True, True],
            kind="stable",
        )

    metric_1, metric_2, metric_3, metric_4 = st.columns(4)
    metric_1.metric("Packages shown", f"{len(filtered):,}")
    metric_2.metric(
        "Critical packages",
        f"{int(filtered['Signal'].isin({'Production Stop', 'Past Due PO'}).sum()):,}",
    )
    reviewed_count = int(
        filtered["App Status"].fillna("").astype(str).str.strip().ne("").sum()
    )
    metric_3.metric("Reviewed", f"{reviewed_count:,}")
    due_follow_ups = int(
        follow_up_actions.get(
            "Follow-Up State",
            pd.Series(dtype=object),
        ).isin({"Overdue", "Due Today"}).sum()
    )
    metric_4.metric("Follow-ups due", f"{due_follow_ups:,}")

    st.markdown("#### Follow-up Queue")
    st.caption(
        "Saved commitments remain here even when a new SAP refresh removes "
        "or changes the original exception."
    )
    if follow_up_actions.empty:
        st.caption("No active follow-ups for this buyer.")
    else:
        follow_up_columns = [
            "Follow-Up State", "next_follow_up_date", "priority", "signal",
            "material", "supplier", "po", "status", "owner",
            "validation_notes",
        ]
        follow_up_view = follow_up_actions[follow_up_columns].rename(
            columns={
                "next_follow_up_date": "Follow-Up",
                "priority": "Original Priority",
                "signal": "Signal",
                "material": "Material",
                "supplier": "Supplier",
                "po": "PO / PR",
                "status": "Status",
                "owner": "Owner",
                "validation_notes": "Notes",
            }
        )
        safe_dataframe(
            follow_up_view,
            hide_index=True,
            height=300,
            max_rows=50,
        )

        follow_up_package_id = st.selectbox(
            "Update follow-up",
            follow_up_actions["work_package_id"].tolist(),
            format_func=lambda package_id: (
                follow_up_actions.loc[
                    follow_up_actions["work_package_id"].eq(package_id),
                    ["next_follow_up_date", "material", "supplier"],
                ]
                .astype(str)
                .agg(" | ".join, axis=1)
                .iloc[0]
            ),
            key="fast_follow_up_package",
        )
        follow_up_record = follow_up_actions[
            follow_up_actions["work_package_id"].eq(
                follow_up_package_id
            )
        ].iloc[0]
        follow_up_outcome = dataframe_record(
            pilot_outcomes,
            "work_package_id",
            follow_up_package_id,
        )
        follow_up_timer_key = (
            f"review_started_at::followup::{follow_up_package_id}"
        )
        if (
            st.session_state.get("active_follow_up_package")
            != follow_up_package_id
        ):
            st.session_state["active_follow_up_package"] = (
                follow_up_package_id
            )
            st.session_state[follow_up_timer_key] = (
                datetime.now().isoformat(timespec="seconds")
            )
        follow_up_review_started_at = start_review_timer(
            follow_up_timer_key
        )

        with st.form(
            f"fast_follow_up_form_{follow_up_package_id}",
            clear_on_submit=False,
            enter_to_submit=False,
        ):
            follow_control_1, follow_control_2 = st.columns(2)
            with follow_control_1:
                follow_status = st.selectbox(
                    "Follow-up status",
                    BUYER_WORKFLOW_STATUSES,
                    index=option_index(
                        BUYER_WORKFLOW_STATUSES,
                        follow_up_record.get("status"),
                        "Follow-up Pending",
                    ),
                    key=f"follow_status_{follow_up_package_id}",
                )
                keep_follow_up = st.checkbox(
                    "Keep another follow-up",
                    value=True,
                    key=f"follow_keep_{follow_up_package_id}",
                )
                next_follow_up_candidate = st.date_input(
                    "Next follow-up",
                    value=parse_saved_date(
                        follow_up_record.get("next_follow_up_date")
                    ),
                    key=f"follow_date_{follow_up_package_id}",
                )
            with follow_control_2:
                follow_outcome_type = st.selectbox(
                    "Overall business outcome",
                    OUTCOME_TYPES,
                    index=option_index(
                        OUTCOME_TYPES,
                        (
                            follow_up_outcome.get("outcome_type")
                            if follow_up_outcome else ""
                        ),
                        "",
                    ),
                    key=f"follow_outcome_{follow_up_package_id}",
                )
                follow_action_types = st.multiselect(
                    "Actions taken",
                    ACTION_TYPES,
                    default=parse_action_types(
                        follow_up_outcome.get("action_types")
                        if follow_up_outcome else ""
                    ),
                    key=f"follow_actions_{follow_up_package_id}",
                )

            follow_notes = st.text_area(
                "Follow-up notes",
                value=str(
                    follow_up_record.get("validation_notes") or ""
                ),
                key=f"follow_notes_{follow_up_package_id}",
            )
            with st.expander("Optional measurement and evidence"):
                follow_measure_1, follow_measure_2, follow_measure_3 = (
                    st.columns(3)
                )
                with follow_measure_1:
                    follow_quantity = st.number_input(
                        "Quantity affected",
                        min_value=0.0,
                        value=float(
                            (
                                follow_up_outcome.get(
                                    "confirmed_quantity", 0
                                )
                                if follow_up_outcome else 0
                            )
                            or 0
                        ),
                        step=1.0,
                        key=f"follow_quantity_{follow_up_package_id}",
                    )
                with follow_measure_2:
                    follow_days_moved = st.number_input(
                        "Days moved",
                        min_value=0.0,
                        value=float(
                            (
                                follow_up_outcome.get(
                                    "confirmed_days_moved", 0
                                )
                                if follow_up_outcome else 0
                            )
                            or 0
                        ),
                        step=1.0,
                        key=f"follow_days_{follow_up_package_id}",
                    )
                with follow_measure_3:
                    follow_impact_value = st.number_input(
                        "Value affected €",
                        min_value=0.0,
                        value=float(
                            (
                                follow_up_outcome.get(
                                    "confirmed_impact_value", 0
                                )
                                if follow_up_outcome else 0
                            )
                            or 0
                        ),
                        step=100.0,
                        key=f"follow_value_{follow_up_package_id}",
                    )
                follow_evidence = st.text_input(
                    "SAP reference",
                    value=(
                        str(
                            follow_up_outcome.get(
                                "evidence_reference", ""
                            )
                            or ""
                        )
                        if follow_up_outcome else ""
                    ),
                    key=f"follow_evidence_{follow_up_package_id}",
                )
            follow_save_clicked = st.form_submit_button(
                "Save follow-up",
                type="primary",
            )

        if follow_save_clicked:
            next_follow_up = (
                next_follow_up_candidate if keep_follow_up else None
            )
            effective_follow_status = follow_status
            if next_follow_up is not None and follow_status == "Done":
                effective_follow_status = "Follow-up Pending"

            if follow_status == "Done" and not follow_outcome_type:
                st.error("Select an outcome before closing the package.")
            elif (
                follow_status == "Follow-up Pending"
                and next_follow_up is None
            ):
                st.error(
                    "Keep a next date or choose a different status."
                )
            else:
                follow_validation_record = {
                    "work_package_id": follow_up_package_id,
                    "source_work_package_id": str(
                        follow_up_record.get(
                            "source_work_package_id", ""
                        )
                    ),
                    "buyer_code": str(
                        follow_up_record.get("buyer_code", "")
                    ),
                    "source_file": str(
                        follow_up_record.get("source_file", "")
                    ),
                    "priority": float(
                        pd.to_numeric(
                            pd.Series(
                                [follow_up_record.get("priority")]
                            ),
                            errors="coerce",
                        ).fillna(0).iloc[0]
                    ),
                    "signal": str(follow_up_record.get("signal", "")),
                    "material": str(
                        follow_up_record.get("material", "")
                    ),
                    "supplier": str(
                        follow_up_record.get("supplier", "")
                    ),
                    "po": str(follow_up_record.get("po", "")),
                    "recommended_action": str(
                        follow_up_record.get("recommended_action", "")
                    ),
                    "po_value": float(
                        pd.to_numeric(
                            pd.Series([follow_up_record.get("po_value")]),
                            errors="coerce",
                        ).fillna(0).iloc[0]
                    ),
                    "buyer_verdict": str(
                        follow_up_record.get(
                            "buyer_verdict", "Needs Check"
                        )
                    ),
                    "validation_notes": follow_notes.strip(),
                    "status": effective_follow_status,
                    "owner": str(
                        st.session_state.get("fast_tester_name")
                        or follow_up_record.get("owner")
                        or ""
                    ).strip(),
                    "next_follow_up_date": (
                        next_follow_up.isoformat()
                        if next_follow_up else None
                    ),
                    "review_started_at": follow_up_review_started_at,
                    "review_duration_seconds": elapsed_review_seconds(
                        follow_up_review_started_at
                    ),
                    "review_mode": "follow-up",
                    "package_fingerprint": (
                        current_package_fingerprints.get(
                            follow_up_package_id,
                            "",
                        )
                        or str(
                            follow_up_record.get(
                                "package_fingerprint", ""
                            )
                            or ""
                        ).strip()
                    ),
                }
                save_validation(follow_validation_record)

                if follow_outcome_type or follow_action_types:
                    save_pilot_outcome(
                        {
                            "work_package_id": follow_up_package_id,
                            "buyer_code": str(
                                follow_up_record.get("buyer_code", "")
                            ),
                            "signal": str(
                                follow_up_record.get("signal", "")
                            ),
                            "material": str(
                                follow_up_record.get("material", "")
                            ),
                            "supplier": str(
                                follow_up_record.get("supplier", "")
                            ),
                            "po": str(follow_up_record.get("po", "")),
                            "outcome_type": follow_outcome_type,
                            "action_types": follow_action_types,
                            "confirmed_impact_value": follow_impact_value,
                            "confirmed_quantity": follow_quantity,
                            "confirmed_days_moved": follow_days_moved,
                            "evidence_reference": follow_evidence.strip(),
                            "completed_at": (
                                follow_up_outcome.get("completed_at")
                                if follow_up_outcome else None
                            ),
                        }
                    )

                st.session_state.pop(follow_up_timer_key, None)
                st.session_state.pop("active_follow_up_package", None)
                clear_fast_database_cache()
                st.session_state["fast_fragment_message"] = (
                    "Follow-up saved."
                )
                st.rerun(scope="fragment")

    st.markdown("#### Today's priority list")
    rows_per_page = 20
    pages = max(1, (len(filtered) + rows_per_page - 1) // rows_per_page)
    page = st.selectbox(
        "Page",
        list(range(1, pages + 1)),
        key="fast_queue_page",
    )
    start_row = (page - 1) * rows_per_page
    page_df = filtered.iloc[start_row:start_row + rows_per_page]

    queue_columns = [
        "Priority", "Signal", "Material", "Description", "Supplier",
        "Document Type", "Document", "Buyer Action", "Queue Status",
        "App Follow-Up",
    ]
    if active_buyer == "All Buyers":
        queue_columns.insert(1, "Buyer Code")
    queue_columns = [
        column for column in queue_columns if column in page_df.columns
    ]
    safe_dataframe(
        page_df[queue_columns],
        hide_index=True,
        height=460,
        max_rows=20,
    )

    with st.expander("Queue export"):
        st.download_button(
            "Download filtered queue",
            data=dataframe_to_csv_bytes(filtered),
            file_name="VantUP_Live_Main_Queue.csv",
            mime="text/csv",
            key="fast_queue_download",
        )

    if filtered.empty:
        st.info("No work package matches the current filters.")
        return

    with st.expander("Advanced: bulk review"):
        st.caption(
            "Apply one identical review to several packages. Every selected "
            "package receives its own database and history record."
        )

        bulk_enabled = button_switch(
            "Bulk review form",
            value=False,
            key="fast_bulk_review_enabled",
        )

        if bulk_enabled:
            bulk_timer_key = "review_started_at::bulk"
            bulk_review_started_at = start_review_timer(bulk_timer_key)

            def bulk_package_label(package_id: str) -> str:
                matching = filtered[
                    filtered["Work Package ID"].eq(package_id)
                ]
                if matching.empty:
                    return package_id
                row = matching.iloc[0]
                return (
                    f"#{int(row['Priority'])} | {row['Signal']} | "
                    f"{row['Material']} | {row['Supplier']}"
                )

            with st.form(
                "fast_bulk_review_form",
                clear_on_submit=False,
                enter_to_submit=False,
            ):
                bulk_package_ids = st.multiselect(
                    "Packages",
                    options=filtered["Work Package ID"].tolist(),
                    format_func=bulk_package_label,
                    key="fast_bulk_package_ids",
                )

                bulk_1, bulk_2, bulk_3 = st.columns(3)
                with bulk_1:
                    bulk_verdict = st.selectbox(
                        "Verdict",
                        BUYER_VERDICTS,
                        key="fast_bulk_verdict",
                    )
                with bulk_2:
                    bulk_status = st.selectbox(
                        "Status",
                        BUYER_WORKFLOW_STATUSES,
                        key="fast_bulk_status",
                    )
                with bulk_3:
                    st.text_input(
                        "Owner",
                        value=str(
                            st.session_state.get("fast_tester_name", "")
                        ),
                        disabled=True,
                    )

                bulk_notes = st.text_area(
                    "Shared note",
                    key="fast_bulk_notes",
                )

                bulk_follow_1, bulk_follow_2 = st.columns([1, 2])
                with bulk_follow_1:
                    bulk_use_follow_up = st.checkbox(
                        "Set follow-up date",
                        key="fast_bulk_followup_enabled",
                    )
                with bulk_follow_2:
                    bulk_follow_up_candidate = st.date_input(
                        "Follow-up",
                        value=date.today(),
                        key="fast_bulk_followup",
                    )

                bulk_outcome_1, bulk_outcome_2 = st.columns(2)
                with bulk_outcome_1:
                    bulk_outcome_type = st.selectbox(
                        "Overall business outcome",
                        OUTCOME_TYPES,
                        key="fast_bulk_outcome",
                    )
                with bulk_outcome_2:
                    bulk_action_types = st.multiselect(
                        "Actions taken",
                        ACTION_TYPES,
                        key="fast_bulk_actions",
                    )

                with st.expander("Optional evidence"):
                    bulk_evidence = st.text_input(
                        "Shared SAP reference",
                        key="fast_bulk_evidence",
                    )

                bulk_save_clicked = st.form_submit_button(
                    "Save selected packages",
                    type="primary",
                )

            if bulk_save_clicked:
                bulk_follow_up = (
                    bulk_follow_up_candidate
                    if bulk_use_follow_up
                    else None
                )
                effective_bulk_status = bulk_status
                if bulk_follow_up is not None and bulk_status == "Done":
                    effective_bulk_status = "Follow-up Pending"

                if not bulk_package_ids:
                    st.error("Select at least one package.")
                elif bulk_status == "Done" and not bulk_outcome_type:
                    st.error("Select a shared result for Done packages.")
                elif (
                    bulk_status == "Follow-up Pending"
                    and bulk_follow_up is None
                ):
                    st.error(
                        "Set a follow-up date for Follow-up Pending work."
                    )
                else:
                    selected_rows = filtered[
                        filtered["Work Package ID"].isin(
                            bulk_package_ids
                        )
                    ].copy()
                    total_duration = elapsed_review_seconds(
                        bulk_review_started_at
                    )
                    allocated_duration = (
                        total_duration / len(selected_rows)
                        if len(selected_rows)
                        else 0.0
                    )
                    validation_records: list[dict[str, object]] = []
                    outcome_records: list[dict[str, object]] = []

                    for _, bulk_row in selected_rows.iterrows():
                        package_id = str(
                            bulk_row["Work Package ID"]
                        ).strip()
                        validation_records.append(
                            {
                                "work_package_id": package_id,
                                "source_work_package_id": str(
                                    bulk_row["Source Work Package ID"]
                                ),
                                "buyer_code": str(bulk_row["Buyer Code"]),
                                "source_file": " | ".join(
                                    st.session_state.get(
                                        "fast_source_names", []
                                    )
                                ),
                                "priority": float(bulk_row["Priority"]),
                                "signal": str(bulk_row["Signal"]),
                                "material": str(bulk_row["Material"]),
                                "supplier": str(bulk_row["Supplier"]),
                                "po": str(bulk_row["PO"]),
                                "recommended_action": str(
                                    bulk_row["Buyer Action"]
                                ),
                                "po_value": float(
                                    pd.to_numeric(
                                        pd.Series([bulk_row["PO Value"]]),
                                        errors="coerce",
                                    ).fillna(0).iloc[0]
                                ),
                                "buyer_verdict": bulk_verdict,
                                "validation_notes": bulk_notes.strip(),
                                "status": effective_bulk_status,
                                "owner": str(
                                    st.session_state.get(
                                        "fast_tester_name", ""
                                    )
                                ).strip(),
                                "next_follow_up_date": (
                                    bulk_follow_up.isoformat()
                                    if bulk_follow_up else None
                                ),
                                "review_started_at": (
                                    bulk_review_started_at
                                ),
                                "review_duration_seconds": (
                                    allocated_duration
                                ),
                                "review_mode": "bulk",
                                "package_fingerprint": str(
                                    bulk_row.get(
                                        "Package Fingerprint", ""
                                    )
                                    or ""
                                ).strip(),
                            }
                        )

                        if bulk_outcome_type or bulk_action_types:
                            outcome_records.append(
                                {
                                    "work_package_id": package_id,
                                    "buyer_code": str(
                                        bulk_row["Buyer Code"]
                                    ),
                                    "signal": str(bulk_row["Signal"]),
                                    "material": str(bulk_row["Material"]),
                                    "supplier": str(bulk_row["Supplier"]),
                                    "po": str(bulk_row["PO"]),
                                    "outcome_type": bulk_outcome_type,
                                    "action_types": bulk_action_types,
                                    "confirmed_impact_value": 0.0,
                                    "confirmed_quantity": 0.0,
                                    "confirmed_days_moved": 0.0,
                                    "evidence_reference": (
                                        bulk_evidence.strip()
                                    ),
                                    "completed_at": None,
                                }
                            )

                    save_validations(validation_records)
                    save_pilot_outcomes(outcome_records)
                    st.session_state.pop(bulk_timer_key, None)
                    st.session_state["fast_bulk_review_enabled"] = False
                    clear_fast_database_cache()
                    st.session_state["fast_fragment_message"] = (
                        f"Saved {len(validation_records):,} packages."
                    )
                    st.rerun(scope="fragment")

    st.markdown("#### Work package")
    pending_package = st.session_state.pop("fast_next_package", None)
    available_package_ids = filtered["Work Package ID"].tolist()
    if pending_package in available_package_ids:
        st.session_state["fast_selected_package"] = pending_package
    elif st.session_state.get("fast_selected_package") not in (
        available_package_ids
    ):
        st.session_state["fast_selected_package"] = available_package_ids[0]
    selected_package = st.selectbox(
        "Work package",
        available_package_ids,
        format_func=lambda package_id: (
            filtered.loc[
                filtered["Work Package ID"].eq(package_id),
                ["Priority", "Signal", "Material", "Supplier"],
            ]
            .astype(str)
            .agg(" | ".join, axis=1)
            .iloc[0]
        ),
        key="fast_selected_package",
    )

    selected = filtered[
        filtered["Work Package ID"].eq(selected_package)
    ].iloc[0]
    package_key = (
        str(selected["Buyer Code"]).strip()
        + "|"
        + str(selected["Material-Supplier Key"]).strip()
    )
    package_rows = detail[
        detail["Python Package Key"].eq(package_key)
    ]

    summary_1, summary_2 = st.columns([1, 2])

    with summary_1:
        st.metric("Priority", f"#{int(selected['Priority'])}")
        st.metric("Signal", str(selected["Signal"]))
        selected_value = float(
            pd.to_numeric(
                pd.Series([selected["PO Value"]]),
                errors="coerce",
            ).fillna(0).iloc[0]
        )
        st.caption(f"PO value: €{selected_value:,.0f}")

    with summary_2:
        st.markdown(
            f"**{selected['Material']} — {selected.get('Description', '')}**"
        )
        st.caption(
            f"Supplier: {selected['Supplier']} · "
            f"Document: {selected.get('Document', selected.get('PO', ''))}"
        )
        st.markdown("**Recommended buyer action**")
        st.info(str(selected["Buyer Action"]))

        if bool(selected.get("Changed Since Completion", False)):
            st.warning(
                "SAP facts changed since this package was completed. "
                "VantUP has returned it for a fresh review."
            )

        risk = str(
            selected.get("Package Risk Display", "") or ""
        ).strip()
        if risk:
            st.write(risk)

        for warning_column in (
            "Mixed Signal Flag", "Data Quality Flag",
        ):
            warning = str(
                selected.get(warning_column, "") or ""
            ).strip()
            if warning:
                st.warning(warning)

    detail_columns = [
        "Python Line Role", "MRP Element", "PR/PO", "Item No", "Delivery",
        "Quantity_Num", "Exception Message Description", "Reschedule",
        "Release da", "Date", "Coverage First Shortage On",
        "Python Days to Shortage", "Python Planned Delivery Time Days",
        "Python PldOrd Available Quantity",
        "Python Effective Current Stock",
        "Python Projected Safety Stock Depletion Date",
        "Python Projected Actual Shortage Date",
        "Python Safety Stock Protection Order By Date",
        "Python Hard Shortage Prevention Order By Date",
        "Python PR Timing Result",
        "Python PR Timing Explanation",
        "Python PR Calculated Order By Date",
        "Python PR Quantity Warning",
        "Python Projected Coverage After PR Days",
        "Python Projection Confidence",
        "Python Buyer Signal", "Python Buyer Action",
        "Python Supplier Status", "Python Execution Reference", "PO Value",
    ]
    detail_columns = [
        column for column in detail_columns if column in package_rows.columns
    ]
    with st.expander("Technical SAP and MRP details"):
        safe_dataframe(
            package_rows[detail_columns],
            hide_index=True,
            height=330,
            max_rows=30,
        )

    st.markdown("#### Review")
    package_id = str(selected["Work Package ID"]).strip()
    saved = dataframe_record(
        current_actions,
        "work_package_id",
        package_id,
    )
    saved_outcome = dataframe_record(
        pilot_outcomes,
        "work_package_id",
        package_id,
    )
    review_timer_key = f"review_started_at::{package_id}"
    if st.session_state.get("active_review_package") != package_id:
        st.session_state["active_review_package"] = package_id
        st.session_state[review_timer_key] = datetime.now().isoformat(
            timespec="seconds"
        )
    review_started_at = start_review_timer(review_timer_key)

    verdict_options = BUYER_VERDICTS
    status_options = BUYER_WORKFLOW_STATUSES
    outcome_options = OUTCOME_TYPES

    saved_outcome_type = (
        saved_outcome.get("outcome_type") if saved_outcome else ""
    )
    saved_follow_up = (
        saved.get("next_follow_up_date") if saved else None
    )
    saved_action_types = parse_action_types(
        saved_outcome.get("action_types") if saved_outcome else ""
    )
    tester_name = str(
        st.session_state.get("fast_tester_name")
        or (saved.get("owner") if saved else "")
        or ""
    ).strip()
    saved_status_for_form = (
        saved.get("status") if saved else None
    )
    if bool(selected.get("Changed Since Completion", False)):
        saved_status_for_form = "In Progress"
        status_widget_key = f"mvp_status_{package_id}"
        if st.session_state.get(status_widget_key) == "Done":
            st.session_state[status_widget_key] = "In Progress"

    # Streamlit widgets outside a form trigger a full fragment rerun whenever
    # focus changes. Keeping the complete review inside one form makes the
    # interaction transactional: no rerun and no database write until Save.
    with st.form(
        f"mvp_review_form_{package_id}",
        clear_on_submit=False,
        enter_to_submit=False,
    ):
        st.caption(f"Saving as {tester_name}")
        control_1, control_2 = st.columns(2)

        with control_1:
            verdict = st.selectbox(
                "Verdict",
                verdict_options,
                index=option_index(
                    verdict_options,
                    saved.get("buyer_verdict") if saved else None,
                    "Correct",
                ),
                key=f"mvp_verdict_{package_id}",
            )

        with control_2:
            status = st.selectbox(
                "Status",
                status_options,
                index=option_index(
                    status_options,
                    saved_status_for_form,
                    "In Progress",
                ),
                key=f"mvp_status_{package_id}",
            )

        notes = st.text_area(
            "Notes",
            value=(
                str(saved.get("validation_notes") or "")
                if saved else ""
            ),
            key=f"mvp_notes_{package_id}",
        )

        follow_1, follow_2 = st.columns([1, 2])
        with follow_1:
            use_follow_up = st.checkbox(
                "Set follow-up date",
                value=bool(saved_follow_up),
                key=f"mvp_followup_enabled_{package_id}",
            )
        with follow_2:
            follow_up_candidate = st.date_input(
                "Follow-up",
                value=parse_saved_date(saved_follow_up),
                key=f"mvp_followup_{package_id}",
            )

        st.markdown("##### Result and actions")
        st.caption(
            "Choose one overall business result and every action you actually "
            "completed. Measurements are optional."
        )
        outcome_1, outcome_2 = st.columns(2)

        with outcome_1:
            outcome_type = st.selectbox(
                "Overall business outcome",
                outcome_options,
                index=option_index(
                    outcome_options,
                    saved_outcome_type,
                    "",
                ),
                key=f"mvp_outcome_{package_id}",
            )

        with outcome_2:
            action_types = st.multiselect(
                "Actions taken",
                ACTION_TYPES,
                default=saved_action_types,
                key=f"mvp_actions_{package_id}",
            )

        with st.expander("Optional measurement and evidence"):
            measure_1, measure_2, measure_3 = st.columns(3)
            with measure_1:
                confirmed_quantity = st.number_input(
                    "Quantity affected",
                    min_value=0.0,
                    value=(
                        float(saved_outcome.get("confirmed_quantity") or 0)
                        if saved_outcome else 0.0
                    ),
                    step=1.0,
                    key=f"mvp_quantity_{package_id}",
                )
            with measure_2:
                days_moved = st.number_input(
                    "Days moved",
                    min_value=0.0,
                    value=(
                        float(
                            saved_outcome.get("confirmed_days_moved") or 0
                        )
                        if saved_outcome else 0.0
                    ),
                    step=1.0,
                    key=f"mvp_days_{package_id}",
                )
            with measure_3:
                impact_value = st.number_input(
                    "Value affected €",
                    min_value=0.0,
                    value=(
                        float(
                            saved_outcome.get("confirmed_impact_value") or 0
                        )
                        if saved_outcome else 0.0
                    ),
                    step=100.0,
                    key=f"mvp_impact_{package_id}",
                )

            evidence = st.text_input(
                "SAP reference",
                value=(
                    str(saved_outcome.get("evidence_reference") or "")
                    if saved_outcome else ""
                ),
                key=f"mvp_evidence_{package_id}",
            )

        save_clicked = st.form_submit_button(
            "Save & next",
            type="primary",
        )

    follow_up = follow_up_candidate if use_follow_up else None

    if save_clicked:
        effective_status = status
        if follow_up is not None and status == "Done":
            effective_status = "Follow-up Pending"

        if status == "Done" and not outcome_type:
            st.error("Select an outcome.")
        elif status == "Follow-up Pending" and follow_up is None:
            st.error("Set a follow-up date for Follow-up Pending work.")
        else:
            review_duration_seconds = elapsed_review_seconds(
                review_started_at
            )
            record = {
                "work_package_id": package_id,
                "source_work_package_id": str(
                    selected["Source Work Package ID"]
                ),
                "buyer_code": str(selected["Buyer Code"]),
                "source_file": " | ".join(
                    st.session_state.get("fast_source_names", [])
                ),
                "priority": float(selected["Priority"]),
                "signal": str(selected["Signal"]),
                "material": str(selected["Material"]),
                "supplier": str(selected["Supplier"]),
                "po": str(selected["PO"]),
                "recommended_action": str(selected["Buyer Action"]),
                "po_value": selected_value,
                "buyer_verdict": verdict,
                "validation_notes": notes.strip(),
                "status": effective_status,
                "owner": tester_name,
                "next_follow_up_date": (
                    follow_up.isoformat() if follow_up else None
                ),
                "review_started_at": review_started_at,
                "review_duration_seconds": review_duration_seconds,
                "review_mode": "single",
                "package_fingerprint": str(
                    selected.get("Package Fingerprint", "") or ""
                ).strip(),
            }
            save_validation(record)

            if outcome_type or action_types:
                save_pilot_outcome(
                    {
                        "work_package_id": package_id,
                        "buyer_code": str(selected["Buyer Code"]),
                        "signal": str(selected["Signal"]),
                        "material": str(selected["Material"]),
                        "supplier": str(selected["Supplier"]),
                        "po": str(selected["PO"]),
                        "outcome_type": outcome_type,
                        "action_types": action_types,
                        "confirmed_impact_value": impact_value,
                        "confirmed_quantity": confirmed_quantity,
                        "confirmed_days_moved": days_moved,
                        "evidence_reference": evidence.strip(),
                        "completed_at": (
                            saved_outcome.get("completed_at")
                            if saved_outcome else None
                        ),
                    }
                )

            st.session_state.pop(review_timer_key, None)
            st.session_state.pop("active_review_package", None)
            current_position = available_package_ids.index(package_id)
            if len(available_package_ids) > 1:
                st.session_state["fast_next_package"] = (
                    available_package_ids[
                        (current_position + 1) % len(available_package_ids)
                    ]
                )
            clear_fast_database_cache()
            st.session_state["fast_fragment_message"] = (
                "Saved as Follow-up Pending."
                if effective_status != status
                else "Saved."
            )
            st.rerun(scope="fragment")

    if button_switch(
        "Show package history",
        value=False,
        key=f"show_history_{package_id}",
    ):
        history = load_action_history(package_id)
        if history.empty:
            st.caption("No saved history for this package yet.")
        else:
            safe_dataframe(
                history.head(20),
                hide_index=True,
                height=280,
                max_rows=20,
            )


def numeric_record_value(value: object) -> float:
    return float(
        pd.to_numeric(
            pd.Series([value]),
            errors="coerce",
        ).fillna(0).iloc[0]
    )


def queue_validation_record(
    row: pd.Series,
    *,
    verdict: str,
    status: str,
    notes: str,
    owner: str,
    next_follow_up: date | None,
    review_started_at: str,
    review_duration_seconds: float,
    review_mode: str,
    ignore_reason: str = "",
    ignored_at: str | None = None,
) -> dict[str, object]:
    return {
        "work_package_id": str(row["Work Package ID"]).strip(),
        "source_work_package_id": str(
            row.get("Source Work Package ID", "")
        ).strip(),
        "buyer_code": str(row.get("Buyer Code", "")).strip(),
        "source_file": " | ".join(
            st.session_state.get("fast_source_names", [])
        ),
        "priority": numeric_record_value(row.get("Priority")),
        "signal": str(row.get("Signal", "")).strip(),
        "material": str(row.get("Material", "")).strip(),
        "supplier": str(row.get("Supplier", "")).strip(),
        "po": str(row.get("PO", "")).strip(),
        "recommended_action": str(
            row.get("Buyer Action", "")
        ).strip(),
        "po_value": numeric_record_value(row.get("PO Value")),
        "buyer_verdict": verdict,
        "validation_notes": notes.strip(),
        "status": status,
        "owner": owner.strip(),
        "next_follow_up_date": (
            next_follow_up.isoformat() if next_follow_up else None
        ),
        "review_started_at": review_started_at,
        "review_duration_seconds": review_duration_seconds,
        "review_mode": review_mode,
        "package_fingerprint": str(
            row.get("Package Fingerprint", "") or ""
        ).strip(),
        "package_state_json": str(
            row.get("Package State JSON", "") or ""
        ).strip(),
        "ignore_reason": ignore_reason.strip(),
        "ignored_at": ignored_at,
    }


def stored_validation_record(
    row: pd.Series,
    *,
    status: str,
    owner: str,
    notes: str | None = None,
    next_follow_up: date | None = None,
    review_mode: str,
    package_fingerprint: str = "",
    package_state_json: str = "",
    ignore_reason: str = "",
    ignored_at: str | None = None,
) -> dict[str, object]:
    now = datetime.now().isoformat(timespec="seconds")
    return {
        "work_package_id": str(row.get("work_package_id", "")).strip(),
        "source_work_package_id": str(
            row.get("source_work_package_id", "") or ""
        ).strip(),
        "buyer_code": str(row.get("buyer_code", "")).strip(),
        "source_file": str(row.get("source_file", "") or "").strip(),
        "priority": numeric_record_value(row.get("priority")),
        "signal": str(row.get("signal", "") or "").strip(),
        "material": str(row.get("material", "") or "").strip(),
        "supplier": str(row.get("supplier", "") or "").strip(),
        "po": str(row.get("po", "") or "").strip(),
        "recommended_action": str(
            row.get("recommended_action", "") or ""
        ).strip(),
        "po_value": numeric_record_value(row.get("po_value")),
        "buyer_verdict": str(
            row.get("buyer_verdict", "Correct") or "Correct"
        ).strip(),
        "validation_notes": (
            str(notes).strip()
            if notes is not None
            else str(row.get("validation_notes", "") or "").strip()
        ),
        "status": status,
        "owner": owner.strip(),
        "next_follow_up_date": (
            next_follow_up.isoformat() if next_follow_up else None
        ),
        "review_started_at": now,
        "review_duration_seconds": 0.0,
        "review_mode": review_mode,
        "package_fingerprint": (
            package_fingerprint.strip()
            or str(row.get("package_fingerprint", "") or "").strip()
        ),
        "package_state_json": (
            package_state_json.strip()
            or str(row.get("package_state_json", "") or "").strip()
        ),
        "ignore_reason": ignore_reason.strip(),
        "ignored_at": ignored_at,
    }


def add_plain_language_columns(queue: pd.DataFrame) -> pd.DataFrame:
    result = queue.copy()
    result["Problem"] = result["Signal"].map(simple_signal_label)
    result["Why it matters"] = result["Signal"].map(simple_why_text)
    result["What to do"] = result.apply(
        lambda row: simple_action_text(
            row.get("Signal"),
            row.get("Buyer Action"),
        ),
        axis=1,
    )
    result["Progress"] = result.get(
        "Queue Status",
        pd.Series("", index=result.index),
    ).map(simple_status_label)
    return result


def current_action_view(
    actions: pd.DataFrame,
    selected_buyers: list[str],
) -> pd.DataFrame:
    if actions.empty:
        return actions.copy()
    return actions[
        actions["buyer_code"].astype(str).isin(selected_buyers)
    ].copy()


def business_case_outcomes(
    outcomes: pd.DataFrame,
    current_actions: pd.DataFrame,
) -> pd.DataFrame:
    """Exclude ignored routing decisions from live impact measurements."""
    if outcomes.empty or current_actions.empty:
        return outcomes.copy()

    ignored_package_ids = set(
        current_actions.loc[
            current_actions["status"].fillna("").eq("Ignored"),
            "work_package_id",
        ].astype(str)
    )
    return outcomes[
        ~outcomes["work_package_id"]
        .astype(str)
        .isin(ignored_package_ids)
    ].copy()


def plain_action_table(actions: pd.DataFrame) -> pd.DataFrame:
    if actions.empty:
        return actions.copy()
    view = actions.copy()
    view["Problem"] = view["signal"].map(simple_signal_label)
    view["Progress"] = view["status"].map(simple_status_label)
    return view.rename(
        columns={
            "buyer_code": "Buyer",
            "material": "Material",
            "supplier": "Supplier",
            "po": "PO / request",
            "owner": "Saved by",
            "next_follow_up_date": "Check again on",
            "validation_notes": "Notes",
            "ignore_reason": "Reason",
            "updated_at": "Last updated",
        }
    )


def render_v82_waiting_area(
    follow_up_actions: pd.DataFrame,
    pilot_outcomes: pd.DataFrame,
    current_package_fingerprints: dict[str, str],
    current_package_states: dict[str, str],
    tester_name: str,
) -> None:
    st.markdown("#### Waiting")
    st.caption(
        "These items come back on the date you chose—even if SAP changes."
    )
    if follow_up_actions.empty:
        st.success("Nothing is waiting for a follow-up.")
        return

    follow_view = plain_action_table(follow_up_actions)
    columns = [
        "Follow-Up State", "Check again on", "Buyer", "Problem",
        "Material", "Supplier", "PO / request", "Progress", "Notes",
    ]
    columns = [column for column in columns if column in follow_view.columns]
    safe_dataframe(
        follow_view[columns],
        hide_index=True,
        height=360,
        max_rows=100,
    )

    package_id = st.selectbox(
        "Choose an item",
        follow_up_actions["work_package_id"].tolist(),
        format_func=lambda value: (
            follow_up_actions.loc[
                follow_up_actions["work_package_id"].eq(value),
                ["next_follow_up_date", "material", "supplier"],
            ]
            .astype(str)
            .agg(" | ".join, axis=1)
            .iloc[0]
        ),
        key="v82_waiting_package",
    )
    record = follow_up_actions[
        follow_up_actions["work_package_id"].eq(package_id)
    ].iloc[0]
    saved_outcome = dataframe_record(
        pilot_outcomes,
        "work_package_id",
        package_id,
    )

    with st.form(
        f"v82_waiting_form_{package_id}",
        clear_on_submit=False,
        enter_to_submit=False,
    ):
        status_col, date_col = st.columns(2)
        with status_col:
            status = st.selectbox(
                "What happens next?",
                BUYER_WORKFLOW_STATUSES,
                index=option_index(
                    BUYER_WORKFLOW_STATUSES,
                    record.get("status"),
                    "Follow-up Pending",
                ),
                format_func=simple_status_label,
                key=f"v82_waiting_status_{package_id}",
            )
        with date_col:
            keep_waiting = st.checkbox(
                "Check again later",
                value=True,
                key=f"v82_waiting_keep_{package_id}",
            )
            next_date = st.date_input(
                "Check again on",
                value=parse_saved_date(record.get("next_follow_up_date")),
                key=f"v82_waiting_date_{package_id}",
            )

        notes = st.text_area(
            "What happened?",
            value=str(record.get("validation_notes") or ""),
            key=f"v82_waiting_notes_{package_id}",
        )
        result_col, action_col = st.columns(2)
        with result_col:
            outcome = st.selectbox(
                "Result",
                OUTCOME_TYPES,
                index=option_index(
                    OUTCOME_TYPES,
                    (
                        saved_outcome.get("outcome_type")
                        if saved_outcome else ""
                    ),
                    "",
                ),
                format_func=lambda value: SIMPLE_OUTCOME_LABELS.get(
                    value, value
                ),
                key=f"v82_waiting_outcome_{package_id}",
            )
        with action_col:
            actions = st.multiselect(
                "What did you do?",
                ACTION_TYPES,
                default=parse_action_types(
                    saved_outcome.get("action_types")
                    if saved_outcome else ""
                ),
                format_func=lambda value: SIMPLE_ACTION_LABELS.get(
                    value, value
                ),
                key=f"v82_waiting_actions_{package_id}",
            )

        with st.expander("Add numbers or an SAP reference (optional)"):
            measure_1, measure_2, measure_3 = st.columns(3)
            with measure_1:
                quantity = st.number_input(
                    "Quantity",
                    min_value=0.0,
                    value=float(
                        saved_outcome.get("confirmed_quantity", 0) or 0
                    ) if saved_outcome else 0.0,
                    step=1.0,
                    key=f"v82_waiting_quantity_{package_id}",
                )
            with measure_2:
                days_moved = st.number_input(
                    "Days moved",
                    min_value=0.0,
                    value=float(
                        saved_outcome.get("confirmed_days_moved", 0) or 0
                    ) if saved_outcome else 0.0,
                    step=1.0,
                    key=f"v82_waiting_days_{package_id}",
                )
            with measure_3:
                impact_value = st.number_input(
                    "Value €",
                    min_value=0.0,
                    value=float(
                        saved_outcome.get("confirmed_impact_value", 0) or 0
                    ) if saved_outcome else 0.0,
                    step=100.0,
                    key=f"v82_waiting_value_{package_id}",
                )
            evidence = st.text_input(
                "SAP reference",
                value=str(
                    saved_outcome.get("evidence_reference", "") or ""
                ) if saved_outcome else "",
                key=f"v82_waiting_evidence_{package_id}",
            )

        save_clicked = st.form_submit_button(
            "Save & next",
            type="primary",
        )

    if not save_clicked:
        return

    follow_up = next_date if keep_waiting else None
    effective_status = status
    if follow_up is not None and status == "Done":
        effective_status = "Follow-up Pending"

    if status == "Done" and not outcome:
        st.error("Choose a result before marking this Done.")
        return
    if status == "Follow-up Pending" and follow_up is None:
        st.error("Choose a date to check again.")
        return

    save_validation(
        stored_validation_record(
            record,
            status=effective_status,
            owner=tester_name,
            notes=notes,
            next_follow_up=follow_up,
            review_mode="follow-up",
            package_fingerprint=current_package_fingerprints.get(
                package_id, ""
            ),
            package_state_json=current_package_states.get(
                package_id, ""
            ),
        )
    )
    if outcome or actions:
        save_pilot_outcome(
            {
                "work_package_id": package_id,
                "buyer_code": str(record.get("buyer_code", "")),
                "signal": str(record.get("signal", "")),
                "material": str(record.get("material", "")),
                "supplier": str(record.get("supplier", "")),
                "po": str(record.get("po", "")),
                "outcome_type": outcome,
                "action_types": actions,
                "confirmed_impact_value": impact_value,
                "confirmed_quantity": quantity,
                "confirmed_days_moved": days_moved,
                "evidence_reference": evidence.strip(),
                "completed_at": (
                    saved_outcome.get("completed_at")
                    if saved_outcome else None
                ),
            }
        )
    clear_fast_database_cache()
    st.session_state["fast_fragment_message"] = "Saved."
    st.rerun(scope="fragment")


def render_v82_done_area(done_actions: pd.DataFrame) -> None:
    st.markdown("#### Done")
    st.caption(
        "Finished work stays here. VantUP only brings it back when the SAP "
        "facts materially change."
    )
    if done_actions.empty:
        st.caption("Nothing has been marked Done for these buyer codes.")
        return
    view = plain_action_table(
        done_actions.sort_values("updated_at", ascending=False)
    )
    columns = [
        "Last updated", "Buyer", "Problem", "Material", "Supplier",
        "PO / request", "Saved by", "Notes",
    ]
    columns = [column for column in columns if column in view.columns]
    safe_dataframe(
        view[columns],
        hide_index=True,
        height=460,
        max_rows=200,
    )


def render_v82_ignored_area(
    ignored_actions: pd.DataFrame,
    current_package_fingerprints: dict[str, str],
    current_queue_ids: set[str],
    tester_name: str,
) -> None:
    st.markdown("#### Ignored")
    st.caption(
        "Ignored items stay out of Now until you restore them. A corrected "
        "SAP buyer code creates a new item for the correct buyer."
    )
    if ignored_actions.empty:
        st.caption("Nothing is ignored for these buyer codes.")
        return

    ignored = ignored_actions.sort_values(
        "ignored_at",
        ascending=False,
        na_position="last",
    ).copy()
    view = plain_action_table(ignored)
    view["In current SAP queue"] = ignored["work_package_id"].astype(
        str
    ).isin(current_queue_ids).map({True: "Yes", False: "No"})
    columns = [
        "Last updated", "Buyer", "Reason", "Problem", "Material",
        "Supplier", "PO / request", "Saved by", "In current SAP queue",
        "Notes",
    ]
    columns = [column for column in columns if column in view.columns]
    safe_dataframe(
        view[columns],
        hide_index=True,
        height=460,
        max_rows=200,
    )

    package_id = st.selectbox(
        "Restore an item",
        ignored["work_package_id"].tolist(),
        format_func=lambda value: (
            ignored.loc[
                ignored["work_package_id"].eq(value),
                ["material", "supplier", "ignore_reason"],
            ]
            .astype(str)
            .agg(" | ".join, axis=1)
            .iloc[0]
        ),
        key="v82_restore_package",
    )
    if not st.button(
        "Restore to Now",
        type="primary",
        key="v82_restore_button",
    ):
        return

    record = ignored[
        ignored["work_package_id"].eq(package_id)
    ].iloc[0]
    save_validation(
        stored_validation_record(
            record,
            status="In Progress",
            owner=tester_name,
            review_mode="restore",
            package_fingerprint=current_package_fingerprints.get(
                package_id, ""
            ),
        )
    )
    clear_fast_database_cache()
    st.session_state["fast_fragment_message"] = (
        "Restored to Now."
        if package_id in current_queue_ids
        else "Restored. It will appear when SAP shows an active issue."
    )
    st.rerun(scope="fragment")


def render_v82_bulk_review(
    filtered: pd.DataFrame,
    tester_name: str,
) -> None:
    with st.expander("Work on several items together"):
        st.caption(
            "Use this only when the same answer applies to every selected item."
        )

        bulk_enabled = button_switch(
            "Show the bulk form",
            value=False,
            key="v82_bulk_enabled",
        )
        if not bulk_enabled:
            return

        timer_key = "review_started_at::v82_bulk"
        review_started_at = start_review_timer(timer_key)

        def package_label(package_id: str) -> str:
            matches = filtered[
                filtered["Work Package ID"].eq(package_id)
            ]
            if matches.empty:
                return package_id
            row = matches.iloc[0]
            return (
                f"#{int(row['Priority'])} | {row['Problem']} | "
                f"{row['Material']} | {row['Supplier']}"
            )

        with st.form(
            "v82_bulk_form",
            clear_on_submit=False,
            enter_to_submit=False,
        ):
            package_ids = st.multiselect(
                "Choose items",
                filtered["Work Package ID"].tolist(),
                format_func=package_label,
                key="v82_bulk_packages",
            )
            review_1, review_2 = st.columns(2)
            with review_1:
                verdict = st.selectbox(
                    "Was VantUP right?",
                    BUYER_VERDICTS,
                    format_func=lambda value: {
                        "Correct": "Yes",
                        "Partly correct": "Partly",
                        "Wrong": "No",
                    }.get(value, value),
                    key="v82_bulk_verdict",
                )
            with review_2:
                status = st.selectbox(
                    "What happens next?",
                    BUYER_WORKFLOW_STATUSES,
                    format_func=simple_status_label,
                    key="v82_bulk_status",
                )

            notes = st.text_area(
                "What happened?",
                key="v82_bulk_notes",
            )
            wait_1, wait_2 = st.columns([1, 2])
            with wait_1:
                use_follow_up = st.checkbox(
                    "Check again later",
                    key="v82_bulk_follow_enabled",
                )
            with wait_2:
                follow_up_candidate = st.date_input(
                    "Check again on",
                    value=date.today(),
                    key="v82_bulk_follow_date",
                )

            result_1, result_2 = st.columns(2)
            with result_1:
                outcome = st.selectbox(
                    "Result",
                    OUTCOME_TYPES,
                    format_func=lambda value: SIMPLE_OUTCOME_LABELS.get(
                        value, value
                    ),
                    key="v82_bulk_outcome",
                )
            with result_2:
                actions = st.multiselect(
                    "What did you do?",
                    ACTION_TYPES,
                    format_func=lambda value: SIMPLE_ACTION_LABELS.get(
                        value, value
                    ),
                    key="v82_bulk_actions",
                )

            with st.expander("Ignore the selected items"):
                st.caption(
                    "Ignoring confirms that VantUP is right, but these items "
                    "do not need your work."
                )
                ignore_reason = st.selectbox(
                    "Why ignore them?",
                    IGNORE_REASONS,
                    key="v82_bulk_ignore_reason",
                )
                buyer_informed = st.checkbox(
                    "If the buyer code is wrong, I informed the responsible buyer.",
                    key="v82_bulk_buyer_informed",
                )

            button_1, button_2 = st.columns(2)
            with button_1:
                save_clicked = st.form_submit_button(
                    "Save selected items",
                    type="primary",
                )
            with button_2:
                ignore_clicked = st.form_submit_button(
                    "Ignore selected items",
                )

        if not save_clicked and not ignore_clicked:
            return
        if not package_ids:
            st.error("Choose at least one item.")
            return

        selected_rows = filtered[
            filtered["Work Package ID"].isin(package_ids)
        ].copy()
        total_duration = elapsed_review_seconds(review_started_at)
        duration_each = total_duration / max(len(selected_rows), 1)

        if ignore_clicked:
            if verdict != "Correct":
                st.error(
                    "You can only ignore items when VantUP is right. "
                    "Choose No when VantUP made the wrong judgement."
                )
                return
            if not ignore_reason:
                st.error("Choose why these items should be ignored.")
                return
            if ignore_reason == "Wrong buyer code" and not buyer_informed:
                st.error(
                    "Inform the responsible buyer so the buyer code can be "
                    "corrected in SAP, then confirm the checkbox."
                )
                return
            ignored_at = datetime.now().isoformat(timespec="seconds")
            records = [
                queue_validation_record(
                    row,
                    verdict="Correct",
                    status="Ignored",
                    notes=notes,
                    owner=tester_name,
                    next_follow_up=None,
                    review_started_at=review_started_at,
                    review_duration_seconds=duration_each,
                    review_mode="bulk-ignore",
                    ignore_reason=ignore_reason,
                    ignored_at=ignored_at,
                )
                for _, row in selected_rows.iterrows()
            ]
            save_validations(records)
            message = f"Ignored {len(records):,} items."
        else:
            follow_up = follow_up_candidate if use_follow_up else None
            effective_status = status
            if follow_up is not None and status == "Done":
                effective_status = "Follow-up Pending"
            if status == "Done" and not outcome:
                st.error("Choose a result before marking these Done.")
                return
            if status == "Follow-up Pending" and follow_up is None:
                st.error("Choose a date to check again.")
                return
            records = [
                queue_validation_record(
                    row,
                    verdict=verdict,
                    status=effective_status,
                    notes=notes,
                    owner=tester_name,
                    next_follow_up=follow_up,
                    review_started_at=review_started_at,
                    review_duration_seconds=duration_each,
                    review_mode="bulk",
                )
                for _, row in selected_rows.iterrows()
            ]
            save_validations(records)
            if outcome or actions:
                save_pilot_outcomes(
                    [
                        {
                            "work_package_id": str(
                                row["Work Package ID"]
                            ),
                            "buyer_code": str(row["Buyer Code"]),
                            "signal": str(row["Signal"]),
                            "material": str(row["Material"]),
                            "supplier": str(row["Supplier"]),
                            "po": str(row["PO"]),
                            "outcome_type": outcome,
                            "action_types": actions,
                            "confirmed_impact_value": 0.0,
                            "confirmed_quantity": 0.0,
                            "confirmed_days_moved": 0.0,
                            "evidence_reference": "",
                            "completed_at": None,
                        }
                        for _, row in selected_rows.iterrows()
                    ]
                )
            message = f"Saved {len(records):,} items."

        st.session_state.pop(timer_key, None)
        st.session_state["v82_bulk_enabled"] = False
        clear_fast_database_cache()
        st.session_state["fast_fragment_message"] = message
        st.rerun(scope="fragment")


def render_v82_now_area(
    filtered: pd.DataFrame,
    detail: pd.DataFrame,
    current_actions: pd.DataFrame,
    pilot_outcomes: pd.DataFrame,
    tester_name: str,
    show_buyer_column: bool,
) -> None:
    st.markdown("#### Now")
    if filtered.empty:
        st.success("Everything that needs attention is clear.")
        st.caption("Waiting work will return on the date you chose.")
        return

    rows_per_page = 20
    pages = max(1, (len(filtered) + rows_per_page - 1) // rows_per_page)
    if st.session_state.get("v82_queue_page", 1) > pages:
        st.session_state["v82_queue_page"] = 1
    available_ids = [
        str(value)
        for value in filtered["Work Package ID"].tolist()
    ]
    pending_package = st.session_state.pop("v82_next_package", None)
    if pending_package in available_ids:
        st.session_state["v82_selected_package"] = pending_package
    elif st.session_state.get("v82_selected_package") not in available_ids:
        st.session_state["v82_selected_package"] = available_ids[0]

    page = st.selectbox(
        "Page",
        list(range(1, pages + 1)),
        key="v82_queue_page",
    )
    start = (page - 1) * rows_per_page
    page_df = filtered.iloc[start:start + rows_per_page]
    queue_columns = [
        "Priority", "Problem", "Material", "Description", "Supplier",
        "Document", "What to do", "Progress",
    ]
    if show_buyer_column:
        queue_columns.insert(1, "Buyer Code")
    queue_columns = [
        column for column in queue_columns if column in page_df.columns
    ]
    display = page_df[queue_columns].rename(
        columns={
            "Buyer Code": "Buyer",
            "Document": "PO / request",
        }
    ).reset_index(drop=True)
    page_package_ids = tuple(
        str(value)
        for value in page_df["Work Package ID"].tolist()
    )
    table_identity = hashlib.sha256(
        "|".join(page_package_ids).encode("utf-8")
    ).hexdigest()[:16]
    table_key = f"v84_now_table_{table_identity}"

    if dataframe_row_selection_supported():
        st.caption("Tap any row to open that item.")

        def open_selected_now_row() -> None:
            selected_id = selected_package_from_table_rows(
                page_package_ids,
                dataframe_selection_rows(
                    st.session_state.get(table_key)
                ),
            )
            if selected_id:
                st.session_state["v82_selected_package"] = selected_id
                st.session_state["v84_opened_from_now"] = selected_id

        st.dataframe(
            display,
            hide_index=True,
            height=460,
            use_container_width=True,
            key=table_key,
            on_select=open_selected_now_row,
            selection_mode="single-row",
        )
    else:
        safe_dataframe(
            display,
            hide_index=True,
            height=460,
            max_rows=20,
        )
        fallback_package = st.selectbox(
            "Open from this page",
            page_package_ids,
            format_func=lambda value: (
                filtered.loc[
                    filtered["Work Package ID"].eq(value),
                    ["Priority", "Problem", "Material"],
                ]
                .astype(str)
                .agg(" | ".join, axis=1)
                .iloc[0]
            ),
            key=f"v84_now_fallback_{table_identity}",
        )
        if st.button(
            "Open selected item",
            key=f"v84_now_open_{table_identity}",
        ):
            st.session_state["v82_selected_package"] = fallback_package
            st.session_state["v84_opened_from_now"] = fallback_package
            st.rerun(scope="fragment")

    opened_from_now = st.session_state.pop(
        "v84_opened_from_now",
        None,
    )
    if opened_from_now in available_ids:
        opened_row = filtered[
            filtered["Work Package ID"].eq(opened_from_now)
        ].iloc[0]
        st.caption(
            "Opened from Now: "
            f"{opened_row['Material']} — {opened_row['Problem']}"
        )

    render_v82_bulk_review(filtered, tester_name)

    st.markdown("#### Work on an item")
    package_id = st.selectbox(
        "Choose an item",
        available_ids,
        format_func=lambda value: (
            filtered.loc[
                filtered["Work Package ID"].eq(value),
                ["Priority", "Problem", "Material", "Supplier"],
            ]
            .astype(str)
            .agg(" | ".join, axis=1)
            .iloc[0]
        ),
        key="v82_selected_package",
    )
    selected = filtered[
        filtered["Work Package ID"].eq(package_id)
    ].iloc[0]
    package_key = (
        str(selected["Buyer Code"]).strip()
        + "|"
        + str(selected["Material-Supplier Key"]).strip()
    )
    package_rows = detail[
        detail["Python Package Key"].eq(package_key)
    ]

    summary_1, summary_2 = st.columns([1, 3])
    with summary_1:
        st.metric("Priority", f"#{int(selected['Priority'])}")
        st.metric("Buyer", str(selected["Buyer Code"]))
        selected_value = numeric_record_value(selected.get("PO Value"))
        if selected_value:
            st.caption(f"Value: €{selected_value:,.0f}")
    with summary_2:
        st.markdown(f"### {selected['Problem']}")
        st.markdown(
            f"**{selected['Material']} — "
            f"{selected.get('Description', '')}**"
        )
        st.caption(
            f"Supplier: {selected['Supplier']} · "
            f"PO / request: {selected.get('Document', selected.get('PO', ''))}"
        )
        st.markdown("**Why this matters**")
        st.info(str(selected["Why it matters"]))
        st.markdown("**What to do**")
        st.success(str(selected["What to do"]))

        timing = str(selected.get("Package Risk Display", "") or "").strip()
        if timing:
            st.caption(timing)
        if bool(selected.get("Changed Since Completion", False)):
            change_summary = str(
                selected.get("Changed Since Completion Summary") or ""
            ).strip()
            st.warning(
                change_summary
                or (
                    "This item changed after it was marked Done. Detailed "
                    "change information is unavailable."
                )
            )
            change_details = str(
                selected.get("Changed Since Completion Details") or ""
            ).strip()
            if change_details:
                with st.expander("Show all changes"):
                    for change in change_details.splitlines():
                        if change.strip():
                            st.markdown(f"- {change.strip()}")
        for warning_column in ("Mixed Signal Flag", "Data Quality Flag"):
            warning = str(selected.get(warning_column, "") or "").strip()
            if warning:
                st.warning(warning)
        if str(selected.get("Signal") or "") in {
            "PR Timing Appears Late",
            "Review PR Timing",
            "Check PR Reality",
        }:
            sap_pr_date = pd.to_datetime(
                selected.get("Release da"),
                errors="coerce",
            )
            order_by_date = pd.to_datetime(
                selected.get("Python PR Calculated Order By Date"),
                errors="coerce",
            )
            lead_time = pd.to_numeric(
                pd.Series([selected.get("Lead Time")]),
                errors="coerce",
            ).iloc[0]
            pr_quantity = pd.to_numeric(
                pd.Series([selected.get("Quantity_Num")]),
                errors="coerce",
            ).iloc[0]
            no_depletion_within_horizon = (
                str(
                    selected.get(
                        "Python Safety Stock Depletion Status"
                    )
                    or ""
                ).strip() == "not_found_within_horizon"
                and str(
                    selected.get("Python Actual Shortage Status") or ""
                ).strip() == "not_found_within_horizon"
            )
            fact_parts = [
                (
                    "SAP says create: "
                    + (
                        pd.Timestamp(sap_pr_date).date().isoformat()
                        if pd.notna(sap_pr_date)
                        else "date missing"
                    )
                ),
                (
                    f"Quantity: {pr_quantity:,.0f}"
                    if pd.notna(pr_quantity)
                    else "Quantity: missing"
                ),
                (
                    f"Lead time: {lead_time:,.0f} days"
                    if pd.notna(lead_time)
                    else "Lead time: missing"
                ),
                (
                    (
                        "VantUP: no safety-stock depletion or physical "
                        "shortage found within the planning horizon"
                    )
                    if no_depletion_within_horizon
                    else (
                        "VantUP order-by: "
                        + (
                            pd.Timestamp(order_by_date).date().isoformat()
                            if pd.notna(order_by_date)
                            else "not safe to calculate"
                        )
                    )
                ),
            ]
            st.caption(" · ".join(fact_parts))
            quantity_warning = str(
                selected.get("Python PR Quantity Warning") or ""
            ).strip()
            if quantity_warning:
                st.warning(quantity_warning)

    detail_columns = [
        "Python Line Role", "MRP Element", "PR/PO", "Item No", "Delivery",
        "Quantity_Num", "Exception Message Description", "Reschedule",
        "Release da", "Date", "Coverage First Shortage On",
        "Python Days to Shortage", "Python Planned Delivery Time Days",
        "Python PldOrd Available Quantity",
        "Python Effective Current Stock",
        "Python Projected Safety Stock Depletion Date",
        "Python Projected Actual Shortage Date",
        "Python Safety Stock Depletion Status",
        "Python Actual Shortage Status",
        "Python Projection Horizon End",
        "Python Safety Stock Protection Order By Date",
        "Python Hard Shortage Prevention Order By Date",
        "Python PR Timing Result",
        "Python PR Timing Explanation",
        "Python PR Calculated Order By Date",
        "Python PR Quantity Warning",
        "Python Projected Coverage After PR Days",
        "Python Projection Confidence",
        "Python Buyer Signal", "Python Buyer Action",
        "Python Supplier Status", "Python Execution Reference", "PO Value",
    ]
    detail_columns = [
        column for column in detail_columns if column in package_rows.columns
    ]
    with st.expander("Show SAP details"):
        safe_dataframe(
            package_rows[detail_columns],
            hide_index=True,
            height=330,
            max_rows=30,
        )

    saved = dataframe_record(
        current_actions,
        "work_package_id",
        package_id,
    )
    saved_outcome = dataframe_record(
        pilot_outcomes,
        "work_package_id",
        package_id,
    )
    timer_key = f"review_started_at::v82::{package_id}"
    if st.session_state.get("v82_active_package") != package_id:
        st.session_state["v82_active_package"] = package_id
        st.session_state[timer_key] = datetime.now().isoformat(
            timespec="seconds"
        )
    review_started_at = start_review_timer(timer_key)

    saved_status = saved.get("status") if saved else None
    if bool(selected.get("Changed Since Completion", False)):
        saved_status = "In Progress"
        status_key = f"v82_status_{package_id}"
        if st.session_state.get(status_key) == "Done":
            st.session_state[status_key] = "In Progress"

    with st.form(
        f"v82_review_form_{package_id}",
        clear_on_submit=False,
        enter_to_submit=False,
    ):
        st.caption(f"Saving as {tester_name}")
        answer_1, answer_2 = st.columns(2)
        with answer_1:
            verdict = st.selectbox(
                "Was VantUP right?",
                BUYER_VERDICTS,
                index=option_index(
                    BUYER_VERDICTS,
                    saved.get("buyer_verdict") if saved else None,
                    "Correct",
                ),
                format_func=lambda value: {
                    "Correct": "Yes",
                    "Partly correct": "Partly",
                    "Wrong": "No",
                }.get(value, value),
                key=f"v82_verdict_{package_id}",
            )
        with answer_2:
            status = st.selectbox(
                "What happens next?",
                BUYER_WORKFLOW_STATUSES,
                index=option_index(
                    BUYER_WORKFLOW_STATUSES,
                    saved_status,
                    "In Progress",
                ),
                format_func=simple_status_label,
                key=f"v82_status_{package_id}",
            )

        notes = st.text_area(
            "What happened?",
            value=str(saved.get("validation_notes") or "") if saved else "",
            key=f"v82_notes_{package_id}",
        )
        follow_1, follow_2 = st.columns([1, 2])
        saved_follow_up = saved.get("next_follow_up_date") if saved else None
        with follow_1:
            use_follow_up = st.checkbox(
                "Check again later",
                value=bool(saved_follow_up),
                key=f"v82_follow_enabled_{package_id}",
            )
        with follow_2:
            follow_up_candidate = st.date_input(
                "Check again on",
                value=parse_saved_date(saved_follow_up),
                key=f"v82_follow_date_{package_id}",
            )

        result_1, result_2 = st.columns(2)
        with result_1:
            outcome = st.selectbox(
                "Result",
                OUTCOME_TYPES,
                index=option_index(
                    OUTCOME_TYPES,
                    saved_outcome.get("outcome_type")
                    if saved_outcome else "",
                    "",
                ),
                format_func=lambda value: SIMPLE_OUTCOME_LABELS.get(
                    value, value
                ),
                key=f"v82_outcome_{package_id}",
            )
        with result_2:
            actions = st.multiselect(
                "What did you do?",
                ACTION_TYPES,
                default=parse_action_types(
                    saved_outcome.get("action_types")
                    if saved_outcome else ""
                ),
                format_func=lambda value: SIMPLE_ACTION_LABELS.get(
                    value, value
                ),
                key=f"v82_actions_{package_id}",
            )

        with st.expander("Add numbers or an SAP reference (optional)"):
            measure_1, measure_2, measure_3 = st.columns(3)
            with measure_1:
                quantity = st.number_input(
                    "Quantity",
                    min_value=0.0,
                    value=float(
                        saved_outcome.get("confirmed_quantity", 0) or 0
                    ) if saved_outcome else 0.0,
                    step=1.0,
                    key=f"v82_quantity_{package_id}",
                )
            with measure_2:
                days_moved = st.number_input(
                    "Days moved",
                    min_value=0.0,
                    value=float(
                        saved_outcome.get("confirmed_days_moved", 0) or 0
                    ) if saved_outcome else 0.0,
                    step=1.0,
                    key=f"v82_days_{package_id}",
                )
            with measure_3:
                impact_value = st.number_input(
                    "Value €",
                    min_value=0.0,
                    value=float(
                        saved_outcome.get("confirmed_impact_value", 0) or 0
                    ) if saved_outcome else 0.0,
                    step=100.0,
                    key=f"v82_value_{package_id}",
                )
            evidence = st.text_input(
                "SAP reference",
                value=str(
                    saved_outcome.get("evidence_reference", "") or ""
                ) if saved_outcome else "",
                key=f"v82_evidence_{package_id}",
            )

        with st.expander("Ignore this item"):
            st.caption(
                "Use Ignore only when VantUP is right, but this item does "
                "not need your work."
            )
            ignore_reason = st.selectbox(
                "Why ignore it?",
                IGNORE_REASONS,
                key=f"v82_ignore_reason_{package_id}",
            )
            buyer_informed = st.checkbox(
                "If the buyer code is wrong, I informed the responsible buyer.",
                key=f"v82_buyer_informed_{package_id}",
            )

        button_1, button_2 = st.columns(2)
        with button_1:
            save_clicked = st.form_submit_button(
                "Save & next",
                type="primary",
            )
        with button_2:
            ignore_clicked = st.form_submit_button("Ignore & next")

    if not save_clicked and not ignore_clicked:
        if button_switch(
            "Show history",
            value=False,
            key=f"v82_history_{package_id}",
        ):
            history = load_action_history(package_id)
            if history.empty:
                st.caption("No saved history yet.")
            else:
                safe_dataframe(
                    history.head(20),
                    hide_index=True,
                    height=280,
                    max_rows=20,
                )
        return

    review_duration = elapsed_review_seconds(review_started_at)
    if ignore_clicked:
        if verdict != "Correct":
            st.error(
                "You can only ignore this when VantUP is right. Choose No "
                "when VantUP made the wrong judgement."
            )
            return
        if not ignore_reason:
            st.error("Choose why this item should be ignored.")
            return
        if ignore_reason == "Wrong buyer code" and not buyer_informed:
            st.error(
                "Inform the responsible buyer so the buyer code can be "
                "corrected in SAP, then confirm the checkbox."
            )
            return
        save_validation(
            queue_validation_record(
                selected,
                verdict="Correct",
                status="Ignored",
                notes=notes,
                owner=tester_name,
                next_follow_up=None,
                review_started_at=review_started_at,
                review_duration_seconds=review_duration,
                review_mode="ignore",
                ignore_reason=ignore_reason,
                ignored_at=datetime.now().isoformat(timespec="seconds"),
            )
        )
        message = "Moved to Ignored."
    else:
        follow_up = follow_up_candidate if use_follow_up else None
        effective_status = status
        if follow_up is not None and status == "Done":
            effective_status = "Follow-up Pending"
        if status == "Done" and not outcome:
            st.error("Choose a result before marking this Done.")
            return
        if status == "Follow-up Pending" and follow_up is None:
            st.error("Choose a date to check again.")
            return
        save_validation(
            queue_validation_record(
                selected,
                verdict=verdict,
                status=effective_status,
                notes=notes,
                owner=tester_name,
                next_follow_up=follow_up,
                review_started_at=review_started_at,
                review_duration_seconds=review_duration,
                review_mode="single",
            )
        )
        if outcome or actions:
            save_pilot_outcome(
                {
                    "work_package_id": package_id,
                    "buyer_code": str(selected["Buyer Code"]),
                    "signal": str(selected["Signal"]),
                    "material": str(selected["Material"]),
                    "supplier": str(selected["Supplier"]),
                    "po": str(selected["PO"]),
                    "outcome_type": outcome,
                    "action_types": actions,
                    "confirmed_impact_value": impact_value,
                    "confirmed_quantity": quantity,
                    "confirmed_days_moved": days_moved,
                    "evidence_reference": evidence.strip(),
                    "completed_at": (
                        saved_outcome.get("completed_at")
                        if saved_outcome else None
                    ),
                }
            )
        message = (
            "Saved as Waiting."
            if effective_status == "Follow-up Pending"
            else "Saved."
        )

    st.session_state.pop(timer_key, None)
    st.session_state.pop("v82_active_package", None)
    current_position = available_ids.index(package_id)
    if len(available_ids) > 1:
        st.session_state["v82_next_package"] = available_ids[
            (current_position + 1) % len(available_ids)
        ]
    clear_fast_database_cache()
    st.session_state["fast_fragment_message"] = message
    st.rerun(scope="fragment")


@st.fragment
def render_fast_operations_fragment_v82() -> None:
    queue = st.session_state["fast_live_queue"].copy()
    detail = st.session_state["fast_package_detail"].copy()

    if (
        "Package Fingerprint" not in queue.columns
        or queue["Package Fingerprint"]
        .fillna("")
        .astype(str)
        .str.strip()
        .eq("")
        .all()
    ):
        fingerprints = build_package_fingerprints(detail)
        queue["Package Fingerprint"] = queue["Work Package ID"].map(
            fingerprints
        ).fillna("")
        if "Python Package Key" in detail.columns:
            detail["Python Package Fingerprint"] = detail[
                "Python Package Key"
            ].map(fingerprints).fillna("")
        st.session_state["fast_live_queue"] = queue
        st.session_state["fast_package_detail"] = detail

    if (
        "Package State JSON" not in queue.columns
        or queue["Package State JSON"]
        .fillna("")
        .astype(str)
        .str.strip()
        .eq("")
        .all()
    ):
        queue["Package State JSON"] = queue.apply(
            package_state_json,
            axis=1,
        )
        st.session_state["fast_live_queue"] = queue

    if not st.session_state.get("fast_done_baseline_checked", False):
        if baseline_existing_done_package_fingerprints(queue):
            clear_fast_database_cache()
        st.session_state["fast_done_baseline_checked"] = True

    if "fast_fragment_message" in st.session_state:
        st.success(st.session_state.pop("fast_fragment_message"))

    current_actions = fast_current_actions()
    pilot_outcomes = fast_pilot_outcomes()
    validation_columns = [
        "work_package_id", "buyer_verdict", "status", "owner",
        "validation_notes", "next_follow_up_date", "updated_at",
        "package_fingerprint", "package_state_json",
        "ignore_reason", "ignored_at",
    ]
    if (
        not current_actions.empty
        and not set(validation_columns).issubset(current_actions.columns)
    ):
        clear_fast_database_cache()
        current_actions = fast_current_actions()
        pilot_outcomes = fast_pilot_outcomes()
    if current_actions.empty:
        live_queue = queue.copy()
        for column in (
            "App Verdict", "App Status", "App Owner", "App Notes",
            "App Follow-Up", "App Last Updated",
            "App Package Fingerprint", "App Package State JSON",
            "App Ignore Reason", "App Ignored At",
        ):
            live_queue[column] = ""
    else:
        validation_view = current_actions[validation_columns].rename(
            columns={
                "work_package_id": "Work Package ID",
                "buyer_verdict": "App Verdict",
                "status": "App Status",
                "owner": "App Owner",
                "validation_notes": "App Notes",
                "next_follow_up_date": "App Follow-Up",
                "updated_at": "App Last Updated",
                "package_fingerprint": "App Package Fingerprint",
                "package_state_json": "App Package State JSON",
                "ignore_reason": "App Ignore Reason",
                "ignored_at": "App Ignored At",
            }
        )
        live_queue = queue.merge(
            validation_view,
            how="left",
            on="Work Package ID",
            validate="1:1",
        )

    live_queue = add_completion_visibility_columns(live_queue)
    live_queue = add_plain_language_columns(live_queue)
    current_package_fingerprints = dict(
        zip(
            live_queue["Work Package ID"].astype(str),
            live_queue["Package Fingerprint"].fillna("").astype(str),
        )
    )
    current_package_states = dict(
        zip(
            live_queue["Work Package ID"].astype(str),
            live_queue["Package State JSON"].fillna("").astype(str),
        )
    )

    buyer_codes = sorted(
        set(live_queue["Buyer Code"].dropna().astype(str))
        | (
            set(current_actions["buyer_code"].dropna().astype(str))
            if not current_actions.empty else set()
        )
    )
    if "v82_selected_buyers" not in st.session_state:
        st.session_state["v82_selected_buyers"] = (
            ["M06"]
            if "M06" in buyer_codes
            else buyer_codes[:1]
        )
    else:
        stored_buyers = st.session_state.get("v82_selected_buyers", [])
        if not isinstance(stored_buyers, (list, tuple, set)):
            stored_buyers = []
        valid_stored_buyers = [
            buyer for buyer in stored_buyers if buyer in buyer_codes
        ]
        if list(stored_buyers) != valid_stored_buyers:
            st.session_state["v82_selected_buyers"] = valid_stored_buyers

    selector_1, selector_2 = st.columns([2, 1])
    with selector_1:
        selected_buyers = st.multiselect(
            "Whose work are you covering today?",
            buyer_codes,
            key="v82_selected_buyers",
            help=(
                "Choose one or more SAP buyer codes. This only changes what "
                "you see; it never changes responsibility in SAP."
            ),
        )
    with selector_2:
        search_text = st.text_input(
            "Find an item",
            placeholder="Material, PO or supplier",
            key="v82_search",
        )

    if not selected_buyers:
        st.info("Choose at least one buyer code to see the work.")
        return

    tester_name = str(
        st.session_state.get("fast_tester_name", "") or ""
    ).strip()
    buyer_scope = live_queue[
        live_queue["Buyer Code"].astype(str).isin(selected_buyers)
    ].copy()
    scoped_actions = current_action_view(current_actions, selected_buyers)

    app_status = (
        buyer_scope["App Status"]
        .fillna("")
        .astype(str)
        .str.strip()
    )
    now_queue = buyer_scope[
        ~app_status.eq("Ignored")
        & ~buyer_scope["Completed Unchanged"].fillna(False)
    ].copy()

    today_timestamp = pd.Timestamp(date.today()).normalize()
    follow_up_actions = scoped_actions.copy()
    if not follow_up_actions.empty:
        follow_dates = pd.to_datetime(
            follow_up_actions["next_follow_up_date"],
            errors="coerce",
        ).dt.normalize()
        follow_up_actions = follow_up_actions[
            follow_dates.notna()
            & ~follow_up_actions["status"].isin({"Done", "Ignored"})
        ].copy()
        follow_dates = pd.to_datetime(
            follow_up_actions["next_follow_up_date"],
            errors="coerce",
        ).dt.normalize()
        follow_up_actions["Follow-Up State"] = "Later"
        follow_up_actions.loc[
            follow_dates.eq(today_timestamp), "Follow-Up State"
        ] = "Today"
        follow_up_actions.loc[
            follow_dates.lt(today_timestamp), "Follow-Up State"
        ] = "Overdue"
        follow_up_actions["__order"] = follow_up_actions[
            "Follow-Up State"
        ].map({"Overdue": 0, "Today": 1, "Later": 2}).fillna(3)
        follow_up_actions = follow_up_actions.sort_values(
            ["__order", "next_follow_up_date", "priority"],
            kind="stable",
        )

    done_actions = (
        scoped_actions[scoped_actions["status"].eq("Done")].copy()
        if not scoped_actions.empty else scoped_actions.copy()
    )
    ignored_actions = (
        scoped_actions[scoped_actions["status"].eq("Ignored")].copy()
        if not scoped_actions.empty else scoped_actions.copy()
    )
    updated_today = 0
    if not scoped_actions.empty:
        updated_dates = pd.to_datetime(
            scoped_actions["updated_at"],
            errors="coerce",
        ).dt.normalize()
        updated_today = int(updated_dates.eq(today_timestamp).sum())

    st.markdown(f"### Hello, {tester_name or 'buyer'}")
    st.markdown(
        f"**{len(now_queue):,} item"
        f"{'s' if len(now_queue) != 1 else ''} need you now.**"
    )
    metric_1, metric_2, metric_3, metric_4 = st.columns(4)
    metric_1.metric("Now", f"{len(now_queue):,}")
    metric_2.metric("Waiting", f"{len(follow_up_actions):,}")
    metric_3.metric("Done", f"{len(done_actions):,}")
    metric_4.metric("Ignored", f"{len(ignored_actions):,}")
    if updated_today:
        st.caption(f"{updated_today:,} item{'s' if updated_today != 1 else ''} handled today.")

    work_area = st.radio(
        "Work area",
        ["Now", "Waiting", "Done", "Ignored"],
        horizontal=True,
        label_visibility="collapsed",
        key="v82_work_area",
    )

    if work_area == "Waiting":
        render_v82_waiting_area(
            follow_up_actions,
            pilot_outcomes,
            current_package_fingerprints,
            current_package_states,
            tester_name,
        )
        return
    if work_area == "Done":
        render_v82_done_area(done_actions)
        return
    if work_area == "Ignored":
        render_v82_ignored_area(
            ignored_actions,
            current_package_fingerprints,
            set(live_queue["Work Package ID"].astype(str)),
            tester_name,
        )
        return

    with st.expander("More filters"):
        filter_1, filter_2 = st.columns(2)
        with filter_1:
            problem_filter = st.multiselect(
                "Problem",
                sorted(now_queue["Signal"].dropna().astype(str).unique()),
                format_func=simple_signal_label,
                key="v82_problem_filter",
            )
        with filter_2:
            supplier_filter = st.multiselect(
                "Supplier",
                sorted(now_queue["Supplier"].dropna().astype(str).unique()),
                key="v82_supplier_filter",
            )

    filtered = now_queue.copy()
    if problem_filter:
        filtered = filtered[filtered["Signal"].isin(problem_filter)]
    if supplier_filter:
        filtered = filtered[
            filtered["Supplier"].astype(str).isin(supplier_filter)
        ]
    if search_text:
        search_columns = [
            column
            for column in (
                "Material", "Description", "Supplier", "Document",
                "PO", "Problem", "What to do",
            )
            if column in filtered.columns
        ]
        search_blob = (
            filtered[search_columns]
            .fillna("")
            .astype(str)
            .agg(" ".join, axis=1)
        )
        filtered = filtered[
            search_blob.str.contains(
                search_text,
                case=False,
                na=False,
                regex=False,
            )
        ]

    render_v82_now_area(
        filtered,
        detail,
        current_actions,
        pilot_outcomes,
        tester_name,
        show_buyer_column=len(selected_buyers) > 1,
    )


def run_fast_live_operations() -> None:
    st.subheader("Today's procurement work")

    if "fast_live_queue" not in st.session_state:
        st.info(
            "Enter your name, upload the three untouched SAP reports, then "
            "build the queue and work from the highest priority downward."
        )
        generation = int(
            st.session_state.get("fast_upload_generation", 0)
        )

        with st.form(f"fast_source_build_form_{generation}"):
            tester_name = st.text_input(
                "Your name",
                value=str(st.session_state.get("fast_tester_name", "")),
                placeholder="Used as the owner on saved work",
                key=f"fast_tester_name_input_{generation}",
            )
            col_1, col_2, col_3 = st.columns(3)

            with col_1:
                sap_file = st.file_uploader(
                    "External Procurement Planning (EPP)",
                    type=["xlsx"],
                    key=f"fast_sap_{generation}",
                    help=(
                        "Upload the untouched full SAP export. VantUP finds "
                        "and uses only the required columns."
                    ),
                )

            with col_2:
                coverage_file = st.file_uploader(
                    "Monitor Material Coverage",
                    type=["xlsx"],
                    key=f"fast_coverage_{generation}",
                    help="Upload the untouched full SAP export.",
                )

            with col_3:
                stock_file = st.file_uploader(
                    "Stock - Multiple Materials",
                    type=["xlsx"],
                    key=f"fast_stock_{generation}",
                    help="Upload the untouched full SAP export.",
                )

            build_submitted = st.form_submit_button(
                "Build today's queue",
                type="primary",
            )

        if build_submitted:
            evaluation_date = date.today()
            files = [
                sap_file,
                coverage_file,
                stock_file,
            ]

            if not tester_name.strip():
                st.error("Enter your name before building the queue.")
                return

            if any(uploaded is None for uploaded in files):
                st.error(
                    "Upload all three full SAP reports before building the queue."
                )
                return

            try:
                source_bytes = [uploaded.getvalue() for uploaded in files]
                source_names = [uploaded.name for uploaded in files]
                with st.spinner(
                    "Building the VantUP Main Queue once..."
                ):
                    queue, detail, metadata = (
                        build_fast_operational_queue(
                            source_bytes[0],
                            source_bytes[1],
                            source_bytes[2],
                            evaluation_date.isoformat(),
                        )
                    )

                fingerprint_builder = hashlib.sha256()
                fingerprint_builder.update(APP_VERSION.encode("utf-8"))
                fingerprint_builder.update(
                    PROJECTION_CONFIG_VERSION.encode("utf-8")
                )
                fingerprint_builder.update(
                    evaluation_date.isoformat().encode("utf-8")
                )
                for file_bytes in source_bytes:
                    fingerprint_builder.update(
                        len(file_bytes).to_bytes(8, byteorder="big")
                    )
                    fingerprint_builder.update(file_bytes)
                source_fingerprint = fingerprint_builder.hexdigest()
                refresh_id = (
                    f"{evaluation_date.isoformat()}|v{APP_VERSION}|"
                    f"{source_fingerprint[:20]}"
                )
                record_source_refresh(
                    refresh_id=refresh_id,
                    source_fingerprint=source_fingerprint,
                    source_files=source_names,
                    metadata=metadata,
                )

                st.session_state["fast_live_queue"] = queue
                st.session_state["fast_package_detail"] = detail
                st.session_state["fast_build_metadata"] = metadata
                st.session_state["fast_source_names"] = source_names
                st.session_state["fast_refresh_id"] = refresh_id
                st.session_state["fast_tester_name"] = tester_name.strip()
                clear_fast_database_cache()
                st.rerun()

            except Exception as error:
                st.error(
                    "VantUP could not build the operational queue."
                )
                st.exception(error)

        return

    metadata = st.session_state["fast_build_metadata"]
    header_1, header_2, header_3 = st.columns(3)
    header_1.metric("Packages", f"{metadata['work_packages']:,}")
    header_2.metric("Urgent", f"{metadata['critical_packages']:,}")
    header_3.metric(
        "Queue date",
        str(metadata.get("evaluation_date", date.today().isoformat())),
    )

    pldord_supply_rows = int(
        metadata.get(
            "pldord_supply_rows",
            metadata.get("excluded_planned_order_rows", 0),
        )
    )
    element_counts = metadata.get("mrp_element_counts", {})
    with st.expander("Source diagnostics"):
        st.caption(
            f"{metadata['exception_rows']:,} planning rows: "
            f"{int(element_counts.get('POitem', 0)):,} POitem, "
            f"{int(element_counts.get('ShpgNt', 0)):,} ShpgNt and "
            f"{int(element_counts.get('PurRqs', 0)):,} PurRqs. "
            f"{pldord_supply_rows:,} PldOrd rows were used as pilot-specific "
            "positive supply, not shown as buyer actions."
        )
        st.caption(
            f"Coverage matched {metadata.get('coverage_matched_rows', 0):,} "
            f"rows; stock matched {metadata.get('stock_matched_rows', 0):,}; "
            f"valuation was usable for {metadata.get('valued_rows', 0):,}."
        )
    if st.button(
        "Upload new daily reports",
        key="clear_fast_workspace",
    ):
        clear_fast_workspace()
        st.rerun()

    render_fast_operations_fragment_v82()

def run_database_admin() -> None:
    """Manage the persistent Action Database without loading SAP files."""
    st.subheader("Pilot results and exports")

    health = database_health()
    current_actions = load_current_actions()
    action_history = load_all_action_history()

    st.caption(
        f"{int(health['current_actions']):,} reviewed packages · "
        f"{int(health['history_rows']):,} saved events · "
        f"{int(health.get('refreshes', 0)):,} SAP refreshes · "
        f"{health['backend']}"
    )

    refresh_history = load_source_refresh_history()
    with st.expander("SAP Refresh History"):
        if refresh_history.empty:
            st.caption(
                "No refresh has been recorded yet. The next successful "
                "three-report queue build will be logged automatically."
            )
        else:
            safe_dataframe(
                refresh_history.head(50),
                hide_index=True,
                height=320,
                max_rows=50,
            )
            st.download_button(
                "Download refresh history",
                data=dataframe_to_csv_bytes(refresh_history),
                file_name="VantUP_Source_Refresh_History.csv",
                mime="text/csv",
                key="data_refresh_history_download",
            )

    st.markdown("### Today's Activity")
    today_text = date.today().isoformat()

    if action_history.empty:
        today_activity = action_history.copy()
    else:
        today_activity = action_history[
            action_history["saved_at"]
            .fillna("")
            .astype(str)
            .str.slice(0, 10)
            .eq(today_text)
        ].copy()

    if today_activity.empty:
        st.caption("No work packages have been saved today.")
    else:
        activity_buyers = ["All Buyers"] + sorted(
            today_activity["buyer_code"]
            .dropna()
            .astype(str)
            .unique()
            .tolist()
        )
        activity_buyer = st.selectbox(
            "Buyer",
            activity_buyers,
            key="data_today_activity_buyer",
        )

        filtered_activity = today_activity.copy()
        if activity_buyer != "All Buyers":
            filtered_activity = filtered_activity[
                filtered_activity["buyer_code"]
                .astype(str)
                .eq(activity_buyer)
            ]

        latest_packages = (
            filtered_activity
            .sort_values("saved_at", ascending=False, kind="stable")
            .drop_duplicates("work_package_id", keep="first")
        )

        activity_1, activity_2, activity_3, activity_4 = st.columns(4)
        activity_1.metric("Saved events", f"{len(filtered_activity):,}")
        activity_2.metric(
            "Packages touched",
            f"{filtered_activity['work_package_id'].nunique():,}",
        )
        activity_3.metric(
            "Done",
            f"{int(latest_packages['status'].eq('Done').sum()):,}",
        )
        activity_4.metric(
            "Wrong verdicts",
            f"{int(latest_packages['buyer_verdict'].eq('Wrong').sum()):,}",
        )
        measured_review_minutes = pd.to_numeric(
            latest_packages.get(
                "review_duration_seconds",
                pd.Series(0, index=latest_packages.index),
            ),
            errors="coerce",
        ).fillna(0).sum() / 60.0
        st.caption(
            f"Automatically measured review time: "
            f"{measured_review_minutes:,.1f} minutes."
        )

        activity_columns = [
            "saved_at", "buyer_code", "priority", "signal", "material",
            "supplier", "po", "buyer_verdict", "status", "owner",
            "next_follow_up_date", "validation_notes",
            "review_duration_seconds", "review_mode",
        ]
        activity_view = latest_packages[activity_columns].rename(
            columns={
                "saved_at": "Saved At",
                "buyer_code": "Buyer",
                "priority": "Priority",
                "signal": "Signal",
                "material": "Material",
                "supplier": "Supplier",
                "po": "PO / PR",
                "buyer_verdict": "Verdict",
                "status": "Status",
                "owner": "Owner",
                "next_follow_up_date": "Follow-Up",
                "validation_notes": "Notes",
                "review_duration_seconds": "Review Seconds",
                "review_mode": "Review Mode",
            }
        )
        safe_dataframe(
            activity_view,
            hide_index=True,
            height=360,
            max_rows=50,
        )

        st.download_button(
            "Download today's activity",
            data=dataframe_to_csv_bytes(filtered_activity),
            file_name=f"VantUP_Activity_{today_text}.csv",
            mime="text/csv",
            key="data_today_activity_download",
        )

    outcomes = load_pilot_outcomes()
    pilot_results = pilot_results_export()

    # Ignoring is a routing decision, not a business outcome. Keep any
    # previously saved result in the export for auditability, but do not let
    # it inflate the live business-case totals while the package is ignored.
    active_outcomes = business_case_outcomes(outcomes, current_actions)

    if not active_outcomes.empty:
        result_count = int(
            active_outcomes["outcome_type"]
            .fillna("")
            .astype(str)
            .str.strip()
            .ne("")
            .sum()
        )
        recorded_actions = int(
            active_outcomes["action_types"]
            .apply(parse_action_types)
            .map(len)
            .sum()
        )
        total_impact = pd.to_numeric(
            active_outcomes["confirmed_impact_value"],
            errors="coerce",
        ).fillna(0).sum()
        capital_days = (
            pd.to_numeric(
                active_outcomes["confirmed_impact_value"],
                errors="coerce",
            ).fillna(0)
            * pd.to_numeric(
                active_outcomes["confirmed_days_moved"],
                errors="coerce",
            ).fillna(0)
        ).sum()

        impact_1, impact_2, impact_3, impact_4 = st.columns(4)
        impact_1.metric("Business outcomes", f"{result_count:,}")
        impact_2.metric("Actions taken", f"{recorded_actions:,}")
        impact_3.metric("Value affected", f"€{total_impact:,.0f}")
        impact_4.metric("Capital-days", f"{capital_days:,.0f}")

        st.download_button(
            "Download pilot results",
            data=dataframe_to_csv_bytes(pilot_results),
            file_name="VantUP_Pilot_Results.csv",
            mime="text/csv",
            width="stretch",
        )

    st.markdown("### Exports")

    if current_actions.empty:
        st.caption("The current Action Log is empty.")
    else:
        st.download_button(
            "Download current Action Log backup",
            data=dataframe_to_csv_bytes(current_actions),
            file_name="VantUP_Action_Log_Backup.csv",
            mime="text/csv",
            type="primary",
            width="stretch",
        )

    if action_history.empty:
        st.caption("No validation history exists yet.")
    else:
        st.download_button(
            "Download full validation history",
            data=dataframe_to_csv_bytes(action_history),
            file_name="VantUP_Action_History.csv",
            mime="text/csv",
            width="stretch",
        )

    # Restore and database diagnostics remain in the source for emergency
    # maintenance, but are intentionally absent from the normal buyer view.
    return

    st.markdown("### Restore")
    st.caption(
        "The file picker shows all document types because Android may label "
        "a downloaded CSV as a generic file."
    )

    restore_file = st.file_uploader(
        "Choose VantUP_Action_Log_Backup.csv",
        type=None,
        accept_multiple_files=False,
        key="database_admin_restore_file",
    )

    if restore_file is not None:
        st.success(
            f"Selected: {restore_file.name} "
            f"({restore_file.size / 1024:.1f} KB)"
        )

    restore_submit = st.button(
        "Restore selected backup",
        key="database_admin_restore_button",
        type="primary",
        width="stretch",
        disabled=restore_file is None,
    )

    if restore_submit and restore_file is not None:
        try:
            restored_count = restore_current_actions_backup(
                restore_file
            )
            st.session_state["save_success"] = (
                f"Restored {restored_count:,} Action Log records to "
                f"{health['backend']}."
            )
            st.rerun()
        except Exception as error:
            st.error("The Action Log backup could not be restored.")
            st.exception(error)

    if not current_actions.empty:
        if button_switch(
            "Show a small Action Log preview",
            value=False,
            key="database_admin_preview",
        ):
            safe_dataframe(
                current_actions.head(20),
                hide_index=True,
                height=300,
                max_rows=20,
            )


def run_synthetic_demo() -> None:
    st.warning("SYNTHETIC DEMO | Fictional materials, suppliers and quantities. Not for operational purchasing decisions.")
    if "fast_live_queue" not in st.session_state:
        files = [APP_DIR / "demo_data" / name for name in ("EPP_DEMO.xlsx", "MMC_DEMO.xlsx", "STOCK_DEMO.xlsx")]
        with st.spinner("Building fictional buyer priorities using the VantUP v8.4 engine..."):
            # Fallback: embedded synthetic reports also work if only app.py was deployed.
            import base64
            embedded_demo = {'EPP_DEMO.xlsx': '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', 'MMC_DEMO.xlsx': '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', 'STOCK_DEMO.xlsx': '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'}
            report_bytes = [path.read_bytes() if path.is_file() else base64.b64decode(embedded_demo[path.name]) for path in files]
            queue, detail, metadata = build_fast_operational_queue(*report_bytes, date.today().isoformat())
        st.session_state["fast_live_queue"] = queue
        st.session_state["fast_package_detail"] = detail
        st.session_state["fast_build_metadata"] = metadata
        st.session_state["fast_source_names"] = [path.name for path in files]
        st.session_state["fast_tester_name"] = "Demo Buyer"
    metadata = st.session_state["fast_build_metadata"]
    a,b,c=st.columns(3)
    a.metric("Fictional work packages", metadata["work_packages"])
    b.metric("Fictional buyer groups", metadata["buyer_count"])
    c.metric("Demo evaluation date", metadata["evaluation_date"])
    render_fast_operations_fragment_v82()

try:
    initialize_database()
    migrate_legacy_b1_to_m06()
    migrate_signal_based_work_package_ids()
    migrate_v8_outcome_model()
    DATABASE_HEALTH = database_health()
except Exception as database_error:
    st.error("VantUP could not connect to its Action Database.")
    st.exception(database_error)
    st.stop()

st.caption(
    f"VantUP v{APP_VERSION} · {DATABASE_HEALTH['backend']} · "
    f"{DATABASE_HEALTH['current_actions']:,} reviewed · "
    f"{DATABASE_HEALTH.get('outcomes', 0):,} results saved"
)

operating_mode = st.radio(
    "Workspace",
    ["Work", "Pilot results"],
    index=0,
    horizontal=True,
)

if operating_mode == "Work":
    run_synthetic_demo()
    st.stop()

if operating_mode == "Pilot results":
    run_database_admin()
    st.stop()

if "save_success" in st.session_state:
    st.success(st.session_state.pop("save_success"))

st.caption(
    "Workflow database: "
    + str(DATABASE_HEALTH["backend"])
)

uploaded_file = st.file_uploader(
    "Upload the current VantUP workbook",
    type=["xlsx"],
)

if uploaded_file is None:
    st.info("Upload the latest VantUP workbook to begin.")
    st.stop()


file_bytes = uploaded_file.getvalue()

try:
    excel_file = pd.ExcelFile(
        io.BytesIO(file_bytes),
        engine="openpyxl",
    )
    sheet_names = excel_file.sheet_names
except Exception as error:
    st.error("VantUP could not open this workbook.")
    st.exception(error)
    st.stop()


if "Signal1" not in sheet_names:
    st.error("The workbook does not contain a sheet named 'Signal1'.")
    st.stop()


signal_df = read_excel_sheet(file_bytes, "Signal1")

if "Main Queue" in sheet_names:
    queue_df = read_excel_sheet(file_bytes, "Main Queue")
else:
    main_queue_flag = find_column(
        signal_df,
        ["Main Queue Flag v2", "Main Queue Flag"],
    )

    if main_queue_flag is None:
        st.error(
            "The workbook has no 'Main Queue' sheet and no Main Queue Flag "
            "column in Signal1."
        )
        st.stop()

    queue_df = signal_df[
        signal_df[main_queue_flag]
        .astype(str)
        .str.strip()
        .str.upper()
        .eq("YES")
    ].copy()


priority_col = find_column(queue_df, ["Priority"])
signal_col = find_column(queue_df, ["Signal", "Buyer Signal"])
material_col = find_column(queue_df, ["Material"])
description_col = find_column(
    queue_df,
    ["Description", "Material Description"],
)
supplier_col = find_column(queue_df, ["Supplier"])
po_col = find_column(queue_df, ["PO", "PR/PO"])
item_col = find_column(queue_df, ["Item", "Item No"])
action_col = find_column(queue_df, ["Buyer Action"])
risk_col = find_column(queue_df, ["Package Risk Display"])
value_col = find_column(queue_df, ["PO Value"])
action_count_col = find_column(
    queue_df,
    ["Action Count", "Package Action Count"],
)
key_col = find_column(
    queue_df,
    ["Material-Supplier Key", "Material Supplier Key"],
)
work_package_col = find_column(
    queue_df,
    ["Work Package ID", "Work package ID"],
)
mixed_col = find_column(queue_df, ["Mixed Signal Flag"])
quality_col = find_column(queue_df, ["Data Quality Flag"])

signal_package_col = find_column(
    signal_df,
    ["Work Package ID", "Work package ID"],
)
signal_description_col = find_column(
    signal_df,
    ["Description", "Material Description"],
)


(
    signal_df,
    engine_block_1_metrics,
    engine_block_1_mismatches,
    engine_block_1_missing_columns,
) = build_engine_block_1_validation(signal_df)

(
    signal_df,
    engine_block_2_metrics,
    engine_block_2_mismatches,
    engine_block_2_missing_columns,
) = build_engine_block_2_validation(signal_df)


if work_package_col is None:
    st.error(
        "VantUP needs a Work Package ID column to segment and save work."
    )
    st.stop()


queue_df, signal_df = add_demo_buyers(
    queue_df=queue_df,
    signal_df=signal_df,
    work_package_col=work_package_col,
    signal_package_col=signal_package_col,
    signal_col=signal_col,
    priority_col=priority_col,
    queue_description_col=description_col,
    signal_description_col=signal_description_col,
)


buyer_options = ["B1", "B2", "B3", "All Buyers"]

selected_buyer = st.selectbox(
    "Active Buyer",
    options=buyer_options,
    format_func=lambda value: BUYER_LABELS[value],
)

if selected_buyer in {"B2", "B3"}:
    st.warning(
        f"{selected_buyer} contains generated dummy data for architecture "
        "testing. It is not written back to the workbook."
    )
elif selected_buyer == "All Buyers":
    st.info(
        "Management view: queue, KPIs and Action Log are aggregated across "
        "B1, B2 and B3."
    )


current_actions = load_current_actions()

if not current_actions.empty:
    validation_view = current_actions[
        [
            "work_package_id",
            "buyer_verdict",
            "status",
            "owner",
            "updated_at",
        ]
    ].rename(
        columns={
            "work_package_id": "__app_work_package_id",
            "buyer_verdict": "App Verdict",
            "status": "App Status",
            "owner": "App Owner",
            "updated_at": "App Last Updated",
        }
    )

    queue_df = queue_df.merge(
        validation_view,
        how="left",
        on="__app_work_package_id",
    )
else:
    queue_df["App Verdict"] = ""
    queue_df["App Status"] = ""
    queue_df["App Owner"] = ""
    queue_df["App Last Updated"] = ""


if selected_buyer == "All Buyers":
    buyer_queue = queue_df.copy()
    buyer_actions = current_actions.copy()
else:
    buyer_queue = queue_df[
        queue_df["Buyer Code"].eq(selected_buyer)
    ].copy()

    buyer_actions = current_actions[
        current_actions["buyer_code"].eq(selected_buyer)
    ].copy()


st.success(f"Loaded: {uploaded_file.name}")

st.subheader("Engine Migration — Block 1")
st.caption(
    "Shadow mode: Python calculates normalized quantity and PO value, "
    "then compares the results with the frozen Excel benchmark. "
    "The buyer queue is not changed yet."
)

if engine_block_1_missing_columns:
    st.error(
        "Block 1 cannot run because these Signal1 columns are missing: "
        + ", ".join(engine_block_1_missing_columns)
    )
else:
    block_1_col_1, block_1_col_2, block_1_col_3, block_1_col_4 = st.columns(4)

    quantity_compared = engine_block_1_metrics["quantity_compared"]
    quantity_matches = engine_block_1_metrics["quantity_matches"]
    po_value_compared = engine_block_1_metrics["po_value_compared"]
    po_value_matches = engine_block_1_metrics["po_value_matches"]

    quantity_match_rate = (
        quantity_matches / quantity_compared * 100
        if quantity_compared
        else 0
    )
    po_value_match_rate = (
        po_value_matches / po_value_compared * 100
        if po_value_compared
        else 0
    )

    block_1_col_1.metric(
        "Quantity rows compared",
        f"{quantity_compared:,}",
    )
    block_1_col_2.metric(
        "Quantity match rate",
        f"{quantity_match_rate:.2f}%",
    )
    block_1_col_3.metric(
        "PO-value rows compared",
        f"{po_value_compared:,}",
    )
    block_1_col_4.metric(
        "PO-value match rate",
        f"{po_value_match_rate:.2f}%",
    )

    if (
        engine_block_1_metrics["mismatches"] == 0
        and engine_block_1_metrics["parse_failures"] == 0
    ):
        st.success(
            "Block 1 passed: Python Quantity_Num and PO Value match Excel "
            "for every comparable row."
        )
    else:
        st.warning(
            f"Block 1 found {engine_block_1_metrics['mismatches']:,} "
            "mismatched or unparseable rows. Review them before activating "
            "Python calculations."
        )

    with st.expander(
        "Review Block 1 mismatches",
        expanded=not engine_block_1_mismatches.empty,
    ):
        if engine_block_1_mismatches.empty:
            st.caption("No mismatches found.")
        else:
            safe_dataframe(
                engine_block_1_mismatches,
                width="stretch",
                hide_index=True,
                height=350,
            )

            st.download_button(
                "Download Block 1 mismatch report",
                data=engine_block_1_mismatches.to_csv(
                    index=False
                ).encode("utf-8"),
                file_name="VantUP_Block1_Mismatches.csv",
                mime="text/csv",
            )

st.subheader("Engine Migration — Block 2")
st.caption(
    "Python now recalculates daily consumption, safety-stock coverage, "
    "reschedule delay and the material-supplier grouping key. Excel remains "
    "the active benchmark."
)

if engine_block_2_missing_columns:
    st.error(
        "Block 2 cannot run because these Signal1 columns are missing: "
        + ", ".join(engine_block_2_missing_columns)
    )
else:
    block_2_metrics_to_show = [
        ("Consumption Daily", "consumption_daily"),
        ("SS Coverage", "ss_coverage_days"),
        ("Delay Days", "delay_days"),
        ("Material-Supplier Key", "material-supplier_key"),
    ]

    block_2_columns = st.columns(4)
    unvalidated_metrics = []

    for display_column, (label, token) in zip(
        block_2_columns,
        block_2_metrics_to_show,
    ):
        compared = engine_block_2_metrics.get(f"{token}_compared", 0)
        matches = engine_block_2_metrics.get(f"{token}_matches", 0)

        if compared:
            rate = matches / compared * 100
            display_column.metric(
                label,
                f"{rate:.2f}%",
                f"{matches:,}/{compared:,}",
            )
        else:
            display_column.metric(
                label,
                "N/A",
                "0 comparable rows",
            )
            unvalidated_metrics.append(label)

    if engine_block_2_metrics["mismatches"] > 0:
        st.warning(
            f"Block 2 found {engine_block_2_metrics['mismatches']:,} rows "
            "with at least one mismatch. Review these before activation."
        )
    elif unvalidated_metrics:
        st.warning(
            "The comparable Block 2 calculations match Excel, but these "
            "metrics could not be validated because the Excel benchmark has "
            "no numeric comparison values: "
            + ", ".join(unvalidated_metrics)
            + "."
        )
    else:
        st.success(
            "Block 2 passed: all foundational calculations match Excel."
        )

    with st.expander(
        "Review Block 2 mismatches",
        expanded=not engine_block_2_mismatches.empty,
    ):
        if engine_block_2_mismatches.empty:
            st.caption("No mismatches found.")
        else:
            safe_dataframe(
                engine_block_2_mismatches,
                width="stretch",
                hide_index=True,
                height=350,
            )

            st.download_button(
                "Download Block 2 mismatch report",
                data=engine_block_2_mismatches.to_csv(index=False).encode("utf-8"),
                file_name="VantUP_Block2_Mismatches.csv",
                mime="text/csv",
            )

with st.expander("Workbook and buyer information"):
    st.write(f"Sheets: {', '.join(sheet_names)}")
    st.write(f"Signal1 uploaded rows: {len(read_excel_sheet(file_bytes, 'Signal1')):,}")
    st.write(f"B1 work packages: {int(queue_df['Buyer Code'].eq('B1').sum()):,}")
    st.write(f"B2 dummy work packages: {int(queue_df['Buyer Code'].eq('B2').sum()):,}")
    st.write(f"B3 dummy work packages: {int(queue_df['Buyer Code'].eq('B3').sum()):,}")


if priority_col:
    buyer_queue[priority_col] = pd.to_numeric(
        buyer_queue[priority_col],
        errors="coerce",
    )
    buyer_queue = buyer_queue.sort_values(
        priority_col,
        na_position="last",
    )


metric_1, metric_2, metric_3, metric_4 = st.columns(4)

metric_1.metric("Work packages", f"{len(buyer_queue):,}")

if signal_col:
    urgent_signals = {
        "Production Stop",
        "Past Due",
        "Depletion of Safety Stock",
    }
    urgent_count = int(
        buyer_queue[signal_col]
        .astype(str)
        .str.strip()
        .isin(urgent_signals)
        .sum()
    )
else:
    urgent_count = 0

metric_2.metric("Supply-risk packages", f"{urgent_count:,}")

if value_col:
    total_value = safe_numeric(buyer_queue[value_col]).sum()
else:
    total_value = 0

metric_3.metric("Queue value", f"€{total_value:,.0f}")

if action_count_col:
    total_actions = safe_numeric(buyer_queue[action_count_col]).sum()
else:
    total_actions = len(buyer_queue)

metric_4.metric("Action lines in packages", f"{total_actions:,.0f}")


st.subheader("Pilot Evidence")

evidence_1, evidence_2, evidence_3, evidence_4 = st.columns(4)

validated_count = len(buyer_actions)

if buyer_actions.empty:
    correct_count = 0
    done_count = 0
    reviewed_value = 0.0
else:
    correct_count = int(
        buyer_actions["buyer_verdict"].eq("Correct").sum()
    )
    done_count = int(
        buyer_actions["status"].eq("Done").sum()
    )
    reviewed_value = safe_numeric(buyer_actions["po_value"]).sum()

evidence_1.metric("Validated packages", f"{validated_count:,}")
evidence_2.metric("Correct recommendations", f"{correct_count:,}")
evidence_3.metric("Completed packages", f"{done_count:,}")
evidence_4.metric("Value reviewed", f"€{reviewed_value:,.0f}")


with st.expander("Saved VantUP Action Log"):
    if buyer_actions.empty:
        st.caption("No buyer validations have been saved for this view.")
    else:
        action_log_display = buyer_actions.rename(
            columns={
                "work_package_id": "App Work Package ID",
                "source_work_package_id": "Source Work Package ID",
                "buyer_code": "Buyer Code",
                "source_file": "Source File",
                "priority": "Priority",
                "signal": "Signal",
                "material": "Material",
                "supplier": "Supplier",
                "po": "PO",
                "recommended_action": "Recommended Action",
                "po_value": "PO Value",
                "buyer_verdict": "Buyer Verdict",
                "validation_notes": "Validation Notes",
                "status": "Status",
                "owner": "Action Owner",
                "next_follow_up_date": "Next Follow-Up Date",
                "created_at": "Created At",
                "updated_at": "Updated At",
            }
        )

        safe_dataframe(
            action_log_display,
            width="stretch",
            hide_index=True,
            height=300,
        )

        export_suffix = (
            "All_Buyers"
            if selected_buyer == "All Buyers"
            else selected_buyer
        )

        st.download_button(
            "Download Action Log",
            data=action_log_display.to_csv(index=False).encode("utf-8"),
            file_name=f"VantUP_Action_Log_{export_suffix}.csv",
            mime="text/csv",
        )


st.divider()
st.subheader("Main Queue")

filter_1, filter_2, filter_3, filter_4 = st.columns(4)

selected_signals: list[str] = []
selected_suppliers: list[str] = []
selected_statuses: list[str] = []
search_text = ""

with filter_1:
    if signal_col:
        available_signals = sorted(
            value
            for value in buyer_queue[signal_col].dropna().astype(str).unique()
            if value.strip()
        )
        selected_signals = st.multiselect(
            "Signal",
            options=available_signals,
        )

with filter_2:
    if supplier_col:
        available_suppliers = sorted(
            value
            for value in buyer_queue[supplier_col].dropna().astype(str).unique()
            if value.strip()
        )
        selected_suppliers = st.multiselect(
            "Supplier",
            options=available_suppliers,
        )

with filter_3:
    selected_statuses = st.multiselect(
        "Saved status",
        options=["Not Reviewed", *WORKFLOW_STATUSES],
    )

with filter_4:
    search_text = st.text_input(
        "Search",
        placeholder="Material, PO, supplier, action...",
    )


filtered_queue = buyer_queue.copy()

if selected_signals and signal_col:
    filtered_queue = filtered_queue[
        filtered_queue[signal_col].astype(str).isin(selected_signals)
    ]

if selected_suppliers and supplier_col:
    filtered_queue = filtered_queue[
        filtered_queue[supplier_col].astype(str).isin(selected_suppliers)
    ]

if selected_statuses:
    status_series = (
        filtered_queue["App Status"]
        .fillna("")
        .astype(str)
        .str.strip()
        .replace("", "Not Reviewed")
    )

    filtered_queue = filtered_queue[
        status_series.isin(selected_statuses)
    ]

if search_text:
    search_mask = (
        filtered_queue
        .astype(str)
        .apply(
            lambda column: column.str.contains(
                search_text,
                case=False,
                na=False,
                regex=False,
            )
        )
        .any(axis=1)
    )
    filtered_queue = filtered_queue.loc[search_mask]


preferred_queue_columns = [
    "Buyer Code",
    priority_col,
    signal_col,
    material_col,
    description_col,
    supplier_col,
    po_col,
    item_col,
    action_col,
    risk_col,
    value_col,
    action_count_col,
    "App Verdict",
    "App Status",
    "App Owner",
    "App Last Updated",
    mixed_col,
    quality_col,
    "__app_work_package_id",
]

display_columns = [
    column
    for column in preferred_queue_columns
    if column is not None and column in filtered_queue.columns
]

queue_display = filtered_queue[display_columns].rename(
    columns={
        "__app_work_package_id": "App Work Package ID",
    }
)

st.write(
    f"Showing **{len(filtered_queue):,}** of "
    f"**{len(buyer_queue):,}** work packages"
)

safe_dataframe(
    queue_display,
    width="stretch",
    hide_index=True,
    height=430,
)


st.divider()
st.subheader("Action Pack Detail")

if filtered_queue.empty:
    st.warning("No work package matches the current filters.")
    st.stop()


def package_label(row: pd.Series) -> str:
    pieces = [str(row.get("Buyer Code", ""))]

    if priority_col and pd.notna(row.get(priority_col)):
        priority_value = row.get(priority_col)
        try:
            priority_value = int(priority_value)
        except (TypeError, ValueError):
            pass
        pieces.append(f"#{priority_value}")

    if signal_col and pd.notna(row.get(signal_col)):
        pieces.append(str(row.get(signal_col)))

    if material_col and pd.notna(row.get(material_col)):
        pieces.append(str(row.get(material_col)))

    if supplier_col and pd.notna(row.get(supplier_col)):
        pieces.append(f"Supplier {row.get(supplier_col)}")

    return " | ".join(pieces)


queue_options = filtered_queue.index.tolist()

selected_queue_index = st.selectbox(
    "Select a work package",
    options=queue_options,
    format_func=lambda index: package_label(filtered_queue.loc[index]),
)

selected_row = filtered_queue.loc[selected_queue_index]

selected_buyer_code = row_text(selected_row, "Buyer Code")
selected_source_package_id = row_text(
    selected_row,
    "__source_work_package_id",
)
selected_app_package_id = row_text(
    selected_row,
    "__app_work_package_id",
)


summary_1, summary_2 = st.columns([1, 2])

with summary_1:
    st.metric("Buyer Code", selected_buyer_code)

    if signal_col:
        st.metric("Signal", row_text(selected_row, signal_col))

    selected_value = row_number(selected_row, value_col)
    st.metric("Package value", f"€{selected_value:,.0f}")

    if action_count_col:
        selected_count = row_number(selected_row, action_count_col)
        st.metric("Lines in package", f"{selected_count:,.0f}")

with summary_2:
    if action_col:
        st.markdown("**Recommended buyer action**")
        st.info(row_text(selected_row, action_col))

    if risk_col and row_text(selected_row, risk_col):
        st.markdown("**Why this matters**")
        st.write(row_text(selected_row, risk_col))

    warning_messages = []

    if mixed_col and row_text(selected_row, mixed_col):
        warning_messages.append(row_text(selected_row, mixed_col))

    if quality_col and row_text(selected_row, quality_col):
        warning_messages.append(row_text(selected_row, quality_col))

    for message in warning_messages:
        st.warning(message)


package_detail = signal_df[
    signal_df["Buyer Code"].eq(selected_buyer_code)
    & signal_df["__source_work_package_id"].eq(
        selected_source_package_id
    )
].copy()


detail_candidates = [
    "Buyer Code",
    "Material",
    "Material Description",
    "PR/PO",
    "Item No",
    "Supplier",
    "Quantity",
    "Quantity_Num",
    "Python Quantity_Num",
    "Cost",
    "PO Value",
    "Python PO Value",
    "Python Consumption_Daily",
    "Python SS Coverage Days",
    "Python Delay Days",
    "Python Material-Supplier Key",
    "Quantity Parse Method",
    "Exception",
    "Exception Message Description",
    "Reschedule",
    "Date",
    "GR Date",
    "Buyer Signal",
    "Line Role",
    "Production Stop Package Days",
    "Past Due Days",
    "Safety Stock Remaining Days",
    "Buyer Action",
    "Package Risk Display",
    "Mixed Signal Flag",
    "Data Quality Flag",
    "Work package ID",
]

detail_columns = [
    column
    for name in detail_candidates
    if (column := find_column(signal_df, [name])) is not None
]

if "Buyer Code" not in detail_columns:
    detail_columns.insert(0, "Buyer Code")


if package_detail.empty:
    st.warning(
        "No matching Signal1 lines were found for this buyer-specific "
        "work package."
    )
else:
    safe_dataframe(
        package_detail[detail_columns],
        width="stretch",
        hide_index=True,
        height=360,
    )


st.divider()
st.subheader("Buyer Validation")

saved_record = load_current_action(selected_app_package_id)

verdict_options = [
    "Needs Check",
    "Correct",
    "Wrong",
    "Already Resolved",
]
status_options = WORKFLOW_STATUSES

saved_verdict = saved_record.get("buyer_verdict") if saved_record else None
saved_status = saved_record.get("status") if saved_record else None
saved_owner = str(saved_record.get("owner") or "") if saved_record else ""
saved_notes = (
    str(saved_record.get("validation_notes") or "")
    if saved_record
    else ""
)
saved_follow_up = (
    saved_record.get("next_follow_up_date")
    if saved_record
    else None
)

legacy_follow_up_toggle_key = (
    f"benchmark_follow_up_enabled_{selected_app_package_id}"
)
legacy_follow_up_date_key = (
    f"benchmark_follow_up_date_{selected_app_package_id}"
)

if legacy_follow_up_toggle_key not in st.session_state:
    st.session_state[legacy_follow_up_toggle_key] = bool(
        saved_follow_up
    )

use_follow_up = button_switch(
    "Set a next follow-up date",
    key=legacy_follow_up_toggle_key,
)

with st.form(
    f"buyer_validation_form_{selected_app_package_id}",
    clear_on_submit=False,
):
    validation_1, validation_2, validation_3 = st.columns(3)

    with validation_1:
        buyer_verdict = st.selectbox(
            "Buyer verdict",
            verdict_options,
            index=option_index(
                verdict_options,
                saved_verdict,
                "Needs Check",
            ),
        )

    with validation_2:
        workflow_status = st.selectbox(
            "Status",
            status_options,
            index=option_index(
                status_options,
                saved_status,
                "Open",
            ),
        )

    with validation_3:
        owner = st.text_input(
            "Action Owner",
            value=saved_owner,
            help=(
                "Buyer Code is SAP responsibility. Action Owner is the person "
                "currently executing the work."
            ),
        )

    validation_notes = st.text_area(
        "Validation notes",
        value=saved_notes,
    )

    next_follow_up = None

    if use_follow_up:
        next_follow_up = st.date_input(
            "Next follow-up date",
            value=parse_saved_date(saved_follow_up),
            key=legacy_follow_up_date_key,
        )
    else:
        st.caption(
            "No follow-up date will be saved for this package."
        )

    submitted = st.form_submit_button(
        "Save validation",
        type="primary",
    )


if submitted:
    validation_record = {
        "work_package_id": selected_app_package_id,
        "source_work_package_id": selected_source_package_id,
        "buyer_code": selected_buyer_code,
        "source_file": uploaded_file.name,
        "priority": row_number(selected_row, priority_col),
        "signal": row_text(selected_row, signal_col),
        "material": row_text(selected_row, material_col),
        "supplier": row_text(selected_row, supplier_col),
        "po": row_text(selected_row, po_col),
        "recommended_action": row_text(selected_row, action_col),
        "po_value": selected_value,
        "buyer_verdict": buyer_verdict,
        "validation_notes": validation_notes.strip(),
        "status": workflow_status,
        "owner": owner.strip(),
        "next_follow_up_date": (
            next_follow_up.isoformat()
            if next_follow_up is not None
            else None
        ),
    }

    save_validation(validation_record)

    st.session_state["save_success"] = (
        f"Saved validation for {selected_app_package_id}."
    )
    st.rerun()


history_df = load_action_history(selected_app_package_id)

with st.expander("Validation history for this buyer-specific work package"):
    if history_df.empty:
        st.caption("No saved history for this work package yet.")
    else:
        safe_dataframe(
            history_df,
            width="stretch",
            hide_index=True,
        )
