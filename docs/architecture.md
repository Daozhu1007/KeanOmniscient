# How a change reaches Activity

[Home](../README.md) · [简体中文](architecture.zh.md)

A course can appear in several searches. KeanOmniscient uses the catalog's section ID to connect observations across searches. A scope is the sorted combination of term, subject and location codes. It determines which sweeps can be compared for coverage.

## Interactive monitoring

1. The [picker](../keanomniscient/screens.py) reads the public terms, searches by term and course number and checks the returned section names. Confirm saves selected sections and the term in a single transaction. The database keeps the numeric section identifiers internal.
2. The [monitor](../keanomniscient/collector_ui.py) and picker share one guest session and take turns making requests. The monitor holds the collector lock while running. The default interval is five seconds. Batches, searches and retries respect the request spacing and persisted cooldown. Access refusal stops the monitor.
3. The [catalog client](../catalog.py) requests up to 30 selected sections at a time using `sectionIds`. It checks pagination, identity and term. An older watch with only a name and term uses a unique local match or a targeted catalog lookup.
4. The [store](../store.py) commits each batch to the existing observation and event tables. The first observation is a baseline. Later observations are compared with the most recent record for the same section. Multiple changes share one event. An omitted section keeps its previous values and is flagged as stale.
5. The [terminal](../keanomniscient/tui.py) displays the selected sections and their most recent events by receipt time, newest first. Unchanged checks update the clock. Language and course selection can change during monitoring.

The standalone `observe` command keeps its [scheduler](../keanomniscient/scheduler.py) for sweeps, aggregate pulses and name-based watch polling. The loopback web view continues to compare consecutive complete sweeps with identical scopes.

## Standalone collector and snapshot metrics

| Field | Interpretation |
| --- | --- |
| Ever seen | Distinct section IDs in all retained observations, including partial runs. |
| Covered | Union of the most recent complete sweep of each scope. A later confirmed absence takes precedence over an older overlapping result. Coverage can include old observations. |
| Seen ≤30m | Distinct IDs observed in the last 30 minutes in any channel that records section data. Watch can refresh a section outside current sweep coverage. |
| Has seats | A positive reported `Available` value. The summary counts covered sections. Seat filters exclude missing entries. |
| Full / Unknown | A nonpositive count is full. A missing count stays unknown. The interface identifies unlimited sections separately. |
| Status / Waitlist | The catalog's status string and count of people waiting. A section can show positive availability while its status remains `Waitlisted`. |
| Pulse | Original scope counts and facets from the first results page. `OpenSections` and `OpenAndWaitlisted` have no guaranteed correspondence to section-level availability. |
| Changes | Section events only. Aggregate Pulse changes remain in the underlying event log and can appear in run totals. |

## Absence and time

**Listed** means the section appeared in a sweep after being absent from the preceding complete sweep of the same scope. **Missing** requires a completed sweep of that scope. An incomplete scan or an unsuccessful watch lookup cannot establish absence. A missing section keeps its older observations. A later observation clears the missing indication.

For an ordinary change, `previous_at` and `observed_at` are the two receipt times. `created_at` records the database write. A missing event uses the sweep finish time and retains the last successful receipt in `previous_at`. For older records the reader recovers the finish time from `created_at` without rewriting the event.

[User guide](guide.md) · [Worked examples](observations.md) · [Tests](testing.md)
