# KeanOmniscient

**English** · [简体中文](README.zh.md)

Watch the KeanWISE sections you care about from a terminal. See seats, waitlists and catalog status together, with the latest changes underneath. The monitor reads the [public catalog](https://kean-ss.colleague.elluciancloud.com/Student/Courses) without signing in. It never registers you for a class.

![The monitor shows three selected sections and how their seats, enrollment and status changed](docs/assets/activity-en.png)

## Install and run

With Python 3.10 or later and [uv](https://docs.astral.sh/uv/), run these commands from the repository root.

```powershell
uv tool install --python 3.10 .
keanomniscient
```

If the command is missing, check that the directory printed by `uv tool dir --bin` is on PATH. To run from source, use `python -m pip install -r requirements.txt` followed by `python omniscient.py`.

## Choose your sections

1. Press **Enter** on **Edit Courses**. The first visit loads the public terms.
2. Choose a term. Type a course number such as `CPS3320` and press **Enter**. You can also enter `3320` or a full section name like `CPS*3320*W01`.
3. Use **↑↓** and **Space** to check one or more sections. You can change terms and search again without losing your picks.
4. Press **Tab** from the list to reach **Confirm**, then **Enter**. Press **Enter** on **Start**.

![Selecting W01 and W03 for Python Programming in Spring 2027 Wenzhou](docs/assets/picker-en.png)

**Next time, run `keanomniscient` and press Enter.** The selection, last term and interval are saved locally.

## While monitoring

- **Edit Courses** updates the running selection. Clear the search box to review all picks. **Esc** cancels edits. Removing the last section stops monitoring.
- **Interval** defaults to 5 seconds. Select the value, enter a whole number of at least 5 and press **Enter**. Requests are serial, with up to 30 sections per batch. Large selections, searches and server cooldowns can extend the time between checks.
- **Ctrl+C** stops monitoring. When idle, **Ctrl+C** exits. **Ctrl+Q** stops and exits. **Ctrl+L** switches languages on the main screen.

**Seats** shows reported availability over capacity. A positive count can coexist with *Waitlisted*. The first observation establishes a baseline. Later checks show net differences at local receipt time. A brief change between two checks may go unseen.

## Try it offline

```powershell
keanomniscient --sample
keanomniscient --sample-dec3 --lang zh
```

The two sample modes let you explore real historical changes and edit a temporary selection. Live polling is disabled in both. The default language is English. Use `keanomniscient --lang zh` for the Chinese monitor.

[User guide and CLI commands](docs/guide.md) · [Architecture](docs/architecture.md) · [Sample data](docs/observations.md) · [Testing](docs/testing.md)
