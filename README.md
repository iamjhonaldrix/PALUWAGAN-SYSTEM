# Paluwagan

A mobile-first Paluwagan (rotating savings and credit association) tracker built with Python and Flet, backed by local SQLite storage for offline-first weekly payment tracking, fractional share support, payout scheduling, CSV imports, optional proof attachments, and cycle reports.

## Download

👉 **[Click here to download the Android APK (v1.0.0 — arm64-v8a)](https://github.com/iamjhonaldrix/PALUWAGAN-SYSTEM/releases/download/v1.0.0/app-arm64-v8a-release.apk)**

> Need a different ABI or want to inspect all release files? Browse the [Latest Releases page](https://github.com/iamjhonaldrix/PALUWAGAN-SYSTEM/releases/latest).

### Android Installation
1. Download the `.apk` on your Android device using the link above.
2. Open the file from your browser download notification or the **Files** app.
3. Grant **Install from unknown sources** for your browser or file manager if prompted, then tap **Install**.
4. If upgrading from an older build and the launcher icon does not refresh, uninstall the previous version first.

---

## Features
- **Weekly Tracker (`Simple`):** Review `NOT PAID THIS WEEK` and `PAID THIS WEEK` lists per cycle, confirm payments with `Paid · Confirm`, and tap a member card surface to attach optional proof files (stored under `proofs/`).
- **Slot & Payout Scheduling (`Slots`):** Add, reorder, swap, or shuffle payout slots with Full (`1`), Half (`1/2`), and Quarter (`1/4`) member shares and automatic payout dates.
- **CSV Bulk Import & Export:** Import rosters (`Number,Name` or `Number,Name,Type,Contact`) from CSV files and export cycle summaries from **Reports**.
- **Cycle Disbursement & Reports (`Reports`):** Mark cycles paid, disburse net payouts after admin fees, undo locks when needed, and inspect per-member totals.
- **Offline-First Storage:** Persists batches, members, payment entries, and payouts locally in `paluwagan.db` (SQLite) with no internet requirement.
- **Custom App Icon & Splash:** Uses `assets/icon.png` and `assets/splash_android.png` via `assets_dir="assets"` in `main.py`.

---

## Run Locally (Desktop / Development)

### Prerequisites
- Python 3.10+
- Flet (`pip install flet`)

### Setup & Run
```bash
git clone https://github.com/iamjhonaldrix/PALUWAGAN-SYSTEM.git
cd PALUWAGAN-SYSTEM
pip install flet
python main.py
```

---

## Build Android APK

```bash
flet build apk --project "Paluwagan" --split-per-abi --android-adaptive-icon-background "#0D6E6E"
```

The compiled ARM64 APK is generated at `build/apk/app-arm64-v8a-release.apk`.