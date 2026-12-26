import calendar
import csv
import datetime
import io
import os
import random
import shutil
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

import flet as ft

APP_DIR = Path(__file__).resolve().parent
DB_PATH = APP_DIR / "paluwagan.db"
PROOFS_DIR = APP_DIR / "proofs"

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
# Date / cycle logic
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
# Formatting & Messenger summary helpers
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


def format_short_date_mmddyy(date_str: str) -> str:
    """'2026-05-31' -> '05-31-26'"""
    try:
        dt = datetime.date.fromisoformat((date_str or "").strip()[:10])
        return dt.strftime("%m-%d-%y")
    except ValueError:
        return (date_str or "").strip()


def format_header_date(today: datetime.date | None = None) -> str:
    """'Dec.26,26'"""
    d = today or datetime.date.today()
    month_abbr = d.strftime("%b") + ("." if d.month != 5 else "")
    return f"{month_abbr}{d.day},{d.strftime('%y')}"


def build_messenger_payment_list(
    grp,
    members,
    entries,
    payout_slot_number: int | None = None,
    today: datetime.date | None = None,
) -> str:
    """Loop through all members, mark Paid (✅) or Unpaid (❌), and format for Messenger."""
    paid_by_member = defaultdict(bool)
    for e in entries:
        if e["status"] == "Paid":
            paid_by_member[e["member_id"]] = True

    header_date = format_header_date(today)
    lines = [f"Over all list of payment's as of today,{header_date}"]
    if payout_slot_number:
        lines.append(f"   👉#{payout_slot_number}🥰")

    for m in members:
        slot = int(m["slot_number"])
        mark = "✅" if paid_by_member[m["id"]] else "❌"
        clean_name = (m["full_name"] or "").strip().replace(" ", "")
        pdate_raw = m["payout_date"] or compute_payout_date(
            grp["start_date"], slot, grp["frequency"]
        )
        pdate = format_short_date_mmddyy(pdate_raw)
        lines.append(f"{mark}{slot}.{clean_name}={pdate}")
        if payout_slot_number and slot == payout_slot_number:
            lines.append("     (SASAHOD)")

    return "\n".join(lines)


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
    PROOFS_DIR.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS profile (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                display_name TEXT NOT NULL DEFAULT 'Paluwagan Manager'
            );
            INSERT OR IGNORE INTO profile (id, display_name) VALUES (1, 'Paluwagan Manager');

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
                proof_path TEXT DEFAULT '',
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
        m_cols = {r[1] for r in conn.execute("PRAGMA table_info(members)").fetchall()}
        if "member_type" not in m_cols:
            conn.execute("ALTER TABLE members ADD COLUMN member_type REAL NOT NULL DEFAULT 1.0;")

        e_cols = {r[1] for r in conn.execute("PRAGMA table_info(matrix_entries)").fetchall()}
        if "proof_path" not in e_cols:
            conn.execute("ALTER TABLE matrix_entries ADD COLUMN proof_path TEXT DEFAULT '';")


def get_profile_name() -> str:
    with db() as conn:
        row = conn.execute("SELECT display_name FROM profile WHERE id = 1").fetchone()
        return (row["display_name"] if row else "Paluwagan Manager").strip() or "Paluwagan Manager"


def set_profile_name(name: str) -> str:
    cleaned = (name or "").strip() or "Paluwagan Manager"
    with db() as conn:
        conn.execute(
            """
            INSERT INTO profile (id, display_name) VALUES (1, ?)
            ON CONFLICT(id) DO UPDATE SET display_name = excluded.display_name
            """,
            (cleaned,),
        )
    return cleaned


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


def upsert_entry(
    grp,
    member_id: int,
    week_date: str,
    frac: float,
    status: str,
    method: str,
    ref: str,
    proof_path: str = "",
    conn=None,
):
    frac = normalize_cell_share(frac)
    amount = grp["contribution"] * frac if status == "Paid" else 0.0
    sql = """
        INSERT INTO matrix_entries
            (group_id, member_id, week_date, share_fraction, amount, status, payment_method, reference_no, proof_path)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(group_id, member_id, week_date) DO UPDATE SET
            share_fraction = excluded.share_fraction,
            amount = excluded.amount,
            status = excluded.status,
            payment_method = excluded.payment_method,
            reference_no = excluded.reference_no,
            proof_path = excluded.proof_path
    """
    params = (grp["id"], member_id, week_date, frac, amount, status, method, ref, proof_path or "")
    if conn is not None:
        conn.execute(sql, params)
    else:
        with db() as c:
            c.execute(sql, params)


