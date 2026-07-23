#!/usr/bin/env python3
"""
County-level choropleth of the gap between soybean production and nearby
soybean-crush capacity.

    gap_bu[county] = production_bu[county]
                     - (sum of annual crush capacity of every plant whose
                        location is within RADIUS_MILES of the county centroid)

A POSITIVE gap = the county grows more soybeans than nearby plants can process,
so those beans must leave the area. Positive gap is shaded red (deeper = larger).
Counties with zero/negative gap are "served" and render white / very pale.
Counties with no soybean production are rendered GRAY (no data), never white, so
low production is never mistaken for a small gap.

Data sources (public, cited in the map footer):
  1. Production: USDA NASS Quick Stats API  (needs a free API key; see below).
  2. Crush capacity: plants.csv, a MANUALLY compiled table (see the header
     comment in that file). Treat it as the weakest input.
  3. County geometry: US Census TIGER/cartographic county boundaries, with a
     public FIPS-keyed GeoJSON mirror as a fallback.

HARD RULES honored by this script:
  * It never invents or estimates a production or capacity number to fill a
    hole. If NASS is unreachable or a key is missing, it STOPS and tells you.
  * Withheld/missing production ("(D)", absent county) is kept missing and the
    county is marked no-data, not treated as served.

Run:
    export NASS_API_KEY=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
    python soybean_crush_gap.py
"""

import os
import sys
import io
import zipfile

import numpy as np
import pandas as pd
import requests

# ---------------------------------------------------------------------------
# CONFIG BLOCK  (change these)
# ---------------------------------------------------------------------------
RADIUS_MILES = 100          # trucking radius used for "nearby" crush capacity.
                            # This choice decides which counties turn red; it is
                            # printed on the map so the assumption is stated.

NASS_YEAR = None            # None = auto-detect the most recent full year with
                            # county SOYBEANS PRODUCTION data. Or set e.g. 2024.

# If production data cannot be fetched, the default behavior is to STOP (the
# honest thing). Set this True to instead render a clearly-labeled PREVIEW that
# shows only crush-capacity coverage + plant locations (production shown as
# no-data). The preview is NOT the gap map.
ALLOW_PREVIEW_WITHOUT_PRODUCTION = False

HERE = os.path.dirname(os.path.abspath(__file__))
PLANTS_CSV      = os.path.join(HERE, "plants.csv")
OUT_PNG         = os.path.join(HERE, "soybean_gap_by_county.png")
OUT_CSV         = os.path.join(HERE, "soybean_gap_by_county.csv")
PREVIEW_PNG     = os.path.join(HERE, "pipeline_preview_crush_coverage.png")

# Cartographic constants
CONUS_ALBERS = "EPSG:5070"   # NAD83 / Conus Albers, meters -> real distances
WGS84        = "EPSG:4326"
METERS_PER_MILE = 1609.344

# Sources / attribution (the month/year of the crush-capacity compilation)
CRUSH_COMPILED_LABEL = "American Soybean Association and state processor sources (Jul 2026)"

# Four reference markers requested (name, lat, lon)
REFERENCE_MARKERS = [
    ("Crookston, MN",    47.7743, -96.6081),
    ("Bluffton, IN",     40.7384, -85.1716),
    ("Greenwood, MS",    33.5162, -90.1795),
    ("Great Falls, MT",  47.5053, -111.3008),
]

# Lower-48 filter: drop AK/HI/territories
NON_CONUS_STATE_FIPS = {"02", "15", "60", "66", "69", "72", "78"}

STATE_FIPS_TO_ABBR = {
    "01":"AL","04":"AZ","05":"AR","06":"CA","08":"CO","09":"CT","10":"DE",
    "11":"DC","12":"FL","13":"GA","16":"ID","17":"IL","18":"IN","19":"IA",
    "20":"KS","21":"KY","22":"LA","23":"ME","24":"MD","25":"MA","26":"MI",
    "27":"MN","28":"MS","29":"MO","30":"MT","31":"NE","32":"NV","33":"NH",
    "34":"NJ","35":"NM","36":"NY","37":"NC","38":"ND","39":"OH","40":"OK",
    "41":"OR","42":"PA","44":"RI","45":"SC","46":"SD","47":"TN","48":"TX",
    "49":"UT","50":"VT","51":"VA","53":"WA","54":"WV","55":"WI","56":"WY",
}


