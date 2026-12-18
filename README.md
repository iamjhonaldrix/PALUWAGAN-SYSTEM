# Paluwagan Matrix

A mobile-first Paluwagan (rotating savings and credit association) management system built with Python and Flet, backed by local SQLite storage for offline-first slot tracking, payment matrices, cycle summaries, and CSV imports.

## Download

👉 **[Click here to download the Android APK (v1.0.0)](https://github.com/iamjhonaldrix/PALUWAGAN-SYSTEM/releases/download/v1.0.0/app-arm64-v8a-release.apk)**

> If you built a universal APK without `--split-per-abi` or want to view all available assets, check the [Latest Releases page](https://github.com/iamjhonaldrix/PALUWAGAN-SYSTEM/releases/latest).

### Android Installation
1. Tap the download link above on your Android phone.
2. Open the downloaded `.apk` file from your browser or **Files** app.
3. If prompted, allow **Install from unknown sources** for your browser or file manager, then tap **Install**.

---

## Features
* **Matrix Grid Tracking:** View and toggle member payment statuses per cycle, supporting Full (`1`), Half (`1/2`), and Quarter (`1/4`) slot shares.
* **Member & Slot Management:** Add, edit, and organize payout numbers, member names, share fractions, and auto-calculated payout schedules.
* **CSV Bulk Import:** Import member lists (`Number,Name` or `Number,Name,Type`) directly from a CSV file.
* **Offline-First Storage:** Stores all batches, slots, and cell records locally in `paluwagan.db` (SQLite) with zero internet dependency.

---

## Run Locally (Desktop / Development)

### Prerequisites
* Python 3.10+
* Flet (`pip install flet`)

### Setup & Run
```bash
git clone [https://github.com/iamjhonaldrix/PALUWAGAN-SYSTEM.git](https://github.com/iamjhonaldrix/PALUWAGAN-SYSTEM.git)
cd PALUWAGAN-SYSTEM
pip install flet
python main.py