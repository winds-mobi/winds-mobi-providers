## What this changes

<!-- A short description of the change and why. -->

## New provider

<!-- Adding a new provider? Fill in this section. Otherwise, delete it. -->

### Data source scorecard

<!-- See docs/provider-rating.md for how to score each line. Give the evidence: links, counts, measured requests. -->

| Criterion | Evidence | Points |
|---|---|---|
| **Licence and permission** (0–4, 0 is a blocker) | <!-- link to the licence, or how the owner gave permission --> | |
| **Stations** (0–3), new to winds.mobi | <!-- how many stations with wind, minus those already on winds.mobi --> | |
| **Requests** (−2 to +2) per run | <!-- e.g. "1 request for all 160 stations" --> | |
| **Freshness** (0–1) | <!-- e.g. "10-minute readings, published ~5 min late" --> | |
| **Stability** (−1 to +1) | <!-- official API / undocumented JSON / HTML scraping --> | |
| **Wind data** (−1 to 0) | <!-- average, direction and gust available? --> | |
| **Flying-site coverage** (0 to +2) | <!-- which take-off or landing areas does it cover? --> | |
| **Total** (clamped to 0–10) | | |

### Checklist

- [ ] The provider is added to `run_scheduler.py`
- [ ] API keys come from `settings.py` and `compose.yaml`, never from the code, and don't end up in URLs or logs
- [ ] Units are explicit (`Q_(value, ureg....)`), including pressure
- [ ] Each station links to a public page (not an API endpoint that needs a key)
- [ ] Tests for the parsing (`tests/<provider>_test.py`)
- [ ] I ran the provider once against the real source