# ---------------------------------------------------------------------------
# 1. PRODUCTION  (USDA NASS Quick Stats)
# ---------------------------------------------------------------------------
def fetch_nass_production(year):
    """Return a DataFrame [fips, production_bu] for county soybean production,
    or raise RuntimeError with a clear message. Never fabricates values."""
    key = os.environ.get("NASS_API_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "No NASS_API_KEY found.\n"
            "  USDA NASS Quick Stats requires a free API key.\n"
            "  Get one here:  https://quickstats.nass.usda.gov/api  (click 'Request an API key')\n"
            "  Then:  export NASS_API_KEY=your-key-here  and re-run.\n"
            "  I will not fabricate production numbers to work around this."
        )

    base = "https://quickstats.nass.usda.gov/api/api_GET/"

    def query(y):
        params = {
            "key": key,
            "commodity_desc": "SOYBEANS",
            "statisticcat_desc": "PRODUCTION",
            "unit_desc": "BU",
            "agg_level_desc": "COUNTY",
            "year": str(y),
            "format": "JSON",
        }
        r = requests.get(base, params=params, timeout=60)
        if r.status_code == 400:
            # NASS returns 400 with an error message when a query has 0 rows
            return None
        r.raise_for_status()
        return r.json().get("data", [])

    # Auto-detect most recent full year if not pinned.
    candidate_years = [year] if year else list(range(2025, 2014, -1))
    data = None
    used_year = None
    for y in candidate_years:
        try:
            rows = query(y)
        except requests.RequestException as e:
            raise RuntimeError(
                f"NASS Quick Stats API unreachable ({e}).\n"
                "  In this environment quickstats.nass.usda.gov is blocked by the egress policy.\n"
                "  Run where the host is reachable, or ask an admin to allow-list it.\n"
                "  I will not substitute another/mirror source for the cited NASS data."
            )
        if rows:
            data, used_year = rows, y
            break
    if not data:
        raise RuntimeError("NASS returned no county soybean PRODUCTION rows for the tried years.")

    df = pd.DataFrame(data)
    # Build 5-digit FIPS from state + county fips codes.
    df["state_fips_code"] = df["state_fips_code"].astype(str).str.zfill(2)
    df["county_code"] = df["county_code"].astype(str).str.zfill(3)
    # Drop combined/other-county pseudo-records (county_code 998/999) - flagged, not silently.
    combined = df["county_code"].isin(["998", "999"])
    if combined.any():
        print(f"  NASS: dropping {int(combined.sum())} combined/'other county' pseudo-records "
              f"(county_code 998/999) - their production is not mappable to a single FIPS.")
    df = df[~combined].copy()
    df["fips"] = df["state_fips_code"] + df["county_code"]

    # Value: string with commas; withheld = "(D)" / "(Z)" etc -> keep MISSING, never 0.
    def parse_val(v):
        s = str(v).replace(",", "").strip()
        if s.startswith("(") or s == "" or s.upper() == "NA":
            return np.nan
        try:
            return float(s)
        except ValueError:
            return np.nan
    df["production_bu"] = df["Value"].map(parse_val)

    withheld = df["production_bu"].isna().sum()
    if withheld:
        print(f"  NASS: {withheld} counties have withheld/blank values (e.g. '(D)') "
              f"- kept as NO DATA, not zero.")

    out = df.groupby("fips", as_index=False)["production_bu"].sum(min_count=1)
    print(f"  NASS: {len(out)} counties with a production record for year {used_year}.")
    return out, used_year


