import calendar
import csv
import datetime
import io
import random
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

import flet as ft

APP_DIR = Path(__file__).resolve().parent
DB_PATH = APP_DIR / "paluwagan.db"

MEMBER_TYPE_OPTIONS = [
    ("1.0", "1 (Full)", 1.0),
    ("0.5", "1/2 (Half)", 0.5),
    ("0.25", "1/4 (Quarter)", 0.25),
]

CELL_SHARE_OPTIONS = [
    ("1.0", "Full (1)", 1.0),
    ("0.5", "Half (1/2)", 0.5),
    ("0.25", "Quarter (1/4)", 0.25),
]

PAYMENT_METHODS = ["GCash", "Maya", "Cash", "Bank Transfer"]


# --------------------------------------------------------------------------- #
# Date / cycle logic (unchanged behaviour)
# --------------------------------------------------------------------------- #
def parse_iso_date(date_str: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat((date_str or "").strip()[:10])
    except ValueError:
        return datetime.date.today()


def add_months(base_date: datetime.date, months: int) -> datetime.date:
    month_index = base_date.month - 1 + months
    year = base_date.year + month_index // 12
    month = month_index % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return datetime.date(year, month, min(base_date.day, last_day))


def compute_payout_date(start_date_str: str, slot_number: int, frequency: str = "Weekly") -> str:
    base = parse_iso_date(start_date_str)
    offset = max(0, int(slot_number) - 1)
    freq = (frequency or "Weekly").strip()
    if freq == "Bi-Weekly":
        target = base + datetime.timedelta(days=14 * offset)
    elif freq == "Monthly":
        target = add_months(base, offset)
    else:
        target = base + datetime.timedelta(days=7 * offset)
    return target.isoformat()


def generate_cycle_dates(start_date_str: str, total_cycles: int, frequency: str = "Weekly") -> list[str]:
    count = max(1, total_cycles)
    return [compute_payout_date(start_date_str, i + 1, frequency) for i in range(count)]


def normalize_member_type(fraction: float) -> float:
    val = float(fraction or 1.0)
    if abs(val - 0.25) < 1e-6:
        return 0.25
    if abs(val - 0.5) < 1e-6:
        return 0.5
    return 1.0


def parse_member_type_text(raw: str | None) -> float:
    txt = (raw or "").strip().lower()
    if txt in {"0.25", "1/4", "quarter"}:
        return 0.25
    if txt in {"0.5", "1/2", "half"}:
        return 0.5
    return 1.0


def member_type_label(fraction: float) -> str:
    norm = normalize_member_type(fraction)
    if norm == 0.25:
        return "1/4"
    if norm == 0.5:
        return "1/2"
    return "1"


def normalize_cell_share(fraction: float) -> float:
    val = float(fraction or 0.5)
    if abs(val - 0.25) < 1e-6:
        return 0.25
    if abs(val - 1.0) < 1e-6:
        return 1.0
    return 0.5

def share_label(fraction: float) -> str:
    norm = normalize_cell_share(fraction)
    if norm == 0.25:
        return "1/4"
    if norm == 1.0:
        return "1"
    return "1/2"

# --------------------------------------------------------------------------- #
# CSV member extraction
# --------------------------------------------------------------------------- #
def parse_members_csv_text(csv_text: str) -> list[dict]:
    """Extract Number (slot), Name, optional Type, and optional Contact from CSV text."""
    stream = io.StringIO(csv_text.lstrip("\ufeff"))
    sample = stream.read(2048)
    stream.seek(0)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(stream, dialect=dialect))

    rows = [r for r in rows if any((c or "").strip() for c in r)]
    if not rows:
        raise ValueError("CSV file is empty.")

    num_keys = {"number", "no", "no.", "slot", "slot#", "slot_number", "#", "num"}
    name_keys = {"name", "member", "member_name", "full_name", "receiver", "fullname"}
    type_keys = {"type", "member_type", "share", "portion"}
    contact_keys = {"contact", "phone", "mobile", "gcash", "notes"}

    first_lower = [(c or "").strip().lower() for c in rows[0]]
    has_header = any(k in num_keys or k in name_keys for k in first_lower)

    parsed: list[dict] = []
    if has_header:
        num_idx = next((i for i, k in enumerate(first_lower) if k in num_keys), None)
        name_idx = next((i for i, k in enumerate(first_lower) if k in name_keys), None)
        type_idx = next((i for i, k in enumerate(first_lower) if k in type_keys), None)
        contact_idx = next((i for i, k in enumerate(first_lower) if k in contact_keys), None)
        data_rows = rows[1:]
    else:
        num_idx, name_idx, type_idx, contact_idx = 0, 1, 2, 3
        data_rows = rows

    if name_idx is None:
        raise ValueError("CSV must include a Name column.")

    for row_idx, r in enumerate(data_rows, start=1):
        name = (r[name_idx] if name_idx < len(r) else "").strip()
        if not name:
            continue

        raw_num = (r[num_idx] if num_idx is not None and num_idx < len(r) else "").strip()
        digits = "".join(ch for ch in raw_num if ch.isdigit())
        slot_num = int(digits) if digits else row_idx
        if slot_num <= 0:
            slot_num = row_idx

        raw_type = r[type_idx] if type_idx is not None and type_idx < len(r) else "1"
        mtype = parse_member_type_text(raw_type)
        contact = (r[contact_idx] if contact_idx is not None and contact_idx < len(r) else "").strip()

        parsed.append(
            {
                "slot_number": slot_num,
                "full_name": name,
                "member_type": mtype,
                "contact": contact,
            }
        )

    if not parsed:
        raise ValueError("No valid member rows (Number, Name) found in CSV.")
    return parsed


def parse_members_csv(csv_path: Path) -> list[dict]:
    """Extract Number (slot), Name, optional Type, and optional Contact from CSV file."""
    if not csv_path.exists() or not csv_path.is_file():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")
    return parse_members_csv_text(csv_path.read_text(encoding="utf-8-sig"))


# --------------------------------------------------------------------------- #
# Formatting helpers
# --------------------------------------------------------------------------- #
def php(amount: float) -> str:
    return f"₱{amount:,.2f}"


def short_money(amount: float) -> str:
    if amount >= 1000:
        return f"{amount / 1000:.1f}k".replace(".0k", "k")
    return f"{amount:.0f}"


def parse_amount(text: str, default: float = 0.0) -> float:
    cleaned = (text or "").replace(",", "").replace("₱", "").strip()
    return float(cleaned) if cleaned else default


