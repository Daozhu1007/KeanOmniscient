# Testing the course monitor

[Home](../README.md) · [简体中文](testing.zh.md)

## Offline checks

Run both commands from the repository root with the [dependencies](../requirements.txt) installed.

```powershell
python verify.py
python -m unittest discover -s tests -v
```

These checks use temporary SQLite databases, bundled catalog records and simulated responses. The legacy web check uses a short-lived loopback server. No KeanWISE connection is needed.

| Suite | Coverage |
| --- | --- |
| [Interactive monitor](../tests/test_workspace.py) | Default focus, keyboard navigation, picking across terms, cancellation, confirmation, restart, interval edits, activity grouping, adding and removing sections while running, and stopping. |
| [Catalog and polling](../tests/test_monitor.py) | Guest session reuse, pagination, exact identifiers, 62 sections in batches of 30, 30 and 2, omitted rows, old watches, cooldown and recovery, access refusal and interruptible waits. |
| [CLI and storage](../tests/test_observer.py) | Old databases, event comparisons across scopes, partial results, scheduling, isolated samples, CLI commands and the loopback web view. |
| [Self-checks](../verify.py) | Collector request counts, duplicate pages, access refusal, shared cooldown, database locking and terminal behavior. |

The keyboard tests run in English and Simplified Chinese at 64×22, 80×24, 120×32 and 160×46. To explore manually, run `keanomniscient --sample` or `keanomniscient --sample-dec3 --lang zh`. Both use disposable selections.

## End-to-end checks

Follow the [first-run steps](../README.md#choose-your-sections) with a fresh database. On the next launch, use the same database and press **Enter**. Check that **Ctrl+C** stops polling and another **Ctrl+C** exits. Keep the database path separate from your normal selection when testing.

The Windows package check launched the installed executable from outside the checkout in ConPTY. The following images are captures of the Textual interface.

[Empty](assets/empty.png) · [Picking two sections](assets/picker-en.png) · [Ready](assets/ready.png) · [Running](assets/running.png) · [Historical changes](assets/activity-en.png)

A separate live check on December 15, 2026 searched for `CPS3320` in `2027SPW` and selected W01 and W03 from four results. Two targeted requests returned just those sections. Both remained closed at 0/24. The database recorded four observations and zero changes. The [offline sample](observations.md) supplies real examples of seat and status changes.

## Local timings

```powershell
python tests/benchmark.py data/observations.sqlite3
```

The [benchmark](../tests/benchmark.py) reads the source database in read-only mode and works on a temporary backup. It measures the median of 15 synchronous calls after a warm-up. Rendering and network latency are excluded. The [earlier measurements](benchmark.txt) describe the previous interface.