# ---------------------------------------------------------------------------
# 2. COUNTY GEOMETRY  (Census TIGER primary, GeoJSON mirror fallback)
# ---------------------------------------------------------------------------
def load_counties():
    import geopandas as gpd

    # Primary: Census cartographic boundary shapefile (TIGER/GENZ).
    census_url = "https://www2.census.gov/geo/tiger/GENZ2023/shp/cb_2023_us_county_500k.zip"
    try:
        r = requests.get(census_url, timeout=90)
        r.raise_for_status()
        zf = zipfile.ZipFile(io.BytesIO(r.content))
        tmp = os.path.join(HERE, "_census_counties")
        zf.extractall(tmp)
        shp = [f for f in os.listdir(tmp) if f.endswith(".shp")][0]
        g = gpd.read_file(os.path.join(tmp, shp))
        g = g.rename(columns={"GEOID": "fips", "NAME": "county", "STATEFP": "state_fips"})
        print("  Geometry: loaded Census TIGER cb_2023 county boundaries.")
    except Exception as e:
        print(f"  Geometry: Census TIGER unreachable ({type(e).__name__}). "
              f"Falling back to public FIPS-keyed GeoJSON mirror.")
        gj_url = "https://raw.githubusercontent.com/plotly/datasets/master/geojson-counties-fips.json"
        r = requests.get(gj_url, timeout=90)
        r.raise_for_status()
        g = gpd.read_file(io.BytesIO(r.content))
        # This mirror keys the FIPS as the feature id.
        if "id" in g.columns:
            g["fips"] = g["id"].astype(str)
        else:
            g["fips"] = (g["STATE"].astype(str).str.zfill(2)
                         + g["COUNTY"].astype(str).str.zfill(3))
        g = g.rename(columns={"NAME": "county"})
        g["state_fips"] = g["fips"].str[:2]
        print("  Geometry: loaded FIPS-keyed county GeoJSON mirror "
              "(raw.githubusercontent.com/plotly/datasets).")

    g = g[~g["state_fips"].isin(NON_CONUS_STATE_FIPS)].copy()
    g["state"] = g["state_fips"].map(STATE_FIPS_TO_ABBR)
    g = g.set_crs(WGS84, allow_override=True).to_crs(CONUS_ALBERS)
    g = g[["fips", "county", "state", "geometry"]].reset_index(drop=True)
    return g


# ---------------------------------------------------------------------------
# 3. PLANTS
# ---------------------------------------------------------------------------
def load_plants():
    p = pd.read_csv(PLANTS_CSV, dtype={"state": str})
    missing_coord = p["lat"].isna() | p["lon"].isna()
    if missing_coord.any():
        # HARD RULE: do not invent coordinates. Report and stop.
        raise RuntimeError(
            f"{int(missing_coord.sum())} plant(s) in plants.csv have no lat/lon and "
            "geocoding is unavailable (nominatim blocked). Add coordinates or remove them; "
            "I will not guess locations."
        )
    operating = p[p["capacity_bu_per_year"].notna()].copy()
    total_cap = operating["capacity_bu_per_year"].sum()
    print(f"  Plants: {len(p)} rows in plants.csv; "
          f"{len(operating)} with a capacity value used in the analysis.")
    print(f"  Plants: total counted capacity = {total_cap:,.0f} bu/yr "
          f"({total_cap/1e9:.2f}B) - sanity-check vs ~2.5B national.")
    n_flagged = (operating["status"].astype(str).str.lower() != "operating").sum()
    print(f"  Plants: {n_flagged} counted plants carry an uncertain/flagged status "
          "(see 'status'/'notes' columns).")
    return p, operating, total_cap


