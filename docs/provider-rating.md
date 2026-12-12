# Rating a new data source

Every new provider adds a data source to winds.mobi. Before we integrate one, we rate it with the scorecard below, so
that every source is judged the same way. Please fill the scorecard in your pull request: the
[pull request template](../.github/pull_request_template.md) has a copy.

The scheme was first used for the Canadian sources in
[#180](https://github.com/winds-mobi/winds-mobi-providers/issues/180) and proposed as the standard in
[#185](https://github.com/winds-mobi/winds-mobi-providers/issues/185).

## The gate: licence

winds.mobi shows the data publicly, to everyone, for free. If the licence or the owner doesn't allow that, nothing else
matters and the provider can't be merged.

## Core score (0–10)

| Criterion | Points | How |
|---|---|---|
| **Licence and permission** | 0–4 | **4**: an open licence that covers our use (e.g. CC BY 4.0), and we meet its conditions (attribution, no endorsement, …) · **3**: written permission from the owner · **1–2**: permission offered but not confirmed in writing, or unclear terms · **0**: none, or the terms forbid our use. **Blocker.** |
| **Stations** | 0–3 | Stations with wind that are **new** to winds.mobi, i.e. not already there through another provider (e.g. METAR): **0**: under 20 · **1**: 20–99 · **2**: 100–499 · **3**: 500+ |
| **Requests** | −2 to +2 | HTTP requests per run: **+2**: a handful for all stations (bulk API) · **+1**: a few per batch of stations · **−1**: one per station · **−2**: more than one per station |
| **Freshness** | 0–1 | How often readings come, including the publishing delay: **1**: every 20 minutes or better · **0.5**: about hourly (up to 90 minutes) · **0**: less often |

## Adjustments

Add these to the core score, then clamp the total to 0–10.

| Adjustment | Points | How |
|---|---|---|
| **Stability** | −1 to +1 | **+1**: an official, documented or versioned API or feed · **0**: undocumented JSON · **−1**: scraping HTML pages, which break silently when the page changes |
| **Wind data** | −1 to 0 | **−0.5**: no gust · **−0.5**: no direction, or only the gust's direction |
| **Flying-site coverage** | 0 to +2 | **+1** or **+2**: the stations fill a gap at a known take-off or landing area. A single well-placed station can matter more than 100 in the lowlands. |

## Reading the score

- **7 or more**: welcome. Merge once the code review is done.
- **4 to 6.5**: worth it, but first fix what lowers the score (often the request pattern).
- **Under 4**, or the licence gate fails: we don't integrate it.

These thresholds are advice, not hard rules. The maintainers decide.

## Examples

| Source | Licence | Stations | Requests | Freshness | Adjustments | Score |
|---|---|---|---|---|---|---|
| ECCC, Canada | 4: ECCC open licence | 3: 760 new | +2: ~5 per run | 0.5 | stability +1 | **10** |
| ANM, Romania | 4: CC BY 4.0 | 2: 160 | +2: 1 per run | 0.5 | stability +1, no gust −0.5 | **9** |
| Grafcan, Canary Islands | 4: CC BY 4.0 | 1: 57 | −2: 2 per station | 1 | stability +1 | **5** |
| Avalanche Canada | 0: needs written consent | 1 | −1: 1 per station | 0.5 | | **blocked** |

## Writing the scorecard

For each criterion, give the points **and the evidence**: a link to the licence or the owner's message, how you counted
the stations, and how many requests one run makes (measure it if you can). That lets a reviewer check the score in a
few minutes.
