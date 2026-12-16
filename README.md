<p align="center"><img src="assets/logo.png" width="128" alt="KeanOmniscient logo"></p>
<h1 align="center">KeanOmniscient</h1>

KeanOmniscient (KO) is an open-source course catalog monitor for KeanWISE Self-Service.
Look up sections and watch seats, enrollment, waitlists and catalog status.
KO reads the [public course catalog](https://kean-ss.colleague.elluciancloud.com/Student/Courses) without signing in and never registers you for a class.
The Windows app has an English and a Simplified Chinese interface.

<p align="center"><img src="docs/screenshots/v1.0.0-monitor.png" width="900" alt="KeanOmniscient v1.0.0 Course Monitor showing two CPS3320 sections and the observation log"></p>

## Download

Get the Windows x64 build from the [latest release](../../releases/latest). Both
downloads include Python and Qt and require Windows 10 version 1809 or later.

| Download | What to run |
| --- | --- |
| Portable | Run `KeanOmniscient_v1.0.0_Portable.exe` directly. |
| Setup | Run `KeanOmniscient_v1.0.0_Setup.exe` for a Start menu shortcut, optional desktop shortcut, and uninstaller. |

Both builds use the same [application data folder](#application-data).

## Using the desktop app

1. Click **Add courses**. If you already have a list, click **Edit courses**.
2. Choose a term, type `CPS3320` and press Enter. A number like `3320` or a full section name like `CPS*3320*W01` also works.
3. Check the sections you want. Your picks stay selected across searches and terms. Click **Show selected** to review or remove picks. Click **OK** to save or press **Esc** to discard edits.
4. Click **Start monitoring**. The next time you open the app, your sections, last term and interval will be ready.

<p align="center"><img src="docs/screenshots/v1.0.0-picker.png" width="900" alt="KeanOmniscient v1.0.0 course picker with CPS3320 search results for Spring 2027 Wenzhou"></p>

Startup loads local records only. Check the **Last checked** time for freshness. The first observation establishes a baseline. You can edit the list while monitoring. Removing the last section stops the monitor. Stopping or closing the app lets any request in progress finish.

### Read the results

| Field | What it shows |
| --- | --- |
| **Seats / Cap.** | Availability and capacity as reported by the catalog. A section with seats can still be *Waitlisted*. |
| **Enrolled** | Enrollment reported with the last observation. |
| **Waitlist** | Waitlisted count reported with the last observation. |
| **Status** | Catalog availability status, or **Not returned** when the last response omitted the section. Previous values stay on screen. |
| **Observation log** | Batch results and net changes between observations, timestamped when the response arrived locally. Changes that reverse between checks can go unseen. |
| **History** | Individual observations by page. Double-click a section to open its history directly. |

The **Check interval** defaults to 5 seconds, the minimum. Requests run serially with up to 30 sections per batch. Searches, multiple batches and server cooldowns can extend the interval. **Auto-scroll**, **Copy** and **Clear** affect the log display only; history stays in the local database.

Press **Ctrl+L** or choose **English** / **简体中文** from the **⋯** menu to switch languages.

<details>
<summary>Observation history</summary>

<img src="docs/screenshots/v1.0.0-history.png" width="900" alt="KeanOmniscient v1.0.0 history dialog with per-observation records">

</details>

## Application data

On Windows, KO stores data under `%LOCALAPPDATA%\KeanOmniscient` by default.
Set `KEANOMNISCIENT_DB` to override the database path.

| Path | Contents |
| --- | --- |
| `observations.sqlite3` | Observations, change events, scans, watchlist and settings. |
| `ko-settings.ini` | Interface language. |

Inside a source checkout, `dist\KeanOmniscient.exe` shares `data\observations.sqlite3` with the source application. A standalone copy uses the per-user folder. Copying the executable does not copy your history. Only one collector may run against a database at a time. Keep the folder private.

## How it works

The desktop app uses PyQt6 and QFluentWidgets. A Qt worker thread owns the asyncio loop, the guest `requests` session and all SQLite access. The course picker and the monitor share that one session and take turns making requests. Each request is spaced by at least the configured gap.

The catalog client reads the public Ellucian catalog with a guest verification token. Searches use the catalog's term, subject or keyword filters and check every returned section name. Monitoring requests up to 30 selected sections per batch by section ID. Each response is committed to SQLite immediately; the store compares the new values with the latest observation for the same section and writes an event when enrollment, seats, waitlist or status changes. An omitted section keeps its previous values and is marked **Not returned**. HTTP 403 stops monitoring; rate limits and transient failures enter a persisted cooldown.

- [Architecture notes](docs/architecture.md)
- [Windows build and source notes](docs/Windows-Build.md)

## Command line

The same observer core is available without the desktop app. The CLI needs Python 3.10 or later and `requirements.txt`.

```powershell
python -m pip install -r requirements.txt
python omniscient.py catalog
python omniscient.py collect --term 2027SPW --subject CPS
python omniscient.py watch --add "CPS*3320*W01" --term 2027SPW
python omniscient.py observe --term 2027SPW --subject CPS --sweep-interval 1800 --pulse-interval 300 --watch-interval 120
```

`--db PATH` selects a database. `doctor` checks database and collector health. `serve` opens the legacy loopback-only web view. The individual collectors default to one pass; `--rounds 0` continues until interrupted. See `python omniscient.py --help`.

## Run from source

On Windows, run these from the repository root with 64-bit Python 3.10 or later.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-desktop.txt
.\.venv\Scripts\python.exe desktop.py
```

To build the Portable executable:

```powershell
.\.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm KeanOmniscient.spec
```

The output is `dist\KeanOmniscient.exe`. See the [Windows build notes](docs/Windows-Build.md) for packaging and licenses. Run the tests with `python -m pytest tests -q` and `python verify.py`.

Use KO with your own account and follow your institution's rules on automated requests. The software comes without a warranty.

Original project code is [MIT-licensed](LICENSE). The Windows builds include GPL-licensed Qt bindings and widgets. See the [binary licensing and upstream sources](docs/Windows-Build.md#source-and-licenses).

Maintained by Limitime. [GitHub](https://github.com/Daozhu1007) · [Bilibili](https://space.bilibili.com/477852567)