# ---------------------------------------------------------------------------
# 4. NEARBY CAPACITY via real distance (projected CRS, meters)
# ---------------------------------------------------------------------------
def compute_nearby_capacity(counties_gdf, operating_plants, radius_miles):
    import geopandas as gpd
    from shapely.geometry import Point

    # County centroids in the same projected CRS -> distances in meters.
    cent = counties_gdf.geometry.centroid
    cx = cent.x.to_numpy()
    cy = cent.y.to_numpy()

    plants_g = gpd.GeoDataFrame(
        operating_plants.copy(),
        geometry=[Point(xy) for xy in zip(operating_plants["lon"], operating_plants["lat"])],
        crs=WGS84,
    ).to_crs(CONUS_ALBERS)
    px = plants_g.geometry.x.to_numpy()
    py = plants_g.geometry.y.to_numpy()
    cap = plants_g["capacity_bu_per_year"].to_numpy(dtype=float)

    radius_m = radius_miles * METERS_PER_MILE
    nearby = np.zeros(len(cx))
    # ~3100 counties x ~50 plants -> tiny; do it in a simple vectorized loop.
    for i in range(len(cx)):
        d2 = (px - cx[i]) ** 2 + (py - cy[i]) ** 2
        nearby[i] = cap[d2 <= radius_m ** 2].sum()
    return nearby


