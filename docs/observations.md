# Where the samples came from

[Home](../README.md) · [简体中文](observations.zh.md)

Both samples contain historical responses from the public KeanWISE course catalog. All times on this page use UTC+8 in 2026. The terminal converts the stored timestamps to your computer's time zone. The two samples open in separate temporary databases.

## November 26 and December 1

Run `keanomniscient --sample` to inspect [two complete sweeps](../keanomniscient/samples/cps.json). Their original run IDs make it possible to trace each event back to a page observation.

| Run | Collection window | CPS terms | Observations |
| --- | --- | --- | ---: |
| 4 | Nov 26, 18:40:13–18:41:03 | 2027SP and 2027SPW | 272 |
| 12 | Dec 1, 16:06:25–16:06:38 | 2027SP | 156 |

The first sweep returned 156 sections in 2027SP and 116 in 2027SPW. Every section from the narrower second sweep had a previous observation. The 428 observations represent **272 distinct sections**. Comparing the 156 pairs by section ID produces **40 changes**. The 116 sections outside the second scope have no new observation in this extract.

Two sections regained seats, five lost their last seat, and 11 had a waitlist change. Categories can overlap. The two sections that regained seats show why the status field matters.

| Section | Enrolled | Available | Waitlisted count | Catalog status |
| --- | --- | --- | --- | --- |
| `CPS*4488*01` | 20 → 19 | 0 → 1 | 0 → 0 | Waitlisted → Open |
| `CPS*3498*01` | 20 → 19 | 0 → 1 | 1 → 1 | Waitlisted → Waitlisted |

## December 2

The planned 08:30–09:30 observation never ran. The experiment database contained three watchlist entries and zero runs, observations, pulses or changes. There is no basis for describing what happened when registration reopened that morning.

## December 3

Run `keanomniscient --sample-dec3` for the [independent 2027SPW CPS session](../keanomniscient/samples/dec3.json) collected from 19:07:27 to 19:35:55. Three sweeps of 119 sections and six polls of three sections produced **375 observations**. Three additional Pulse requests recorded scope counts.

The only section change was `CPS*1032*W14`. At 19:17:57 enrollment was 10 and availability was 14. At 19:29:46 enrollment was 9 and availability was 15. Status stayed *Open*. The data cannot narrow the change time beyond these two observations.

Each Pulse reported 119 for `TotalItems`, `OpenSections` and `OpenAndWaitlisted`. In the latest section records, **55** sections had positive availability and **64** had no seats. Open **Activity → Pulses** to compare the two measurements.

## Inspect the evidence

The [sample loader](../keanomniscient/samples.py) lists the allowed columns. Each table begins with its column names. The extracts preserve public section data, timestamps, selected run metadata, changes and Pulse counts. They exclude saved watchlists, personal configuration, response bodies, request headers, cookies and session tokens.

Run `keanomniscient --sample doctor` or `keanomniscient --sample-dec3 doctor` for row counts. The [offline tests](../tests/test_observer.py) compare the stored changes with the observations. Earlier notes in Chinese describe the [November investigation](../RESEARCH.md) and [December design decisions](../FINDINGS.md).