def md(date_str: str) -> str:
    """'2026-03-15' -> '03/15'"""
    return date_str[5:].replace("-", "/")


# --------------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------------- #
def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def db():
    """Open a connection, commit on success, roll back on error, always close."""
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                contribution REAL NOT NULL,
                frequency TEXT NOT NULL DEFAULT 'Weekly',
                start_date TEXT NOT NULL,
                admin_fee REAL NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'Active',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS members (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                full_name TEXT NOT NULL,
                contact TEXT DEFAULT '',
                payout_date TEXT DEFAULT '',
                member_type REAL NOT NULL DEFAULT 1.0,
                slot_number INTEGER NOT NULL,
                payout_received INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS matrix_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                member_id INTEGER NOT NULL,
                week_date TEXT NOT NULL,
                share_fraction REAL NOT NULL DEFAULT 0.5,
                amount REAL NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'Unpaid',
                payment_method TEXT DEFAULT 'GCash',
                reference_no TEXT DEFAULT '',
                UNIQUE(group_id, member_id, week_date),
                FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE,
                FOREIGN KEY (member_id) REFERENCES members(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS payouts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                member_id INTEGER NOT NULL,
                cycle_number INTEGER NOT NULL,
                gross_pot REAL NOT NULL,
                admin_fee REAL NOT NULL DEFAULT 0,
                net_payout REAL NOT NULL,
                disbursed_at TEXT NOT NULL,
                notes TEXT DEFAULT '',
                UNIQUE(group_id, cycle_number),
                FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE,
                FOREIGN KEY (member_id) REFERENCES members(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_members_group ON members(group_id, slot_number);
            CREATE INDEX IF NOT EXISTS idx_entries_group ON matrix_entries(group_id, week_date);
            """
        )
        cols = {r[1] for r in conn.execute("PRAGMA table_info(members)").fetchall()}
        if "member_type" not in cols:
            conn.execute("ALTER TABLE members ADD COLUMN member_type REAL NOT NULL DEFAULT 1.0;")


def _recalc_payout_dates(conn: sqlite3.Connection, group_id: int) -> None:
    grp = conn.execute("SELECT start_date, frequency FROM groups WHERE id = ?", (group_id,)).fetchone()
    if not grp:
        return
    for m in conn.execute("SELECT id, slot_number FROM members WHERE group_id = ?", (group_id,)).fetchall():
        conn.execute(
            "UPDATE members SET payout_date = ? WHERE id = ?",
            (compute_payout_date(grp["start_date"], m["slot_number"], grp["frequency"]), m["id"]),
        )


def recalculate_group_payout_dates(group_id: int) -> None:
    with db() as conn:
        _recalc_payout_dates(conn, group_id)


def get_groups():
    with db() as conn:
        return conn.execute("SELECT * FROM groups ORDER BY id DESC").fetchall()


def load_group_data(group_id: int):
    with db() as conn:
        members = conn.execute(
            "SELECT * FROM members WHERE group_id = ? ORDER BY slot_number ASC", (group_id,)
        ).fetchall()
        entries = conn.execute("SELECT * FROM matrix_entries WHERE group_id = ?", (group_id,)).fetchall()
        payouts = conn.execute(
            "SELECT * FROM payouts WHERE group_id = ? ORDER BY cycle_number ASC", (group_id,)
        ).fetchall()
    return members, entries, {p["cycle_number"]: p for p in payouts}


def upsert_entry(grp, member_id: int, week_date: str, frac: float, status: str, method: str, ref: str, conn=None):
    frac = normalize_cell_share(frac)
    amount = grp["contribution"] * frac if status == "Paid" else 0.0
    sql = """
        INSERT INTO matrix_entries
            (group_id, member_id, week_date, share_fraction, amount, status, payment_method, reference_no)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(group_id, member_id, week_date) DO UPDATE SET
            share_fraction = excluded.share_fraction,
            amount = excluded.amount,
            status = excluded.status,
            payment_method = excluded.payment_method,
            reference_no = excluded.reference_no
    """
    params = (grp["id"], member_id, week_date, frac, amount, status, method, ref)
    if conn is not None:
        conn.execute(sql, params)
    else:
        with db() as c:
            c.execute(sql, params)


# --------------------------------------------------------------------------- #
# Matrix / payout calculations
# --------------------------------------------------------------------------- #
def cycle_stats(grp, members, entries, payouts) -> list[dict]:
    """One dict per cycle: date, receiver (slot n), collected vs expected, payout record."""
    dates = generate_cycle_dates(grp["start_date"], len(members), grp["frequency"])
    by_slot = {m["slot_number"]: m for m in members}
    expected = sum(grp["contribution"] * normalize_cell_share(m["member_type"]) for m in members)

    collected = defaultdict(float)
    paid_count = defaultdict(int)
    for e in entries:
        if e["status"] == "Paid":
            collected[e["week_date"]] += e["amount"]
            paid_count[e["week_date"]] += 1

    stats = []
    for i, d in enumerate(dates, start=1):
        stats.append(
            {
                "n": i,
                "date": d,
                "receiver": by_slot.get(i),
                "collected": collected[d],
                "expected": expected,
                "paid_count": paid_count[d],
                "payout": payouts.get(i),
            }
        )
    return stats


def current_cycle_index(stats: list[dict]) -> int | None:
    today = datetime.date.today().isoformat()
    idx = None
    for s in stats:
        if s["date"] <= today:
            idx = s["n"]
    return idx


# --------------------------------------------------------------------------- #
# UI (phone-first)
# --------------------------------------------------------------------------- #
def main(page: ft.Page) -> None:
    init_db()

    page.title = "Paluwagan Matrix"
    page.theme_mode = ft.ThemeMode.LIGHT
    page.theme = ft.Theme(color_scheme_seed=ft.Colors.TEAL, use_material3=True)
    page.padding = 10
    page.scroll = ft.ScrollMode.AUTO

    state = {"group_id": None, "tab_index": 0}

    # ---- overlay helpers --------------------------------------------------- #
    def open_overlay(ctrl: ft.Control) -> None:
        if hasattr(page, "show_dialog"):
            page.show_dialog(ctrl)
        elif hasattr(page, "open"):
            page.open(ctrl)
        else:
            page.overlay.append(ctrl)
            ctrl.open = True
            page.update()

    def close_overlay(ctrl: ft.Control) -> None:
        if hasattr(page, "pop_dialog"):
            page.pop_dialog()
        elif hasattr(page, "close"):
            page.close(ctrl)
        else:
            ctrl.open = False
            page.update()

    def notify(msg: str, error: bool = False) -> None:
        open_overlay(
            ft.SnackBar(
                content=ft.Text(msg, color=ft.Colors.WHITE, size=12),
                bgcolor=ft.Colors.RED_700 if error else ft.Colors.TEAL_700,
            )
        )

    def confirm(title: str, message: str, on_yes, yes_label: str = "Confirm", danger: bool = False) -> None:
        dlg = ft.AlertDialog(modal=True, title=ft.Text(title), content=ft.Text(message))

        def yes(ev) -> None:
            close_overlay(dlg)
            on_yes()

        btn_style = ft.ButtonStyle(bgcolor=ft.Colors.RED_700, color=ft.Colors.WHITE) if danger else None
        dlg.actions = [
            ft.TextButton("Cancel", on_click=lambda ev: close_overlay(dlg)),
            ft.FilledButton(yes_label, on_click=yes, style=btn_style),
        ]
        open_overlay(dlg)

    def ensure_active_group():
        groups = get_groups()
        if not groups:
            state["group_id"] = None
            return None
        ids = [g["id"] for g in groups]
        if state["group_id"] not in ids:
            state["group_id"] = groups[0]["id"]
        with db() as conn:
            return conn.execute("SELECT * FROM groups WHERE id = ?", (state["group_id"],)).fetchone()

    group_dropdown = ft.Dropdown(label="Batch", expand=True, dense=True)
    summary_row = ft.ResponsiveRow(run_spacing=6, spacing=6)
    tab_content = ft.Column(spacing=10)

    # ---- CSV import helpers (uses native storage picker via page.services) -- #
    def import_extracted_members(extracted: list[dict]) -> None:
        grp = ensure_active_group()
        if not grp:
            notify("Create a batch first.", error=True)
            return

        added = 0
        skipped = 0
        with db() as conn:
            used_slots = {
                r[0]
                for r in conn.execute("SELECT slot_number FROM members WHERE group_id = ?", (grp["id"],)).fetchall()
            }
            for item in extracted:
                slot = item["slot_number"]
                if slot in used_slots:
                    skipped += 1
                    continue
                auto_date = compute_payout_date(grp["start_date"], slot, grp["frequency"])
                conn.execute(
                    """
                    INSERT INTO members (group_id, full_name, contact, payout_date, member_type, slot_number)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (grp["id"], item["full_name"], item["contact"], auto_date, item["member_type"], slot),
                )
                used_slots.add(slot)
                added += 1
            _recalc_payout_dates(conn, grp["id"])

        msg = f"Imported {added} member(s) from CSV." + (f" Skipped {skipped} duplicate slot(s)." if skipped else "")
        notify(msg, error=(added == 0))
        refresh_all()

    def handle_picked_files(files) -> None:
        if not files:
            return
        f = files[0]
        try:
            raw_bytes = getattr(f, "bytes", None)
            if raw_bytes:
                extracted = parse_members_csv_text(bytes(raw_bytes).decode("utf-8-sig"))
            else:
                path_val = getattr(f, "path", None)
                if not path_val:
                    notify("Selected file has no accessible path or data.", error=True)
                    return
                extracted = parse_members_csv(Path(path_val))
        except Exception as exc:
            notify(f"CSV import failed: {exc}", error=True)
            return
        import_extracted_members(extracted)

    def on_picker_result(ev) -> None:
        files = getattr(ev, "files", None)
        if files is not None:
            handle_picked_files(files)

    csv_picker = ft.FilePicker()
    if hasattr(csv_picker, "on_result"):
        csv_picker.on_result = on_picker_result
    if hasattr(page, "services") and csv_picker not in page.services:
        page.services.append(csv_picker)

    async def open_csv_storage_picker(e=None) -> None:
        if not ensure_active_group():
            notify("Create a batch first.", error=True)
            return
        if hasattr(csv_picker, "pick_files"):
            try:
                res = csv_picker.pick_files(
                    allow_multiple=False,
                    allowed_extensions=["csv"],
                    with_data=True,
                )
                if hasattr(res, "__await__"):
                    files = await res
                    handle_picked_files(files)
                return
            except TypeError:
                try:
                    res = csv_picker.pick_files(allow_multiple=False, allowed_extensions=["csv"])
                    if hasattr(res, "__await__"):
                        files = await res
                        handle_picked_files(files)
                    return
                except Exception as exc:
                    notify(f"Could not open file picker: {exc}", error=True)
                    return
            except Exception as exc:
                notify(f"Could not open file picker: {exc}", error=True)
                return
        notify("FilePicker service is unavailable in this Flet build.", error=True)

    # ---- new / delete batch ------------------------------------------------ #
    def open_new_group_dialog(e=None) -> None:
        default_start = datetime.date.today().isoformat()
        name_tf = ft.TextField(label="Batch Name", hint_text="e.g. Paluwagan 2026-2027", dense=True)
        contrib_tf = ft.TextField(
            label="Base Share / Cycle (₱)", value="1000", keyboard_type=ft.KeyboardType.NUMBER, dense=True
        )
        freq_dd = ft.Dropdown(
            label="Frequency",
            value="Weekly",
            dense=True,
            options=[ft.dropdown.Option("Weekly"), ft.dropdown.Option("Bi-Weekly"), ft.dropdown.Option("Monthly")],
        )
        start_tf = ft.TextField(label="Start Date", value=default_start, read_only=True, expand=True, dense=True)
        fee_tf = ft.TextField(
            label="Admin Fee / Payout (₱)", value="0", keyboard_type=ft.KeyboardType.NUMBER, dense=True
        )

        def on_date_picked(ev) -> None:
            val = ev.control.value
            if val:
                start_tf.value = val.strftime("%Y-%m-%d") if hasattr(val, "strftime") else str(val)[:10]
                page.update()

        date_picker = ft.DatePicker(
            first_date=datetime.datetime(2020, 1, 1),
            last_date=datetime.datetime(2035, 12, 31),
            on_change=on_date_picked,
        )

        start_date_row = ft.Row(
            [
                start_tf,
                ft.OutlinedButton(
                    "Date", icon=ft.Icons.CALENDAR_MONTH, on_click=lambda ev: open_overlay(date_picker)
                ),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=6,
        )

        dlg = ft.AlertDialog(modal=True, title=ft.Text("New Batch"))

        def save_group(ev) -> None:
            gname = (name_tf.value or "").strip()
            if not gname:
                notify("Enter a batch name.", error=True)
                return
            try:
                amt = parse_amount(contrib_tf.value)
                fee = parse_amount(fee_tf.value)
                if amt <= 0 or fee < 0:
                    raise ValueError
            except ValueError:
                notify("Enter valid positive amounts.", error=True)
                return

            chosen_start = parse_iso_date(start_tf.value or default_start).isoformat()
            with db() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO groups (name, contribution, frequency, start_date, admin_fee, status, created_at)
                    VALUES (?, ?, ?, ?, ?, 'Active', ?)
                    """,
                    (gname, amt, freq_dd.value or "Weekly", chosen_start, fee, datetime.date.today().isoformat()),
                )
                state["group_id"] = cur.lastrowid

            close_overlay(dlg)
            notify(f"Created '{gname}'. Add members in Slots.")
            state["tab_index"] = 1
            refresh_all()

        dlg.content = ft.Column(
            [name_tf, contrib_tf, freq_dd, start_date_row, fee_tf], tight=True, width=320, spacing=8
        )
        dlg.actions = [
            ft.TextButton("Cancel", on_click=lambda ev: close_overlay(dlg)),
            ft.FilledButton("Create", on_click=save_group),
        ]
        open_overlay(dlg)

    def delete_current_group(e=None) -> None:
        grp = ensure_active_group()
        if not grp:
            return

        def do_delete() -> None:
            with db() as conn:
                conn.execute("DELETE FROM groups WHERE id = ?", (grp["id"],))
            state["group_id"] = None
            notify(f"Deleted '{grp['name']}'.")
            refresh_all()

        confirm(
            "Delete batch?",
            f"'{grp['name']}' and all members, payments, and payouts will be removed.",
            do_delete,
            yes_label="Delete",
            danger=True,
        )

    # ---- compact phone summary cards --------------------------------------- #
    def build_summary_cards(grp) -> None:
        summary_row.controls.clear()
        if not grp:
            return
        members, entries, payouts = load_group_data(grp["id"])
        stats = cycle_stats(grp, members, entries, payouts)
        total_collected = sum(s["collected"] for s in stats)
        total_expected = sum(s["expected"] for s in stats)

        cards = [
            ("Start", f"{md(grp['start_date'])} · {grp['frequency'][:3]}", ft.Icons.EVENT, ft.Colors.INDIGO_700),
            ("Members", f"{len(members)}", ft.Icons.GROUPS, ft.Colors.BLUE_700),
            ("Base", php(grp["contribution"]), ft.Icons.SAVINGS, ft.Colors.TEAL_700),
            ("Collected", f"{short_money(total_collected)}/{short_money(total_expected)}", ft.Icons.PAYMENTS, ft.Colors.GREEN_700),
        ]
        for title, val, icon, color in cards:
            summary_row.controls.append(
                ft.Container(
                    col={"xs": 6, "sm": 6, "md": 3},
                    padding=8,
                    border_radius=8,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(width=1, color=ft.Colors.OUTLINE_VARIANT),
                    content=ft.Row(
                        [
                            ft.Icon(icon, color=color, size=18),
                            ft.Column(
                                [
                                    ft.Text(title, size=10, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ft.Text(val, size=12, weight=ft.FontWeight.BOLD, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                ],
                                spacing=0,
                                expand=True,
                            ),
                        ],
                        spacing=6,
                    ),
                )
            )

    # ---- matrix tab (table-only focus, no payout schedule) ---------------- #
    def render_matrix_tab(grp) -> ft.Control:
        if not grp:
            return ft.Card(
                content=ft.Container(
                    padding=16,
                    content=ft.Column(
                        [
                            ft.Text("No batch yet.", size=15, weight=ft.FontWeight.BOLD),
                            ft.Text("Tap New Batch to set a start date, then add members in Slots.", size=12),
                        ],
                        spacing=4,
                    ),
                )
            )

        members, entries, payouts = load_group_data(grp["id"])

        if not members:
            return ft.Card(
                content=ft.Container(
                    padding=16,
                    content=ft.Column(
                        [
                            ft.Text("Circle is empty.", size=15, weight=ft.FontWeight.BOLD),
                            ft.Text(
                                f"Starts {grp['start_date']} ({grp['frequency']}). Open Slots to add or CSV-import members.",
                                size=12,
                            ),
                        ],
                        spacing=4,
                    ),
                )
            )

        stats = cycle_stats(grp, members, entries, payouts)
        entry_map = {(e["member_id"], e["week_date"]): e for e in entries}
        now_idx = current_cycle_index(stats)

        def cycle_locked(cycle_no: int) -> bool:
            if cycle_no in payouts:
                notify(f"Cycle #{cycle_no} is disbursed. Undo in Reports to edit.", error=True)
                return True
            return False

        def open_cell_dialog(member, week_date: str, cycle_no: int) -> None:
            if cycle_locked(cycle_no):
                return
            existing = entry_map.get((member["id"], week_date))
            cur_share = str(normalize_cell_share(existing["share_fraction"] if existing else member["member_type"]))
            cur_status = existing["status"] if existing else "Unpaid"
            cur_method = (existing["payment_method"] if existing else None) or "GCash"
            cur_ref = (existing["reference_no"] if existing else "") or ""

            share_dd = ft.Dropdown(
                label="Share (1, 1/2, or 1/4)",
                value=cur_share,
                dense=True,
                options=[
                    ft.dropdown.Option(k, f"{lbl} ({php(grp['contribution'] * mult)})")
                    for k, lbl, mult in CELL_SHARE_OPTIONS
                ],
            )
            status_dd = ft.Dropdown(
                label="Status",
                value=cur_status,
                dense=True,
                options=[ft.dropdown.Option("Paid"), ft.dropdown.Option("Unpaid")],
            )
            method_dd = ft.Dropdown(
                label="Method", value=cur_method, dense=True, options=[ft.dropdown.Option(m) for m in PAYMENT_METHODS]
            )
            ref_tf = ft.TextField(label="Ref / Notes", value=cur_ref, dense=True)

            dlg = ft.AlertDialog(
                modal=True,
                title=ft.Text(f"#{member['slot_number']} {member['full_name']} · {md(week_date)}", size=15),
            )

            def save_cell(ev) -> None:
                frac = normalize_cell_share(float(share_dd.value or 0.5))
                status = status_dd.value or "Paid"
                upsert_entry(
                    grp, member["id"], week_date, frac, status, method_dd.value, (ref_tf.value or "").strip()
                )
                close_overlay(dlg)
                notify(f"Saved {member['full_name']} ({md(week_date)}) → {status} {share_label(frac)}")
                refresh_all()

            def clear_cell(ev) -> None:
                with db() as conn:
                    conn.execute(
                        "DELETE FROM matrix_entries WHERE group_id = ? AND member_id = ? AND week_date = ?",
                        (grp["id"], member["id"], week_date),
                    )
                close_overlay(dlg)
                notify("Cleared.")
                refresh_all()

            dlg.content = ft.Column([share_dd, status_dd, method_dd, ref_tf], tight=True, width=300, spacing=8)
            dlg.actions = [
                ft.TextButton("Clear", on_click=clear_cell, disabled=existing is None),
                ft.TextButton("Cancel", on_click=lambda ev: close_overlay(dlg)),
                ft.FilledButton("Save", on_click=save_cell),
            ]
            open_overlay(dlg)

        def quick_toggle(member, week_date: str, cycle_no: int) -> None:
            if cycle_locked(cycle_no):
                return
            existing = entry_map.get((member["id"], week_date))
            if existing and existing["status"] == "Paid":
                upsert_entry(
                    grp, member["id"], week_date, existing["share_fraction"], "Unpaid",
                    existing["payment_method"], existing["reference_no"],
                )
                notify(f"{member['full_name']} ({md(week_date)}) → Unpaid")
            else:
                frac = existing["share_fraction"] if existing else member["member_type"]
                upsert_entry(
                    grp, member["id"], week_date, frac, "Paid",
                    (existing["payment_method"] if existing else None) or "GCash",
                    (existing["reference_no"] if existing else "") or "",
                )
                notify(f"{member['full_name']} ({md(week_date)}) → Paid {share_label(frac)}")
            refresh_all()

        border = ft.Border.all(width=0.5, color=ft.Colors.OUTLINE_VARIANT)
        W_NO, W_NAME, W_TYPE, W_PDATE, W_CELL = 34, 108, 42, 84, 52

        header_cells = [
            ft.Container(ft.Text("#", weight=ft.FontWeight.BOLD, size=11), width=W_NO, padding=4),
            ft.Container(ft.Text("Name", weight=ft.FontWeight.BOLD, size=11), width=W_NAME, padding=4),
            ft.Container(ft.Text("Type", weight=ft.FontWeight.BOLD, size=11), width=W_TYPE, padding=4),
            ft.Container(ft.Text("Payout", weight=ft.FontWeight.BOLD, size=11), width=W_PDATE, padding=4),
        ]
        for s in stats:
            is_now = s["n"] == now_idx
            header_cells.append(
                ft.Container(
                    ft.Column(
                        [
                            ft.Text(
                                f"C{s['n']}" + ("✓" if s["payout"] else ""),
                                size=9,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                text_align=ft.TextAlign.CENTER,
                            ),
                            ft.Text(md(s["date"]), weight=ft.FontWeight.BOLD, size=10, text_align=ft.TextAlign.CENTER),
                        ],
                        spacing=0,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    width=W_CELL,
                    padding=3,
                    bgcolor=ft.Colors.TEAL_300 if is_now else ft.Colors.TEAL_100,
                    border=border,
                )
            )

        matrix_rows = [ft.Row(header_cells, spacing=0)]

        for m in members:
            got_paid_out = m["slot_number"] in payouts
            auto_pdate = compute_payout_date(grp["start_date"], m["slot_number"], grp["frequency"])
            row_cells = [
                ft.Container(ft.Text(str(m["slot_number"]), size=11), width=W_NO, padding=4, border=border),
                ft.Container(
                    ft.Text(
                        ("✓" if got_paid_out else "") + m["full_name"],
                        size=11,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        max_lines=1,
                    ),
                    width=W_NAME,
                    padding=4,
                    border=border,
                    tooltip=m["full_name"],
                ),
                ft.Container(
                    ft.Text(member_type_label(m["member_type"]), size=11, weight=ft.FontWeight.BOLD,
                            text_align=ft.TextAlign.CENTER),
                    width=W_TYPE, padding=4, border=border,
                ),
                ft.Container(
                    ft.Text(md(auto_pdate), size=10),
                    width=W_PDATE, padding=4, border=border,
                ),
            ]
            for s in stats:
                d = s["date"]
                rec = entry_map.get((m["id"], d))
                is_paid = bool(rec and rec["status"] == "Paid")
                is_payout_cell = s["n"] == m["slot_number"]
                if is_paid:
                    label, bg, fg = share_label(rec["share_fraction"]), ft.Colors.GREEN_100, ft.Colors.GREEN_900
                elif is_payout_cell:
                    label, bg, fg = "★", ft.Colors.AMBER_100, ft.Colors.AMBER_900
                else:
                    label, bg, fg = "", ft.Colors.SURFACE, ft.Colors.GREEN_900
                row_cells.append(
                    ft.Container(
                        content=ft.Text(label, size=10, weight=ft.FontWeight.BOLD, color=fg,
                                        text_align=ft.TextAlign.CENTER),
                        width=W_CELL,
                        padding=4,
                        bgcolor=bg,
                        border=border,
                        on_click=lambda ev, mem=m, wd=d, cn=s["n"]: open_cell_dialog(mem, wd, cn),
                        on_long_press=lambda ev, mem=m, wd=d, cn=s["n"]: quick_toggle(mem, wd, cn),
                    )
                )
            matrix_rows.append(ft.Row(row_cells, spacing=0))

        label_w = W_NO + W_NAME + W_TYPE + W_PDATE
        footer = [
            ft.Container(
                ft.Text("Total / Cycle", size=11, weight=ft.FontWeight.BOLD),
                width=label_w, padding=4, bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH, border=border,
            )
        ]
        for s in stats:
            if s["collected"] >= s["expected"] - 0.005 and s["expected"] > 0:
                bg = ft.Colors.GREEN_200
            elif s["collected"] > 0:
                bg = ft.Colors.ORANGE_100
            else:
                bg = ft.Colors.SURFACE_CONTAINER_HIGH
            footer.append(
                ft.Container(
                    ft.Text(short_money(s["collected"]), size=10, weight=ft.FontWeight.BOLD,
                            text_align=ft.TextAlign.CENTER),
                    width=W_CELL, padding=4, bgcolor=bg, border=border,
                )
            )
        matrix_rows.append(ft.Row(footer, spacing=0))

        full_grid_width = label_w + (W_CELL * len(stats)) + 8

        return ft.Column(
            [
                ft.Text(
                    "Tap cell to edit · long-press toggle · ★ payout slot · scroll left/right",
                    size=10,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                ),
                ft.Card(
                    margin=0,
                    content=ft.Container(
                        padding=4,
                        content=ft.Row(
                            [ft.Column(matrix_rows, spacing=0, width=full_grid_width)],
                            scroll=ft.ScrollMode.AUTO,
                        ),
                    ),
                ),
            ],
            spacing=6,
        )

    # ---- members / slots tab ----------------------------------------------- #
    def render_members_tab(grp) -> ft.Control:
        if not grp:
            return ft.Text("Create a batch first using New Batch.", size=12)

        members, _entries, payouts = load_group_data(grp["id"])
        next_slot = len(members) + 1
        disbursed = set(payouts.keys())

        name_tf = ft.TextField(label="Receiver Name", dense=True)
        contact_tf = ft.TextField(label="Contact (optional)", dense=True)
        slot_tf = ft.TextField(label="Slot #", value=str(next_slot), keyboard_type=ft.KeyboardType.NUMBER, dense=True)
        computed_date_tf = ft.TextField(
            label="Auto Payout",
            value=compute_payout_date(grp["start_date"], next_slot, grp["frequency"]),
            read_only=True,
            dense=True,
        )
        type_dd = ft.Dropdown(
            label="Type",
            value="1.0",
            dense=True,
            options=[ft.dropdown.Option(k, lbl) for k, lbl, _ in MEMBER_TYPE_OPTIONS],
        )

        def on_slot_input_change(e) -> None:
            try:
                s_val = int(slot_tf.value or next_slot)
                if s_val > 0:
                    computed_date_tf.value = compute_payout_date(grp["start_date"], s_val, grp["frequency"])
                    computed_date_tf.update()
            except ValueError:
                pass

        slot_tf.on_change = on_slot_input_change

        def add_member(e) -> None:
            fname = (name_tf.value or "").strip()
            if not fname:
                notify("Enter a receiver name.", error=True)
                return
            try:
                slot = int(slot_tf.value or next_slot)
                if slot <= 0:
                    raise ValueError
            except ValueError:
                notify("Slot # must be a positive integer.", error=True)
                return
            if slot > next_slot:
                notify(f"Next slot is #{next_slot}.", error=True)
                return
            if slot < next_slot and any(c >= slot for c in disbursed):
                notify("Cannot insert before a paid-out slot.", error=True)
                return

            mtype = normalize_member_type(float(type_dd.value or 1.0))
            auto_date = compute_payout_date(grp["start_date"], slot, grp["frequency"])
            with db() as conn:
                if slot < next_slot:
                    conn.execute(
                        "UPDATE members SET slot_number = slot_number + 1 WHERE group_id = ? AND slot_number >= ?",
                        (grp["id"], slot),
                    )
                conn.execute(
                    """
                    INSERT INTO members (group_id, full_name, contact, payout_date, member_type, slot_number)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (grp["id"], fname, (contact_tf.value or "").strip(), auto_date, mtype, slot),
                )
                _recalc_payout_dates(conn, grp["id"])
            notify(f"Added #{slot} {fname} ({auto_date})")
            refresh_all()

        def swap_two_members(id_a: int, id_b: int) -> None:
            if id_a == id_b:
                return
            with db() as conn:
                ma = conn.execute("SELECT id, full_name, slot_number FROM members WHERE id = ?", (id_a,)).fetchone()
                mb = conn.execute("SELECT id, full_name, slot_number FROM members WHERE id = ?", (id_b,)).fetchone()
                if not ma or not mb:
                    return
                if ma["slot_number"] in disbursed or mb["slot_number"] in disbursed:
                    notify("Slot already paid out.", error=True)
                    return
                conn.execute("UPDATE members SET slot_number = ? WHERE id = ?", (mb["slot_number"], ma["id"]))
                conn.execute("UPDATE members SET slot_number = ? WHERE id = ?", (ma["slot_number"], mb["id"]))
                _recalc_payout_dates(conn, grp["id"])
            notify(f"Swapped #{ma['slot_number']} ↔ #{mb['slot_number']}")
            refresh_all()

        def open_swap_dialog(e) -> None:
            if len(members) < 2:
                notify("Need at least 2 members.", error=True)
                return
            opts = [
                ft.dropdown.Option(str(m["id"]), f"#{m['slot_number']} {m['full_name']}")
                for m in members
            ]
            dd_a = ft.Dropdown(label="First", value=str(members[0]["id"]), options=opts, dense=True)
            dd_b = ft.Dropdown(label="Second", value=str(members[1]["id"]), options=opts, dense=True)
            dlg = ft.AlertDialog(modal=True, title=ft.Text("Swap Slots"))

            def confirm_swap(ev) -> None:
                if dd_a.value and dd_b.value:
                    close_overlay(dlg)
                    swap_two_members(int(dd_a.value), int(dd_b.value))

            dlg.content = ft.Column([dd_a, dd_b], tight=True, width=300, spacing=10)
            dlg.actions = [
                ft.TextButton("Cancel", on_click=lambda ev: close_overlay(dlg)),
                ft.FilledButton("Swap", on_click=confirm_swap),
            ]
            open_overlay(dlg)

        def update_member_type(member_id: int, new_type_str: str) -> None:
            mtype = normalize_member_type(float(new_type_str))
            with db() as conn:
                conn.execute("UPDATE members SET member_type = ? WHERE id = ?", (mtype, member_id))
            refresh_all()

        def delete_member(member_id: int, member_name: str, slot: int) -> None:
            if any(c >= slot for c in disbursed):
                notify("Cannot remove a paid-out slot.", error=True)
                return

            def do_delete() -> None:
                with db() as conn:
                    conn.execute("DELETE FROM members WHERE id = ?", (member_id,))
                    rows = conn.execute(
                        "SELECT id FROM members WHERE group_id = ? ORDER BY slot_number ASC", (grp["id"],)
                    ).fetchall()
                    for idx, r in enumerate(rows, start=1):
                        conn.execute("UPDATE members SET slot_number = ? WHERE id = ?", (idx, r["id"]))
                    _recalc_payout_dates(conn, grp["id"])
                notify(f"Removed {member_name}.")
                refresh_all()

            confirm("Remove member?", f"Remove {member_name}?", do_delete, yes_label="Remove", danger=True)

        def shuffle_slots(e) -> None:
            if disbursed:
                notify("Cannot shuffle after a payout.", error=True)
                return
            if len(members) < 2:
                return

            def do_shuffle() -> None:
                ids = [m["id"] for m in members]
                random.shuffle(ids)
                with db() as conn:
                    for idx, mid in enumerate(ids, start=1):
                        conn.execute("UPDATE members SET slot_number = ? WHERE id = ?", (idx, mid))
                    _recalc_payout_dates(conn, grp["id"])
                notify("Slots shuffled.")
                refresh_all()

            confirm("Shuffle slots?", "Randomize payout order?", do_shuffle, yes_label="Shuffle")

        cards = []
        for idx, m in enumerate(members):
            cur_t = str(normalize_member_type(m["member_type"]))
            auto_pdate = compute_payout_date(grp["start_date"], m["slot_number"], grp["frequency"])
            got_paid = m["slot_number"] in disbursed
            row_type_dd = ft.Dropdown(
                value=cur_t,
                width=98,
                dense=True,
                options=[ft.dropdown.Option(k, member_type_label(val)) for k, _, val in MEMBER_TYPE_OPTIONS],
            )
            row_type_dd.on_change = lambda ev, mid=m["id"]: update_member_type(mid, ev.control.value or "1.0")

            prev_m = members[idx - 1] if idx > 0 else None
            next_m = members[idx + 1] if idx < len(members) - 1 else None

            cards.append(
                ft.Container(
                    padding=8,
                    border_radius=8,
                    bgcolor=ft.Colors.GREEN_50 if got_paid else ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(width=1, color=ft.Colors.OUTLINE_VARIANT),
                    content=ft.Row(
                        [
                            ft.Text(f"#{m['slot_number']}", weight=ft.FontWeight.BOLD, width=32, size=12),
                            ft.Column(
                                [
                                    ft.Text(m["full_name"], weight=ft.FontWeight.W_600, size=13, max_lines=1,
                                            overflow=ft.TextOverflow.ELLIPSIS),
                                    ft.Text(auto_pdate, size=11, color=ft.Colors.TEAL_800),
                                ],
                                spacing=0,
                                expand=True,
                            ),
                            row_type_dd,
                            ft.IconButton(
                                icon=ft.Icons.ARROW_UPWARD,
                                icon_size=18,
                                disabled=prev_m is None,
                                on_click=lambda ev, a=m["id"], b=(prev_m["id"] if prev_m else None):
                                    swap_two_members(a, b) if b else None,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.ARROW_DOWNWARD,
                                icon_size=18,
                                disabled=next_m is None,
                                on_click=lambda ev, a=m["id"], b=(next_m["id"] if next_m else None):
                                    swap_two_members(a, b) if b else None,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.DELETE_OUTLINE,
                                icon_size=18,
                                icon_color=ft.Colors.RED_600,
                                on_click=lambda ev, mid=m["id"], mname=m["full_name"], sl=m["slot_number"]:
                                    delete_member(mid, mname, sl),
                            ),
                        ],
                        spacing=2,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

        return ft.Column(
            [
                ft.Card(
                    margin=0,
                    content=ft.Container(
                        padding=10,
                        content=ft.Column(
                            [
                                ft.Row(
                                    [
                                        ft.Text("Add Member", weight=ft.FontWeight.BOLD, size=14),
                                        ft.Row(
                                            [
                                                ft.OutlinedButton("Open File", icon=ft.Icons.FOLDER_OPEN, on_click=open_csv_storage_picker),
                                                ft.OutlinedButton("Swap", icon=ft.Icons.SWAP_VERT, on_click=open_swap_dialog),
                                                ft.OutlinedButton("Shuffle", icon=ft.Icons.CASINO, on_click=shuffle_slots),
                                            ],
                                            spacing=4,
                                        ),
                                    ],
                                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                ),
                                name_tf,
                                ft.ResponsiveRow(
                                    [
                                        ft.Container(contact_tf, col={"xs": 6}),
                                        ft.Container(slot_tf, col={"xs": 6}),
                                        ft.Container(computed_date_tf, col={"xs": 6}),
                                        ft.Container(type_dd, col={"xs": 6}),
                                    ],
                                    spacing=6,
                                    run_spacing=6,
                                ),
                                ft.FilledButton("Add Member", icon=ft.Icons.PERSON_ADD, on_click=add_member, width=float("inf")),
                            ],
                            spacing=8,
                        ),
                    ),
                ),
                ft.Column(cards if cards else [ft.Text("No members yet.", size=12)], spacing=6),
            ],
            spacing=10,
        )

    # ---- reports & payout actions tab -------------------------------------- #
    def render_reports_tab(grp) -> ft.Control:
        if not grp:
            return ft.Text("Create a batch first.", size=12)

        members, entries, payouts = load_group_data(grp["id"])
        stats = cycle_stats(grp, members, entries, payouts)
        n_cycles = len(stats)
        safe_name = "".join(ch if ch.isalnum() else "_" for ch in grp["name"]).strip("_") or "paluwagan"

        def export_csv(e) -> None:
            if not members:
                notify("No members to export.", error=True)
                return
            out_path = APP_DIR / f"{safe_name}_Matrix_Export.csv"
            emap = {(r["member_id"], r["week_date"]): r for r in entries}
            with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["Number", "Name", "Member Type", "Payout Date"] + [md(s["date"]) for s in stats])
                for m in members:
                    row = [
                        m["slot_number"], m["full_name"], member_type_label(m["member_type"]),
                        compute_payout_date(grp["start_date"], m["slot_number"], grp["frequency"]),
                    ]
                    for s in stats:
                        rec = emap.get((m["id"], s["date"]))
                        row.append(share_label(rec["share_fraction"]) if (rec and rec["status"] == "Paid") else "")
                    w.writerow(row)
            notify(f"Exported {out_path.name}")

        def mark_cycle_all_paid(s: dict) -> None:
            if s["n"] in payouts:
                notify(f"Cycle #{s['n']} already disbursed.", error=True)
                return
            with db() as conn:
                for m in members:
                    rec = next(
                        (e for e in entries if e["member_id"] == m["id"] and e["week_date"] == s["date"]), None
                    )
                    if rec and rec["status"] == "Paid":
                        continue
                    upsert_entry(
                        grp, m["id"], s["date"],
                        rec["share_fraction"] if rec else m["member_type"],
                        "Paid",
                        (rec["payment_method"] if rec else None) or "GCash",
                        (rec["reference_no"] if rec else "") or "",
                        conn=conn,
                    )
            notify(f"Cycle #{s['n']} marked paid.")
            refresh_all()

        def open_disburse_dialog(s: dict) -> None:
            receiver = s["receiver"]
            if not receiver or s["collected"] <= 0:
                notify("Nothing collected for this cycle.", error=True)
                return
            gross = s["collected"]
            fee = min(grp["admin_fee"], gross)
            net = gross - fee
            dlg = ft.AlertDialog(
                modal=True,
                title=ft.Text(f"Disburse Cycle #{s['n']}"),
                content=ft.Text(f"To: {receiver['full_name']}\nGross: {php(gross)}\nFee: {php(fee)}\nNet: {php(net)}"),
            )

            def do_disburse(ev) -> None:
                with db() as conn:
                    conn.execute(
                        """
                        INSERT INTO payouts
                            (group_id, member_id, cycle_number, gross_pot, admin_fee, net_payout, disbursed_at, notes)
                        VALUES (?, ?, ?, ?, ?, ?, ?, '')
                        """,
                        (grp["id"], receiver["id"], s["n"], gross, fee, net, datetime.date.today().isoformat()),
                    )
                    conn.execute("UPDATE members SET payout_received = 1 WHERE id = ?", (receiver["id"],))
                close_overlay(dlg)
                notify(f"Disbursed {php(net)} to {receiver['full_name']}.")
                refresh_all()

            dlg.actions = [
                ft.TextButton("Cancel", on_click=lambda ev: close_overlay(dlg)),
                ft.FilledButton("Confirm", on_click=do_disburse),
            ]
            open_overlay(dlg)

        def undo_disbursement(s: dict) -> None:
            def do_undo() -> None:
                p = s["payout"]
                with db() as conn:
                    conn.execute("DELETE FROM payouts WHERE id = ?", (p["id"],))
                    conn.execute("UPDATE members SET payout_received = 0 WHERE id = ?", (p["member_id"],))
                notify(f"Cycle #{s['n']} undone.")
                refresh_all()

            confirm("Undo payout?", f"Unlock cycle #{s['n']}?", do_undo, yes_label="Undo", danger=True)

        cycle_tiles = []
        for s in stats:
            receiver = s["receiver"]
            p = s["payout"]
            action = (
                ft.OutlinedButton("Undo", on_click=lambda ev, st=s: undo_disbursement(st))
                if p
                else ft.Row(
                    [
                        ft.TextButton("All Paid", on_click=lambda ev, st=s: mark_cycle_all_paid(st)),
                        ft.FilledButton("Disburse", on_click=lambda ev, st=s: open_disburse_dialog(st)),
                    ],
                    spacing=2,
                )
            )
            cycle_tiles.append(
                ft.Container(
                    padding=8,
                    border_radius=8,
                    bgcolor=ft.Colors.GREEN_50 if p else ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(width=1, color=ft.Colors.OUTLINE_VARIANT),
                    content=ft.Row(
                        [
                            ft.Column(
                                [
                                    ft.Text(f"C{s['n']} · {md(s['date'])} · {receiver['full_name'] if receiver else '—'}",
                                            size=12, weight=ft.FontWeight.W_600),
                                    ft.Text(f"{php(s['collected'])} / {php(s['expected'])}" + (f" · ✓ {php(p['net_payout'])}" if p else ""),
                                            size=11),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                            action,
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

        paid_by_member = defaultdict(float)
        for en in entries:
            if en["status"] == "Paid":
                paid_by_member[en["member_id"]] += en["amount"]

        member_tiles = [
            ft.Container(
                padding=8,
                border_radius=8,
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                content=ft.Row(
                    [
                        ft.Text(f"#{m['slot_number']} {m['full_name']} ({member_type_label(m['member_type'])})",
                                size=12, weight=ft.FontWeight.W_600, expand=True),
                        ft.Text(
                            f"{php(paid_by_member[m['id']])} / {php(grp['contribution'] * normalize_cell_share(m['member_type']) * n_cycles)}",
                            size=11,
                        ),
                    ]
                ),
            )
            for m in members
        ]

        return ft.Column(
            [
                ft.FilledButton("Export Matrix CSV", icon=ft.Icons.DOWNLOAD, on_click=export_csv, width=float("inf")),
                ft.Text("Cycles & Payouts", weight=ft.FontWeight.BOLD, size=13),
                ft.Column(cycle_tiles, spacing=6),
                ft.Text("Member Totals", weight=ft.FontWeight.BOLD, size=13),
                ft.Column(member_tiles, spacing=6),
            ],
            spacing=8,
        )

    # ---- navigation / refresh --------------------------------------------- #
    def on_group_selected(e) -> None:
        if e.control.value:
            state["group_id"] = int(e.control.value)
            refresh_all()

    group_dropdown.on_change = on_group_selected

    nav_bar = ft.SegmentedButton(
        selected=["0"],
        allow_multiple_selection=False,
        expand=True,
        segments=[
            ft.Segment(value="0", label=ft.Text("Matrix", size=12), icon=ft.Icon(ft.Icons.GRID_ON, size=16)),
            ft.Segment(value="1", label=ft.Text("Slots", size=12), icon=ft.Icon(ft.Icons.GROUPS, size=16)),
            ft.Segment(value="2", label=ft.Text("Reports", size=12), icon=ft.Icon(ft.Icons.ASSESSMENT, size=16)),
        ],
    )

    def on_nav_change(e) -> None:
        vals = list(e.control.selected or [])
        sel = vals[0] if vals else "0"
        nav_bar.selected = [str(sel)]
        state["tab_index"] = int(sel)
        refresh_all()

    nav_bar.on_change = on_nav_change

    def refresh_all() -> None:
        groups = get_groups()
        group_dropdown.options = [ft.dropdown.Option(str(g["id"]), g["name"]) for g in groups]
        grp = ensure_active_group()
        group_dropdown.value = str(grp["id"]) if grp else None
        nav_bar.selected = [str(state["tab_index"])]

        build_summary_cards(grp)
        tab_content.controls.clear()
        if state["tab_index"] == 0:
            tab_content.controls.append(render_matrix_tab(grp))
        elif state["tab_index"] == 1:
            tab_content.controls.append(render_members_tab(grp))
        else:
            tab_content.controls.append(render_reports_tab(grp))
        page.update()

    header = ft.Column(
        [
            ft.Row(
                [
                    ft.Text("Paluwagan Matrix", size=18, weight=ft.FontWeight.BOLD),
                    ft.Row(
                        [
                            ft.FilledButton("New Batch", icon=ft.Icons.ADD, on_click=open_new_group_dialog),
                            ft.IconButton(
                                icon=ft.Icons.DELETE_OUTLINE,
                                icon_color=ft.Colors.RED_600,
                                on_click=delete_current_group,
                            ),
                        ],
                        spacing=4,
                    ),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            ),
            group_dropdown,
        ],
        spacing=6,
    )

    page.add(header, summary_row, nav_bar, tab_content)
    refresh_all()


if __name__ == "__main__":
    if hasattr(ft, "run"):
        ft.run(main)
    else:
        ft.app(target=main)