# ---------------------------------------------------------------------------
# 5. RENDER
# ---------------------------------------------------------------------------
def render_map(gdf, year, radius_miles, all_plants, operating_plants,
               preview=False):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import LinearSegmentedColormap, Normalize
    from matplotlib.lines import Line2D

    fig, ax = plt.subplots(1, 1, figsize=(16, 10), dpi=200)
    ax.set_axis_off()

    gray = "#d9d9d9"          # no soybean data
    served = "#f7f7f7"        # grows soy but near enough crush (gap <= 0)
    edge = "#9aa0a6"

    if not preview:
        pos = gdf["gap_bu"].where(gdf["gap_bu"] > 0)
        # Cap the ramp at the 97.5th percentile of POSITIVE gaps so a single
        # outlier county does not wash out the map. (Quantile-capped scale.)
        cap_val = np.nanpercentile(pos.dropna(), 97.5) if pos.notna().any() else 1.0
        cmap = LinearSegmentedColormap.from_list("whitered", ["#ffffff", "#fff5f0",
                        "#fcbba1", "#fb6a4a", "#de2d26", "#a50f15", "#67000d"])
        norm = Normalize(vmin=0, vmax=cap_val)

        # Layer 1: no-data counties (no production record) -> gray
        gdf[gdf["production_bu"].isna()].plot(ax=ax, color=gray, edgecolor=edge, linewidth=0.1)
        # Layer 2: served (production present, gap <= 0) -> very pale
        served_mask = gdf["production_bu"].notna() & (gdf["gap_bu"] <= 0)
        gdf[served_mask].plot(ax=ax, color=served, edgecolor=edge, linewidth=0.1)
        # Layer 3: positive gap -> white->red ramp
        red_mask = gdf["production_bu"].notna() & (gdf["gap_bu"] > 0)
        gdf[red_mask].plot(ax=ax, column="gap_bu", cmap=cmap, norm=norm,
                           edgecolor=edge, linewidth=0.1)

        sm = plt.cm.ScalarMappable(cmap=cmap, norm=norm)
        cbar = fig.colorbar(sm, ax=ax, fraction=0.03, pad=0.01, shrink=0.6)
        cbar.set_label(f"Positive gap (bu/yr), capped at 97.5th pct = {cap_val/1e6:.0f}M bu")
        title = (f"Soybean production gap vs. crush capacity within {radius_miles} mi "
                 f"by county — {year}")
        ramp_note = "Scale: quantile-capped at the 97.5th percentile of positive gaps."
    else:
        # PREVIEW: production unavailable. Color by crush-capacity COVERAGE only.
        cmap = LinearSegmentedColormap.from_list("coverage", ["#f7fbff", "#c6dbef",
                        "#6baed6", "#2171b5", "#08306b"])
        cov = gdf["nearby_capacity_bu"].where(gdf["nearby_capacity_bu"] > 0)
        vmax = np.nanpercentile(cov.dropna(), 97.5) if cov.notna().any() else 1.0
        norm = Normalize(vmin=0, vmax=vmax)
        gdf[gdf["nearby_capacity_bu"] <= 0].plot(ax=ax, color=gray, edgecolor=edge, linewidth=0.1)
        gdf[gdf["nearby_capacity_bu"] > 0].plot(ax=ax, column="nearby_capacity_bu",
                           cmap=cmap, norm=norm, edgecolor=edge, linewidth=0.1)
        sm = plt.cm.ScalarMappable(cmap=cmap, norm=norm)
        cbar = fig.colorbar(sm, ax=ax, fraction=0.03, pad=0.01, shrink=0.6)
        cbar.set_label(f"Crush capacity reachable within {radius_miles} mi (bu/yr) — NOT the gap")
        title = (f"[PREVIEW — PRODUCTION DATA UNAVAILABLE] Crush-capacity coverage within "
                 f"{radius_miles} mi by county")
        ramp_note = ("PREVIEW ONLY: USDA NASS production was unreachable, so no gap is shown. "
                     "Blue = crush capacity a county can reach, not stranded beans.")

    # Plant dots, sized by capacity (fall back to uniform if all missing)
    op = operating_plants
    if len(op):
        smin, smax = 8, 120
        c = op["capacity_bu_per_year"].to_numpy(dtype=float)
        if np.nanmax(c) > np.nanmin(c):
            sizes = smin + (c - np.nanmin(c)) / (np.nanmax(c) - np.nanmin(c)) * (smax - smin)
        else:
            sizes = np.full(len(c), 30)
        import geopandas as gpd
        from shapely.geometry import Point
        pg = gpd.GeoDataFrame(op, geometry=[Point(xy) for xy in zip(op["lon"], op["lat"])],
                              crs=WGS84).to_crs(CONUS_ALBERS)
        ax.scatter(pg.geometry.x, pg.geometry.y, s=sizes, facecolor="#1a1a1a",
                   edgecolor="white", linewidth=0.4, zorder=5, alpha=0.85,
                   label="Soybean crush plant (size ∝ capacity)")

    # Four reference markers
    import geopandas as gpd
    from shapely.geometry import Point
    mk = gpd.GeoDataFrame(
        {"name": [m[0] for m in REFERENCE_MARKERS]},
        geometry=[Point(m[2], m[1]) for m in REFERENCE_MARKERS],
        crs=WGS84).to_crs(CONUS_ALBERS)
    ax.scatter(mk.geometry.x, mk.geometry.y, s=70, marker="*", facecolor="#1f78b4",
               edgecolor="white", linewidth=0.6, zorder=6)
    for name, geom in zip(mk["name"], mk.geometry):
        ax.annotate(name, (geom.x, geom.y), xytext=(6, 6), textcoords="offset points",
                    fontsize=8, fontweight="bold", color="#08306b", zorder=7)

    ax.set_title(title, fontsize=15, fontweight="bold", loc="left")

    caption = ("Note: Great Falls, MT is a canola & flax region; it will look 'served' on a "
               "soybean map and should not be read as a soybean gap.")
    footer = (f"Production: USDA NASS Quick Stats {year}.   "
              f"Crush capacity compiled from {CRUSH_COMPILED_LABEL}.   "
              f"Gap = county production minus crush capacity within {radius_miles} miles.   "
              f"{ramp_note}")
    fig.text(0.01, 0.045, caption, fontsize=8.5, style="italic", color="#333333")
    fig.text(0.01, 0.015, footer, fontsize=8, color="#555555", wrap=True)

    legend_elems = [
        Line2D([0], [0], marker='o', color='w', markerfacecolor='#1a1a1a',
               markeredgecolor='white', markersize=7, label='Soybean crush plant (size ∝ capacity)'),
        Line2D([0], [0], marker='*', color='w', markerfacecolor='#1f78b4',
               markeredgecolor='white', markersize=11, label='Reference location'),
        Line2D([0], [0], marker='s', color='w', markerfacecolor='#d9d9d9',
               markeredgecolor='#9aa0a6', markersize=9, label='No soybean production data'),
    ]
    ax.legend(handles=legend_elems, loc="lower right", fontsize=8, frameon=True)

    out = PREVIEW_PNG if preview else OUT_PNG
    fig.savefig(out, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print(f"  Rendered: {out}")
    return out


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------
def main():
    print(f"RADIUS_MILES = {RADIUS_MILES}")
    print("Loading plants.csv (weakest input; manually compiled) ...")
    all_plants, operating_plants, total_cap = load_plants()

    print("Loading county geometry ...")
    counties = load_counties()
    print(f"  Geometry: {len(counties)} lower-48 counties.")

    print("Computing nearby crush capacity per county (projected-CRS distance) ...")
    counties["nearby_capacity_bu"] = compute_nearby_capacity(
        counties, operating_plants, RADIUS_MILES)

    # Production
    production = None
    year_label = NASS_YEAR if NASS_YEAR else "latest"
    print("Fetching USDA NASS county soybean production ...")
    try:
        prod_df, used_year = fetch_nass_production(NASS_YEAR)
        production = prod_df
        year_label = used_year
    except RuntimeError as e:
        print("\n*** PRODUCTION DATA UNAVAILABLE ***\n" + str(e) + "\n")
        if not ALLOW_PREVIEW_WITHOUT_PRODUCTION:
            print("Stopping without a gap map (honest default). "
                  "Set ALLOW_PREVIEW_WITHOUT_PRODUCTION=True for a coverage-only preview.")
            # Still emit the CSV with what we have (production/gap blank).
            counties_out = counties.drop(columns="geometry").copy()
            counties_out["production_bu"] = np.nan
            counties_out["gap_bu"] = np.nan
            counties_out = counties_out[["fips", "county", "state",
                                         "production_bu", "nearby_capacity_bu", "gap_bu"]]
            counties_out.to_csv(OUT_CSV, index=False)
            print(f"  Wrote partial {OUT_CSV} (production_bu / gap_bu blank).")
            sys.exit(2)

    if production is not None:
        counties = counties.merge(production, on="fips", how="left")
    else:
        counties["production_bu"] = np.nan  # preview mode

    counties["gap_bu"] = counties["production_bu"] - counties["nearby_capacity_bu"]

    # Write CSV (exact columns requested)
    out_cols = ["fips", "county", "state", "production_bu", "nearby_capacity_bu", "gap_bu"]
    counties[out_cols].to_csv(OUT_CSV, index=False)
    print(f"  Wrote {OUT_CSV}")

    # Render
    preview = production is None
    render_map(counties, year_label, RADIUS_MILES, all_plants, operating_plants, preview=preview)

    # ---- Summary ----
    print("\n================ SUMMARY ================")
    print(f"Radius: {RADIUS_MILES} miles")
    print(f"Counties (lower 48): {len(counties)}")
    if not preview:
        have_prod = counties["production_bu"].notna().sum()
        pos = counties[(counties["production_bu"].notna()) & (counties["gap_bu"] > 0)]
        print(f"Counties with production data: {have_prod}  "
              f"(no-data counties: {len(counties) - have_prod})")
        print(f"Counties with a POSITIVE gap (stranded beans): {len(pos)}")
        top = pos.sort_values("gap_bu", ascending=False).head(5)
        print("Top 5 counties by gap:")
        for _, r in top.iterrows():
            print(f"  {r['county']}, {r['state']} ({r['fips']}): "
                  f"gap {r['gap_bu']:,.0f} bu  (prod {r['production_bu']:,.0f}, "
                  f"nearby cap {r['nearby_capacity_bu']:,.0f})")
        tot_prod = counties["production_bu"].sum()
        print(f"National production (sum of mapped counties): {tot_prod:,.0f} bu")
    else:
        print("PREVIEW MODE: production unavailable, so gap statistics are not computed.")
    print(f"National counted crush capacity: {total_cap:,.0f} bu/yr ({total_cap/1e9:.2f}B)")
    print("=========================================")


if __name__ == "__main__":
    main()
