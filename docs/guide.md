# Using KeanOmniscient

[Home](../README.md) · [简体中文](guide.zh.md)

## Main screen

Start with `keanomniscient`. Opening the terminal reads local data. **Edit Courses** retrieves the public terms. Use **Tab** or **Shift+Tab** to move between controls, or click them. On the main screen **← →** switches buttons.

In the picker, move from Course to Term with **↑** or **Shift+Tab**. Press **Enter** to open the list, select with **↑↓** and confirm with **Enter**. Search accepts `CPS3320`, `CPS 3320`, `CPS*3320`, `CPS-3320`, `3320` and complete section names. Search results are limited to the chosen term.

Use **Space** to select or deselect a row. Clearing the input lists selections across terms. **Confirm** saves the entire selection. **Esc** closes the picker without saving. A new selection takes effect on the next request. An in-flight request may finish first.

The monitor checks only selected sections. A guest session starts on first use and requests are spaced by at least five seconds. For 31–60 sections each pass needs two batches. Selecting a longer Interval slows the checks. **Activity** shows the 100 most recent changes for selected sections plus recent session starts and stops. Use **Tab** to reach the feed and **Page Up**, **Page Down** or **Home** to scroll.

## Local data

`--db PATH` overrides `KEANOMNISCIENT_DB`. A source checkout or editable installation otherwise uses `data/observations.sqlite3`. A regular installation uses the per-user KeanOmniscient data directory. Selections, the last term, the interval and observations belong to that database.

`--sample` and `--sample-dec3` each create a fresh temporary database. The interactive demo starts with three example sections and searches the bundled records only. Use `--sample term --once` for a plain snapshot of the full sample. [Data sources](observations.md)

## Standalone commands

The following commands remain available outside the interactive monitor. `watch --add`, `watch --list` and `watch --remove` use the same local selection. The other examples below contact the public catalog.

```powershell
keanomniscient catalog
keanomniscient collect --term 2027SPW --subject CPS
keanomniscient pulse --term 2027SPW --subject CPS
keanomniscient watch --add 'CPS*3962*W01' --term 2027SPW
keanomniscient watch --list
keanomniscient watch --poll
keanomniscient observe --term 2027SPW --subject CPS --sweep-interval 1800 --pulse-interval 300 --watch-interval 120
```

The individual collectors default to one pass. Set `--rounds 0` for continuous collection. The example `observe` intervals apply only to its own scheduler. `term --once` and redirected output print a plain snapshot. `serve` runs the legacy read-only view on the loopback interface.

## Troubleshooting

- **No changes**. Look for the last check time. The first observation for a section establishes a baseline. Unchanged responses update the time.
- **Stale or unavailable**. A response omitted a selected section. Known values remain visible until a fresh observation arrives.
- **Cooldown**. The program waits until the retry deadline. HTTP 403 stops the session. Check access before restarting.
- **Database in use**. Stop the collector in the terminal where it was started. One database supports one active collector.
- **Interrupted run**. Inspect with `keanomniscient doctor`. Once the collector has stopped, `doctor --repair` can mark stale runs as failed while retaining committed observations.