# --------------------------------------------------------------------------- #
# Cycle / payout calculations
# --------------------------------------------------------------------------- #
def cycle_stats(grp, members, entries, payouts) -> list[dict]:
    """One dict per cycle: date, receiver (slot n), collected vs expected, payout record."""
    dates = generate_cycle_dates(grp["start_date"], len(members), grp["frequency"])
    by_slot = {m["slot_number"]: m for m in members}
    expected = sum(grp["contribution"] * normalize_member_type(m["member_type"]) for m in members)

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
# UI (bottom nav: Home, Slots, Reports, Profile + bottom-aligned Exit)      #
# --------------------------------------------------------------------------- #
def main(page: ft.Page) -> None:
    init_db()

    page.title = "Paluwagan"
    page.theme_mode = ft.ThemeMode.LIGHT
    page.theme = ft.Theme(color_scheme_seed=ft.Colors.TEAL, use_material3=True)
    page.padding = 0
    page.scroll = ft.ScrollMode.AUTO

    # Hide Android status bar (time/battery) and bottom navigation bar (Back/Home/Tabs)
    try:
        page.window.full_screen = True
        page.window.frameless = True
        page.window.prevent_close = True
    except Exception:
        pass

    state = {
        "group_id": None,
        "tab_index": 0,  # 0: Home, 1: Slots, 2: Reports, 3: Profile
        "selected_cycle_n": None,
        "picker_mode": "csv",  # "csv" | "proof"
        "pending_proof_callback": None,
    }

    # ---- overlay & exit helpers -------------------------------------------- #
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

    async def do_exit_app() -> None:
        try:
            if hasattr(page, "window") and hasattr(page.window, "destroy"):
                res = page.window.destroy()
                if hasattr(res, "__await__"):
                    await res
                os._exit(0)
            if hasattr(page, "window") and hasattr(page.window, "close"):
                res = page.window.close()
                if hasattr(res, "__await__"):
                    await res
                os._exit(0)
        except Exception:
            pass
        os._exit(0)

    def open_exit_dialog(e=None) -> None:
        confirm(
            "Exit Paluwagan?",
            "Close the app now?",
            lambda: page.run_task(do_exit_app),
            yes_label="Exit",
            danger=True,
        )

    def on_window_event(e) -> None:
        ev_type = getattr(e, "data", None) or getattr(e, "type", None)
        if str(ev_type).lower().endswith("close"):
            open_exit_dialog()

    try:
        if hasattr(page, "window") and hasattr(page.window, "on_event"):
            page.window.on_event = on_window_event
    except Exception:
        pass

    async def copy_messenger_list(
        grp,
        members,
        entries,
        payout_slot_number: int | None = None,
    ) -> None:
        if not members:
            notify("No members to copy.", error=True)
            return

        text = build_messenger_payment_list(
            grp,
            members,
            entries,
            payout_slot_number=payout_slot_number,
        )

        copied = False
        if hasattr(page, "set_clipboard"):
            try:
                res = page.set_clipboard(text)
                if hasattr(res, "__await__"):
                    await res
                copied = True
            except Exception:
                copied = False

        msg_tf = ft.TextField(
            value=text,
            multiline=True,
            min_lines=10,
            max_lines=16,
            dense=True,
        )
        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Payment List", size=15),
            content=ft.Column([msg_tf], tight=True, width=330),
        )

        async def copy_again(ev) -> None:
            payload = msg_tf.value or ""
            if hasattr(page, "set_clipboard"):
                try:
                    res = page.set_clipboard(payload)
                    if hasattr(res, "__await__"):
                        await res
                    notify("Copied to clipboard.")
                    return
                except Exception:
                    pass
            notify("Select all & copy manually from the box.", error=True)

        dlg.actions = [
            ft.TextButton("Close", on_click=lambda ev: close_overlay(dlg)),
            ft.FilledButton("Copy Again", icon=ft.Icons.COPY, on_click=copy_again),
        ]
        open_overlay(dlg)
        if copied:
            notify("Messenger list copied to clipboard.")

    def ensure_active_group():
        groups = get_groups()
        if not groups:
            state["group_id"] = None
            return None
        ids = [g["id"] for g in groups]
        if state["group_id"] not in ids:
            state["group_id"] = groups[0]["id"]
            state["selected_cycle_n"] = None
        with db() as conn:
            return conn.execute("SELECT * FROM groups WHERE id = ?", (state["group_id"],)).fetchone()

    group_dropdown = ft.Dropdown(label="Batch", expand=True, dense=True)
    summary_row = ft.ResponsiveRow(run_spacing=6, spacing=6)
    tab_content = ft.Column(spacing=10)

    # ---- CSV & Proof file picker helpers ---------------------------------- #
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

    def save_proof_file(picked_file, prefix: str = "proof") -> str:
        PROOFS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        orig_name = Path(getattr(picked_file, "name", None) or getattr(picked_file, "path", None) or "proof.jpg").name
        safe_orig = "".join(ch if ch.isalnum() or ch in {".", "_", "-"} else "_" for ch in orig_name)
        dest = PROOFS_DIR / f"{prefix}_{stamp}_{safe_orig}"

        raw_bytes = getattr(picked_file, "bytes", None)
        if raw_bytes:
            dest.write_bytes(bytes(raw_bytes))
            return str(dest)

        path_val = getattr(picked_file, "path", None)
        if path_val and Path(path_val).exists():
            shutil.copy2(path_val, dest)
            return str(dest)

        raise ValueError("Could not read selected proof file.")

    def handle_picked_files(files) -> None:
        if not files:
            return
        mode = state["picker_mode"]
        if mode == "proof":
            cb = state["pending_proof_callback"]
            state["pending_proof_callback"] = None
            if cb:
                try:
                    saved_path = save_proof_file(files[0])
                    cb(saved_path)
                except Exception as exc:
                    notify(f"Proof upload failed: {exc}", error=True)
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

    file_picker = ft.FilePicker()
    if hasattr(file_picker, "on_result"):
        file_picker.on_result = on_picker_result
    if hasattr(page, "services") and file_picker not in page.services:
        page.services.append(file_picker)

    async def open_csv_storage_picker(e=None) -> None:
        if not ensure_active_group():
            notify("Create a batch first.", error=True)
            return
        state["picker_mode"] = "csv"
        state["pending_proof_callback"] = None
        if hasattr(file_picker, "pick_files"):
            try:
                res = file_picker.pick_files(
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
                    res = file_picker.pick_files(allow_multiple=False, allowed_extensions=["csv"])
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

    async def open_proof_picker(on_saved) -> None:
        state["picker_mode"] = "proof"
        state["pending_proof_callback"] = on_saved
        exts = ["png", "jpg", "jpeg", "webp", "pdf"]
        if hasattr(file_picker, "pick_files"):
            try:
                res = file_picker.pick_files(
                    allow_multiple=False,
                    allowed_extensions=exts,
                    with_data=True,
                )
                if hasattr(res, "__await__"):
                    files = await res
                    handle_picked_files(files)
                return
            except TypeError:
                try:
                    res = file_picker.pick_files(allow_multiple=False)
                    if hasattr(res, "__await__"):
                        files = await res
                        handle_picked_files(files)
                    return
                except Exception as exc:
                    notify(f"Could not open proof picker: {exc}", error=True)
                    return
            except Exception as exc:
                notify(f"Could not open proof picker: {exc}", error=True)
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
                state["selected_cycle_n"] = None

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
            state["selected_cycle_n"] = None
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

    # ---- Home tab (weekly tracker) ----------------------------------------- #
    def render_home_tab(grp) -> ft.Control:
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

        valid_cycles = {s["n"] for s in stats}
        if state["selected_cycle_n"] not in valid_cycles:
            state["selected_cycle_n"] = now_idx if now_idx in valid_cycles else 1

        active_stat = next((s for s in stats if s["n"] == state["selected_cycle_n"]), stats[0])
        active_date = active_stat["date"]
        active_cycle_no = active_stat["n"]
        receiver = active_stat["receiver"]

        def cycle_locked(cycle_no: int) -> bool:
            if cycle_no in payouts:
                notify(f"Cycle #{cycle_no} is disbursed. Undo in Reports to edit.", error=True)
                return True
            return False

        def open_proof_sheet(member, week_date: str, cycle_no: int, existing_rec) -> None:
            if cycle_locked(cycle_no):
                return

            cur_share = str(normalize_cell_share(existing_rec["share_fraction"] if existing_rec else member["member_type"]))
            cur_method = (existing_rec["payment_method"] if existing_rec else None) or "GCash"
            cur_ref = (existing_rec["reference_no"] if existing_rec else "") or ""
            proof_state = {"path": (existing_rec["proof_path"] if existing_rec and "proof_path" in existing_rec.keys() else "") or ""}

            share_dd = ft.Dropdown(
                label="Share (1, 1/2, or 1/4)",
                value=cur_share,
                dense=True,
                options=[
                    ft.dropdown.Option(k, f"{lbl} ({php(grp['contribution'] * mult)})")
                    for k, lbl, mult in CELL_SHARE_OPTIONS
                ],
            )
            method_dd = ft.Dropdown(
                label="Method",
                value=cur_method,
                dense=True,
                options=[ft.dropdown.Option(m) for m in PAYMENT_METHODS],
            )
            ref_tf = ft.TextField(label="Ref / Notes (optional)", value=cur_ref, dense=True)
            proof_label = ft.Text(
                Path(proof_state["path"]).name if proof_state["path"] else "No proof attached (optional)",
                size=11,
                color=ft.Colors.TEAL_800 if proof_state["path"] else ft.Colors.ON_SURFACE_VARIANT,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
                expand=True,
            )

            def on_proof_saved(saved_path: str) -> None:
                proof_state["path"] = saved_path
                proof_label.value = Path(saved_path).name
                proof_label.color = ft.Colors.TEAL_800
                notify("Proof attached.")
                page.update()

            def clear_proof(ev) -> None:
                proof_state["path"] = ""
                proof_label.value = "No proof attached (optional)"
                proof_label.color = ft.Colors.ON_SURFACE_VARIANT
                page.update()

            dlg = ft.AlertDialog(
                modal=True,
                title=ft.Text(f"#{member['slot_number']} {member['full_name']} · {md(week_date)}", size=15),
            )

            def save_paid(ev) -> None:
                frac = normalize_cell_share(float(share_dd.value or member["member_type"]))
                upsert_entry(
                    grp, member["id"], week_date, frac, "Paid",
                    method_dd.value or "GCash", (ref_tf.value or "").strip(), proof_path=proof_state["path"],
                )
                close_overlay(dlg)
                notify(f"Confirmed Paid: {member['full_name']} ({md(week_date)})")
                refresh_all()

            def mark_unpaid(ev) -> None:
                frac = normalize_cell_share(float(share_dd.value or member["member_type"]))
                upsert_entry(
                    grp, member["id"], week_date, frac, "Unpaid",
                    method_dd.value or "GCash", (ref_tf.value or "").strip(), proof_path=proof_state["path"],
                )
                close_overlay(dlg)
                notify(f"Marked Unpaid: {member['full_name']} ({md(week_date)})")
                refresh_all()

            dlg.content = ft.Column(
                [
                    share_dd,
                    method_dd,
                    ref_tf,
                    ft.Container(
                        padding=8,
                        border_radius=8,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                        border=ft.Border.all(width=1, color=ft.Colors.OUTLINE_VARIANT),
                        content=ft.Column(
                            [
                                ft.Row(
                                    [
                                        ft.Icon(ft.Icons.UPLOAD_FILE, size=18, color=ft.Colors.TEAL_700),
                                        proof_label,
                                    ],
                                    spacing=6,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                ft.Row(
                                    [
                                        ft.OutlinedButton(
                                            "Upload Proof (Optional)",
                                            icon=ft.Icons.IMAGE,
                                            on_click=lambda ev: page.run_task(open_proof_picker, on_proof_saved),
                                        ),
                                        ft.TextButton(
                                            "Remove",
                                            on_click=clear_proof,
                                            disabled=not bool(proof_state["path"]),
                                        ),
                                    ],
                                    spacing=4,
                                ),
                            ],
                            spacing=6,
                        ),
                    ),
                ],
                tight=True,
                width=310,
                spacing=8,
            )
            dlg.actions = [
                ft.TextButton("Mark Unpaid", on_click=mark_unpaid),
                ft.TextButton("Cancel", on_click=lambda ev: close_overlay(dlg)),
                ft.FilledButton("Confirm Paid", icon=ft.Icons.CHECK, on_click=save_paid),
            ]
            open_overlay(dlg)

        def confirm_paid_action(member, week_date: str, cycle_no: int, existing_rec) -> None:
            if cycle_locked(cycle_no):
                return
            frac = normalize_cell_share(existing_rec["share_fraction"] if existing_rec else member["member_type"])
            amt = grp["contribution"] * frac
            proof_path = (existing_rec["proof_path"] if existing_rec and "proof_path" in existing_rec.keys() else "") or ""

            def do_confirm() -> None:
                upsert_entry(
                    grp, member["id"], week_date, frac, "Paid",
                    (existing_rec["payment_method"] if existing_rec else None) or "GCash",
                    (existing_rec["reference_no"] if existing_rec else "") or "",
                    proof_path=proof_path,
                )
                notify(f"Confirmed Paid: {member['full_name']} ({php(amt)})")
                refresh_all()

            confirm(
                "Confirm Payment",
                f"Mark #{member['slot_number']} {member['full_name']} as PAID ({php(amt)}) for Cycle #{cycle_no} ({md(week_date)})?",
                do_confirm,
                yes_label="Confirm Paid",
            )

        paid_members, unpaid_members = [], []
        paid_total = unpaid_total = 0.0

        for m in members:
            rec = entry_map.get((m["id"], active_date))
            expected_amt = grp["contribution"] * normalize_cell_share(m["member_type"])
            if rec and rec["status"] == "Paid":
                paid_members.append((m, rec))
                paid_total += rec["amount"]
            else:
                unpaid_members.append((m, rec, expected_amt))
                unpaid_total += expected_amt

        total_members = len(members)
        paid_cnt = len(paid_members)
        unpaid_cnt = len(unpaid_members)
        progress_val = (paid_cnt / total_members) if total_members > 0 else 0.0

        cycle_dropdown = ft.Dropdown(
            value=str(active_cycle_no),
            dense=True,
            expand=True,
            options=[
                ft.dropdown.Option(
                    str(s["n"]),
                    f"Cycle {s['n']} · {md(s['date'])}" + (" (Current)" if s["n"] == now_idx else ""),
                )
                for s in stats
            ],
        )

        def on_cycle_picked(ev) -> None:
            if ev.control.value:
                state["selected_cycle_n"] = int(ev.control.value)
                refresh_all()

        cycle_dropdown.on_change = on_cycle_picked

        def step_cycle(delta: int) -> None:
            target_n = max(1, min(len(stats), active_cycle_no + delta))
            if target_n != active_cycle_no:
                state["selected_cycle_n"] = target_n
                refresh_all()

        cycle_selector_row = ft.Row(
            [
                ft.IconButton(icon=ft.Icons.CHEVRON_LEFT, disabled=active_cycle_no <= 1, on_click=lambda ev: step_cycle(-1)),
                cycle_dropdown,
                ft.IconButton(icon=ft.Icons.CHEVRON_RIGHT, disabled=active_cycle_no >= len(stats), on_click=lambda ev: step_cycle(1)),
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        progress_ring = ft.Stack(
            width=72,
            height=72,
            alignment=ft.Alignment.CENTER,
            controls=[
                ft.ProgressRing(
                    value=progress_val, width=68, height=68, stroke_width=8,
                    color=ft.Colors.GREEN_600, bgcolor=ft.Colors.RED_200,
                ),
                ft.Text(f"{int(round(progress_val * 100))}%", size=13, weight=ft.FontWeight.BOLD),
            ],
        )

        recipient_text = (
            f"Payout Recipient: #{receiver['slot_number']} {receiver['full_name']}"
            if receiver else "Payout Recipient: —"
        )

        overview_card = ft.Container(
            padding=12,
            border_radius=12,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(width=1, color=ft.Colors.OUTLINE_VARIANT),
            content=ft.Column(
                [
                    ft.Row(
                        [
                            progress_ring,
                            ft.Column(
                                [
                                    ft.Text(f"{paid_cnt} / {total_members} Paid", size=18, weight=ft.FontWeight.BOLD),
                                    ft.Text(f"Collected: {php(paid_total)} / {php(active_stat['expected'])}", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ft.Text(recipient_text, size=11, weight=ft.FontWeight.W_600, color=ft.Colors.TEAL_800),
                                ],
                                spacing=2,
                                expand=True,
                            ),
                        ],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.ResponsiveRow(
                        [
                            ft.Container(
                                col={"xs": 6}, padding=10, border_radius=10,
                                bgcolor=ft.Colors.GREEN_50, border=ft.Border.all(width=1, color=ft.Colors.GREEN_300),
                                content=ft.Column(
                                    [
                                        ft.Row(
                                            [
                                                ft.Icon(ft.Icons.CHECK_CIRCLE, color=ft.Colors.GREEN_700, size=15),
                                                ft.Text(f"PAID ({paid_cnt})", size=11, weight=ft.FontWeight.BOLD, color=ft.Colors.GREEN_900),
                                            ],
                                            spacing=4,
                                        ),
                                        ft.Text(php(paid_total), size=15, weight=ft.FontWeight.BOLD, color=ft.Colors.GREEN_900),
                                    ],
                                    spacing=2,
                                ),
                            ),
                            ft.Container(
                                col={"xs": 6}, padding=10, border_radius=10,
                                bgcolor=ft.Colors.RED_50, border=ft.Border.all(width=1, color=ft.Colors.RED_300),
                                content=ft.Column(
                                    [
                                        ft.Row(
                                            [
                                                ft.Icon(ft.Icons.CANCEL, color=ft.Colors.RED_700, size=15),
                                                ft.Text(f"NOT PAID ({unpaid_cnt})", size=11, weight=ft.FontWeight.BOLD, color=ft.Colors.RED_900),
                                            ],
                                            spacing=4,
                                        ),
                                        ft.Text(php(unpaid_total), size=15, weight=ft.FontWeight.BOLD, color=ft.Colors.RED_900),
                                    ],
                                    spacing=2,
                                ),
                            ),
                        ],
                        spacing=8,
                        run_spacing=8,
                    ),
                    ft.OutlinedButton(
                        "Copy Messenger List",
                        icon=ft.Icons.COPY,
                        width=float("inf"),
                        on_click=lambda ev: page.run_task(
                            copy_messenger_list, grp, members, entries, active_cycle_no
                        ),
                    ),
                ],
                spacing=10,
            ),
        )

        def build_member_status_card(m, rec, is_paid: bool, amount_val: float, share_txt: str) -> ft.Control:
            is_payout_slot = m["slot_number"] == active_cycle_no
            has_proof = bool(rec and "proof_path" in rec.keys() and rec["proof_path"])

            sub_parts = [f"Share: {share_txt}"]
            if is_payout_slot:
                sub_parts.append("★ Payout")
            if has_proof:
                sub_parts.append("Proof attached")

            surface_content = ft.Row(
                [
                    ft.Container(
                        width=32,
                        height=32,
                        border_radius=8,
                        bgcolor=ft.Colors.AMBER_100 if is_payout_slot else ft.Colors.SURFACE_CONTAINER_HIGH,
                        alignment=ft.Alignment.CENTER,
                        content=ft.Text(f"#{m['slot_number']}", size=11, weight=ft.FontWeight.BOLD),
                    ),
                    ft.Column(
                        [
                            ft.Text(
                                m["full_name"],
                                size=13,
                                weight=ft.FontWeight.W_600,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            ft.Text(
                                " · ".join(sub_parts),
                                size=10,
                                color=ft.Colors.TEAL_800 if has_proof else (ft.Colors.AMBER_900 if is_payout_slot else ft.Colors.ON_SURFACE_VARIANT),
                            ),
                        ],
                        spacing=1,
                        expand=True,
                    ),
                    ft.Text(php(amount_val), size=12, weight=ft.FontWeight.BOLD),
                    ft.Icon(ft.Icons.UPLOAD_FILE, size=16, color=ft.Colors.TEAL_700 if has_proof else ft.Colors.GREY_500),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )

            if is_paid:
                action_btn = ft.OutlinedButton(
                    "Paid ✓",
                    on_click=lambda ev, mem=m, r=rec: open_proof_sheet(mem, active_date, active_cycle_no, r),
                )
            else:
                action_btn = ft.FilledButton(
                    "Paid · Confirm",
                    icon=ft.Icons.CHECK_CIRCLE_OUTLINE,
                    on_click=lambda ev, mem=m, r=rec: confirm_paid_action(mem, active_date, active_cycle_no, r),
                )

            return ft.Container(
                padding=8,
                border_radius=10,
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                border=ft.Border.all(
                    width=1,
                    color=ft.Colors.GREEN_300 if is_paid else ft.Colors.RED_200,
                ),
                content=ft.Column(
                    [
                        ft.Container(
                            padding=ft.Padding.symmetric(horizontal=4, vertical=2),
                            border_radius=8,
                            on_click=lambda ev, mem=m, r=rec: open_proof_sheet(mem, active_date, active_cycle_no, r),
                            content=surface_content,
                        ),
                        ft.Row(
                            [
                                ft.Text(
                                    "Tap card surface for optional proof upload",
                                    size=10,
                                    color=ft.Colors.ON_SURFACE_VARIANT,
                                    expand=True,
                                ),
                                action_btn,
                            ],
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=6,
                ),
            )

        unpaid_cards = [
            build_member_status_card(
                m, rec=rec, is_paid=False, amount_val=exp_amt,
                share_txt=share_label(rec["share_fraction"] if rec else m["member_type"]),
            )
            for m, rec, exp_amt in unpaid_members
        ]

        paid_cards = [
            build_member_status_card(
                m, rec=rec, is_paid=True, amount_val=rec["amount"],
                share_txt=share_label(rec["share_fraction"]),
            )
            for m, rec in paid_members
        ]

        return ft.Column(
            [
                cycle_selector_row,
                overview_card,
                ft.Row(
                    [
                        ft.Icon(ft.Icons.CIRCLE, color=ft.Colors.RED_600, size=10),
                        ft.Text(f"NOT PAID THIS WEEK ({unpaid_cnt})", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.RED_900),
                    ],
                    spacing=6,
                ),
                ft.Column(
                    unpaid_cards if unpaid_cards else [ft.Text("Everyone has paid for this cycle!", size=12, color=ft.Colors.GREEN_800)],
                    spacing=6,
                ),
                ft.Row(
                    [
                        ft.Icon(ft.Icons.CIRCLE, color=ft.Colors.GREEN_600, size=10),
                        ft.Text(f"PAID THIS WEEK ({paid_cnt})", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.GREEN_900),
                    ],
                    spacing=6,
                ),
                ft.Column(
                    paid_cards if paid_cards else [ft.Text("No payments recorded yet for this cycle.", size=12, color=ft.Colors.ON_SURFACE_VARIANT)],
                    spacing=6,
                ),
            ],
            spacing=8,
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
                                    ft.Text(
                                        m["full_name"],
                                        weight=ft.FontWeight.W_600,
                                        size=13,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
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
        now_idx = current_cycle_index(stats)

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
                    proof_path = (rec["proof_path"] if rec and "proof_path" in rec.keys() else "") or ""
                    upsert_entry(
                        grp, m["id"], s["date"],
                        rec["share_fraction"] if rec else m["member_type"],
                        "Paid",
                        (rec["payment_method"] if rec else None) or "GCash",
                        (rec["reference_no"] if rec else "") or "",
                        proof_path=proof_path,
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
                                    ft.Text(
                                        f"C{s['n']} · {md(s['date'])} · {receiver['full_name'] if receiver else '—'}",
                                        size=12,
                                        weight=ft.FontWeight.W_600,
                                    ),
                                    ft.Text(
                                        f"{php(s['collected'])} / {php(s['expected'])}"
                                        + (f" · ✓ {php(p['net_payout'])}" if p else ""),
                                        size=11,
                                    ),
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
                        ft.Text(
                            f"#{m['slot_number']} {m['full_name']} ({member_type_label(m['member_type'])})",
                            size=12,
                            weight=ft.FontWeight.W_600,
                            expand=True,
                        ),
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
                ft.FilledButton(
                    "Copy Messenger List",
                    icon=ft.Icons.COPY,
                    on_click=lambda ev: page.run_task(
                        copy_messenger_list, grp, members, entries, state["selected_cycle_n"] or now_idx
                    ),
                    width=float("inf"),
                ),
                ft.OutlinedButton("Export CSV", icon=ft.Icons.DOWNLOAD, on_click=export_csv, width=float("inf")),
                ft.Text("Cycles & Payouts", weight=ft.FontWeight.BOLD, size=13),
                ft.Column(cycle_tiles, spacing=6),
                ft.Text("Member Totals", weight=ft.FontWeight.BOLD, size=13),
                ft.Column(member_tiles, spacing=6),
            ],
            spacing=8,
        )

    # ---- Profile tab (Name + Edit Name + bottom-aligned Exit App) ---------- #
    def open_edit_name_dialog(e=None) -> None:
        current_name = get_profile_name()
        name_tf = ft.TextField(
            label="Display Name",
            value=current_name,
            autofocus=True,
            dense=True,
        )
        dlg = ft.AlertDialog(modal=True, title=ft.Text("Edit Name"))

        def save_name(ev) -> None:
            saved = set_profile_name(name_tf.value or "")
            close_overlay(dlg)
            notify(f"Updated name to '{saved}'.")
            refresh_all()

        dlg.content = ft.Column([name_tf], tight=True, width=300)
        dlg.actions = [
            ft.TextButton("Cancel", on_click=lambda ev: close_overlay(dlg)),
            ft.FilledButton("Save", icon=ft.Icons.CHECK, on_click=save_name),
        ]
        open_overlay(dlg)

    def render_profile_tab(grp) -> ft.Control:
        profile_name = get_profile_name()

        edit_name_btn = ft.OutlinedButton(
            "Edit Name",
            icon=ft.Icons.EDIT,
            width=float("inf"),
            on_click=open_edit_name_dialog,
        )

        exit_btn = ft.FilledButton(
            "Exit App",
            icon=ft.Icons.EXIT_TO_APP,
            width=float("inf"),
            style=ft.ButtonStyle(bgcolor=ft.Colors.RED_700, color=ft.Colors.WHITE),
            on_click=open_exit_dialog,
        )

        return ft.Column(
            [
                ft.Card(
                    margin=0,
                    content=ft.Container(
                        padding=14,
                        content=ft.Column(
                            [
                                ft.Row(
                                    [
                                        ft.CircleAvatar(
                                            bgcolor=ft.Colors.TEAL_700,
                                            color=ft.Colors.WHITE,
                                            content=ft.Icon(ft.Icons.PERSON),
                                        ),
                                        ft.Text(
                                            profile_name,
                                            size=16,
                                            weight=ft.FontWeight.BOLD,
                                            expand=True,
                                        ),
                                    ],
                                    spacing=10,
                                ),
                                edit_name_btn,
                            ],
                            spacing=12,
                        ),
                    ),
                ),
                ft.Container(expand=True),
                exit_btn,
            ],
            spacing=12,
            expand=True,
        )

    # ---- navigation / refresh (bottom NavigationBar) ----------------------- #
    def on_group_selected(e) -> None:
        if e.control.value:
            state["group_id"] = int(e.control.value)
            state["selected_cycle_n"] = None
            refresh_all()

    group_dropdown.on_change = on_group_selected

    def on_bottom_nav_change(e) -> None:
        state["tab_index"] = int(e.control.selected_index or 0)
        refresh_all()

    page.navigation_bar = ft.NavigationBar(
        selected_index=0,
        on_change=on_bottom_nav_change,
        destinations=[
            ft.NavigationBarDestination(
                icon=ft.Icons.HOME_OUTLINED,
                selected_icon=ft.Icons.HOME,
                label="Home",
            ),
            ft.NavigationBarDestination(
                icon=ft.Icons.LIST_ALT_OUTLINED,
                selected_icon=ft.Icons.LIST_ALT,
                label="Slots",
            ),
            ft.NavigationBarDestination(
                icon=ft.Icons.BAR_CHART_OUTLINED,
                selected_icon=ft.Icons.BAR_CHART,
                label="Reports",
            ),
            ft.NavigationBarDestination(
                icon=ft.Icons.PERSON_OUTLINE,
                selected_icon=ft.Icons.PERSON,
                label="Profile",
            ),
        ],
    )

    header = ft.Column(
        [
            ft.Row(
                [
                    ft.Text("Paluwagan", size=18, weight=ft.FontWeight.BOLD),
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

    root_column = ft.Column([header, summary_row, tab_content], spacing=10)
    root_container = ft.Container(padding=10, content=root_column)
    root_body = ft.SafeArea(content=root_container)

    def refresh_all() -> None:
        groups = get_groups()
        group_dropdown.options = [ft.dropdown.Option(str(g["id"]), g["name"]) for g in groups]
        grp = ensure_active_group()
        group_dropdown.value = str(grp["id"]) if grp else None
        page.navigation_bar.selected_index = state["tab_index"]

        build_summary_cards(grp)
        tab_content.controls.clear()
        if state["tab_index"] == 0:
            page.scroll = ft.ScrollMode.AUTO
            root_body.expand = False
            root_container.expand = False
            root_column.expand = False
            tab_content.expand = False
            tab_content.controls.append(render_home_tab(grp))
        elif state["tab_index"] == 1:
            page.scroll = ft.ScrollMode.AUTO
            root_body.expand = False
            root_container.expand = False
            root_column.expand = False
            tab_content.expand = False
            tab_content.controls.append(render_members_tab(grp))
        elif state["tab_index"] == 2:
            page.scroll = ft.ScrollMode.AUTO
            root_body.expand = False
            root_container.expand = False
            root_column.expand = False
            tab_content.expand = False
            tab_content.controls.append(render_reports_tab(grp))
        else:
            page.scroll = None
            root_body.expand = True
            root_container.expand = True
            root_column.expand = True
            tab_content.expand = True
            tab_content.controls.append(render_profile_tab(grp))
        page.update()

    page.add(root_body)
    refresh_all()


if __name__ == "__main__":
    if hasattr(ft, "run"):
        ft.run(main, assets_dir="assets")
    else:
        ft.app(target=main, assets_dir="assets")