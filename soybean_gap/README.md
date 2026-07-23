# Soybean production vs. nearby crush-capacity gap map

County-level choropleth of the **lower 48**. For each county:

```
gap_bu = county soybean production (bu)
         - total annual crush capacity of every plant within RADIUS_MILES
           of the county centroid
```

A **positive** gap = the county grows more soybeans than nearby plants can
process, so beans must leave the area. Positive gap is shaded white→red (deeper
red = larger gap). Zero/negative gap counties are "served" (white / very pale).
Counties with **no soybean production** render **gray** (no data) — never white —
so low production is never mistaken for a small gap.

`RADIUS_MILES` is a variable at the top of the script and is printed on the map,
because the radius choice decides which counties turn red.

## Run it

```bash
pip install pandas requests geopandas matplotlib shapely
export NASS_API_KEY=your-key        # free, see below
python soybean_crush_gap.py
```

Outputs: `soybean_gap_by_county.png`, `soybean_gap_by_county.csv`
(`fips, county, state, production_bu, nearby_capacity_bu, gap_bu`), and it reads
`plants.csv`.

## Data sources

1. **Production** — USDA NASS Quick Stats API (`SOYBEANS` / `PRODUCTION` / `BU`
   / `COUNTY`, most recent full year). Requires a **free** API key:
   <https://quickstats.nass.usda.gov/api> → "Request an API key". The script
   **stops** if the key is missing rather than fabricating numbers.
2. **Crush capacity** — `plants.csv`, a **manually compiled** table (weakest
   input; see caveats in that file's rows and below).
3. **County geometry** — US Census TIGER cartographic boundaries
   (`cb_2023_us_county_500k`); falls back to a public FIPS-keyed GeoJSON mirror
   (`raw.githubusercontent.com/plotly/datasets`) if Census is unreachable.

Distances use a projected CRS (NAD83 / Conus Albers, EPSG:5070, meters) — not
degree math. The red ramp is **quantile-capped at the 97.5th percentile** of
positive gaps so a single outlier county doesn't wash out the map.

## What ran in the build environment (2026-07-23)

This was built in a sandbox whose egress policy **blocked** the two primary data
hosts. Confirmed via the proxy status endpoint:

| Host | Purpose | Result |
|------|---------|--------|
| `quickstats.nass.usda.gov` | NASS production | **403 blocked** (and no API key set) |
| `www2.census.gov` / `api.census.gov` | TIGER county geometry | **403 blocked** |
| `nominatim.openstreetmap.org` | geocoding | **403 blocked** |
| `raw.githubusercontent.com` | GeoJSON geometry mirror | reachable (used) |

So the real red **gap map could not be produced here** — production is
unavailable and the script (correctly) refused to invent it. What was produced:

- `plants.csv` — the compiled crush table (real deliverable).
- `soybean_gap_by_county.csv` — every lower-48 county with a real
  `nearby_capacity_bu`; `production_bu` and `gap_bu` left **blank** (no data).
- `pipeline_preview_crush_coverage.png` — a clearly-labeled **preview** that
  colors counties by crush-capacity *coverage* only (blue, "NOT the gap"),
  proving the geometry / distance / plant-overlay pipeline works. It is **not**
  the gap map. Supply a NASS key on a network that can reach NASS and the same
  script emits `soybean_gap_by_county.png`.

## Honesty caveats

- `plants.csv` was compiled **from memory of public sources** (ASA crush
  updates, NOPA, company/state-board sites) and **not** verified against the
  live ASA source this session (blocked). Every capacity is a recalled
  approximation flagged `capacity_confidence=low`; uncertain plants are flagged
  in `status`/`notes` rather than dropped. Counted capacity totals **~2.07 B
  bu/yr across 50 plants**, below the ~2.5 B national figure — the shortfall is
  honest incompleteness (plants I couldn't confidently name), **not** padded.
- Plant coordinates are **city-centroid approximations** (geocoding was
  blocked). A few-mile error is negligible against a 100-mile radius.
- Great Falls, MT is a **canola/flax** region; it will look "served" on a
  soybean map and must not be read as a soybean gap (noted in the map caption).
