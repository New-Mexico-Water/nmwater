# Usage

Every command is `uv run nmwater <command>`. Sources are named by their module name; run
`nmwater list` to see them. Most commands accept `all` in place of a source name.

## The normal cycle

```bash
nmwater discover <source>     # find the source's sites, write the sites table
nmwater fetch <source>        # download raw, normalize, write observations
nmwater catalog build         # assemble the DuckDB catalog over everything fetched
nmwater report                # coverage, landmark checks, hygiene warnings
```

`discover` must run before `fetch` for sources that iterate over a site list. Sources that pull
statewide files (USGS daily values, nClimDiv, the drought monitor) do not need it, but running
it anyway costs one request and fills in site metadata.

## Commands

### list

```bash
nmwater list
```

Prints every registered source with its agency, the tokens it needs, whether it is enabled in
`config/sources.yaml`, and a one-line description. Missing tokens are shown in red; those
sources skip with a message instead of failing.

### discover

```bash
nmwater discover usgs
nmwater discover all
```

Writes `data/parquet/sites/source=<name>/sites.parquet`. Site rows carry a stable `site_uid` of
the form `<source>:<native id>`, coordinates, type, agency, HUC, basin, and the provider's own
metadata as JSON in `raw_metadata`. Some sources also write reference tables here, such as the
USGS series catalogs that record period of record per site and parameter.

### fetch

```bash
nmwater fetch nrcs                          # full backfill
nmwater fetch usgs nrcs codwr --jobs 3     # three sources at a time (each still obeys its own rate limit)
nmwater fetch nrcs --since 2026-09-01       # only new data
nmwater fetch usgs --kind continuous        # one data kind
nmwater fetch codwr --site LAJCAPCO         # specific native site ids
nmwater fetch wqp --limit 3                 # first 3 units of work, for testing
nmwater fetch prism --refresh               # ignore the archive, re-download
```

| Option | Meaning |
|---|---|
| `--since YYYY-MM-DD` | Pull only data after this date. Sources translate it into their own filter. |
| `--until YYYY-MM-DD` | Stop at this date. Paired with `--since` it names a closed span to fetch. |
| `--kind K` | Restrict to a data kind the source supports; repeatable. See the table below. |
| `--site ID` | Restrict to native site ids; repeatable. |
| `--limit N` | Cap the units of work. Meaning is per source: sites, pages, or chunks. Use for smoke tests. |
| `--refresh` | Ignore archived responses and re-request. Needed when a provider revises published data. |
| `--data-dir PATH` | Write somewhere other than `./data`. |
| `-v` | Debug logging, and re-raise exceptions instead of summarizing them. |

Data kinds by source, where a source has more than one:

| Source | Kinds |
|---|---|
| usgs | `sites`, `catalog`, `daily`, `gwlevels`, `peaks`, `measurements`, `continuous` |
| usace_cwms | `sites`, `catalog`, `data` |
| nrcs | `sites`, `daily`, `hourly`, `periodic`, `forecasts` |
| ibwc | `sites`, `daily`, `bulletin` |
| ose_reports | `report`, `rgcc`, `wateruse` |
| ose_arcgis | `layers`, `pod_levels` |
| ckan | `catalog`, `resource` |
| edi | `packages`, `metadata`, `data` |
| synoptic | `networks`, `sites`, `data` |
| usbr_albuq | `daily`, `monthly`, `raw` |

### The 15-minute archive

`usgs --kind continuous` is the sub-daily record. The full public span starts 2007-10-01 and is
250 to 500 million rows, which is thousands of requests against an hourly rate limit, so it is
opt-in and it defaults to **the most recent year**:

```bash
nmwater fetch usgs --kind continuous                              # last year, every site
nmwater fetch usgs --kind continuous --since 2015-01-01           # 2015 to today
nmwater fetch usgs --kind continuous --since 2011-01-01 --until 2011-12-31   # one past year
nmwater fetch usgs --kind continuous --site 08313000 --since 2007-10-01      # one gauge, all of it
```

Change the default horizon with `continuous_years` in `config/sources.yaml`.

The two date options mean different things on purpose. `--since` on its own means catch up, so
each series resumes from whatever was last fetched rather than re-walking ground already
covered. `--since` with `--until` names a span you want regardless of what came before, which is
how you go back for a flood year after the fact. Either way the ledger keys on the exact
request, so re-asking for a window you already have costs nothing and downloads nothing.

Pulling one year for one gauge is about 100,000 rows in three requests, so a targeted historical
question is cheap. Pulling everything for every site is the thing worth avoiding until you need
it; see [resume_needed.md](resume_needed.md).

### reprocess

```bash
nmwater reprocess usgs                 # re-parse everything in the raw archive
nmwater reprocess usgs --kind daily    # one kind only
nmwater reprocess usgs --replace       # delete this source's observations first
```

Re-runs normalization from the archived responses with no network access. Use it after fixing a
parser or changing the crosswalk. `--replace` is the honest option when a parser bug produced
wrong rows, since it clears the source's partitions before rewriting.

### purge-missing-codes

```bash
nmwater purge-missing-codes --dry-run    # count provider no-data markers in stored data
nmwater purge-missing-codes              # remove them; rebuild the catalog afterwards
```

New data has them dropped at ingest. This cleans older data, or applies a code you have just added
to `catalog/variables.yaml`. See "Values are guarded" in [data-model.md](data-model.md).

### compact

```bash
nmwater compact            # every source
nmwater compact usgs       # one source
```

Each fetch writes its own part files. Compact merges them per partition and drops duplicate
observations, keeping the row from the newest ingest run. Run it after a large backfill and
before `catalog build`.

### catalog

```bash
nmwater catalog check      # validate variables.yaml and the crosswalk
nmwater catalog build      # build data/duckdb/nmwater.duckdb and the data dictionary
```

`check` is fast and worth running after editing either catalog file. It reports variables whose
units are undeclared and crosswalk rows pointing at variables that do not exist.

`build` creates the DuckDB catalog: a `sites` table with HUC and basin assigned, an
`observations` view over the Parquet partitions, `site_variables` with period of record and row
counts, `coverage` by source and year, `site_links` connecting the same physical station across
agencies, and the `variables`, `crosswalk`, and `sources` tables. It also exports
`docs/data_dictionary.md` and the two CSV dictionaries in `reports/` (generated reports: never committed).

### status

```bash
nmwater status
nmwater status usgs
```

Reads the ledger: requests, bytes, rows, and first and last fetch time per source and status,
plus total bytes on disk and the last fifteen runs. This is how you tell whether a source
finished, partially failed, or was never started.

### report

```bash
nmwater report
```

Writes and prints `docs/qa/report.md`: coverage per source, site-count checks against expected
inventories, landmark record checks (Embudo streamflow from 1889, Elephant Butte storage from
1915, Frisco Divide snowpack from 1971, and others), and hygiene warnings for duplicate keys,
missing coordinates, sites without a HUC, unknown variables, and negative values in quantities
that cannot be negative. Requires `catalog build` first. The report is committed (the rest of `docs/qa/` is local run logs): regenerate it and commit it after a catalog rebuild or a source change, so the coverage evidence in the repository matches the archive. It is not part of the nightly, which would leave the working tree dirty every morning.

### watershed-precip

Precipitation averaged over every watershed (HUC8) in New Mexico: daily from 1981, monthly before.
Computed from the PRISM grids already in `data/grids/prism` and written to `data/parquet/derived/`;
`nmwater update` runs it before the catalog rebuild, and PRISM's revisions of the latest months are
picked up because a year is recomputed whenever its grid file changes. Rebuild the catalog afterwards
for the `watershed_precip` and `watersheds` views.

```
nmwater watershed-precip             # incremental
nmwater watershed-precip --rebuild   # everything (about 12 seconds)
```

What the columns mean, how the days line up (a PRISM day ends at 12:00 UTC on its date), which
watersheds are covered and how it was checked are in
[reports/watershed-precipitation.md](reports/watershed-precipitation.md).

### watershed-snow

Snow water equivalent and snow depth from SNODAS, averaged over every watershed (HUC8) and every mountain
range (the snow zones in `catalog/snow_ranges.yaml`, drawn where snow is usual in mid-winter), one value per
day from 30 September 2003. Written to `data/parquet/derived/watershed_snow/`; `nmwater update` runs it after
the precipitation step, and a year is recomputed when its grid file changes. The first run reads every day
(about five minutes); after that only new or changed days.

```
nmwater watershed-snow             # incremental
nmwater watershed-snow --rebuild   # everything, and the range polygons
```

The site bundle (`export-site-data`) adds `snow/` from these series and from the SNOTEL stations: water in the snow,
snow depth and an estimate of new snow (a day counts when depth rises 1 to 30 inches and the snow water rises at
least 0.1 inch the same day), each against the usual for the date in water years 2004 to 2025. Method and
thresholds are in `nmwater/derived/snow_normal.py` and `nmwater/derived/snotel_snow.py`, explained in [reports/snow-method.md](reports/snow-method.md) and checked against observers in [reports/new-snow-estimate.md](reports/new-snow-estimate.md).

### snow-now

The snow stations' status every six hours, between the nightly builds: `scripts/cron/snow_sixhourly.sh` fetches the last four days of SNOTEL hourly readings
(`nmwater fetch nrcs --kind hourly --site ...`), compacts them, and runs `nmwater snow-now`, which writes `dist/snow-now.json` (each station's latest depth and water in the snow, its
new snow through the last complete day, and the new-snow ratings of the watersheds and ranges with stations), uploads it next to `latest.json`, and starts the site's build only
when a station's figures moved enough to see (a depth step of 3 inches, a water step of half an inch, or any change in the inch of new snow) and fewer than four builds have
started that day. SNODAS (the maps and the ratings of water and depth) stays in the nightly bundle: it is one file a day.

```
scripts/cron/snow_sixhourly.sh --dry-run   # fetch and make the file; upload nothing, start nothing
nmwater snow-now --list-sites              # the station ids the fetch is limited to
```

Crontab line (not installed by the repository): `17 */6 * * *  /home/vance/projects/water_newmexico/scripts/cron/snow_sixhourly.sh`. It shares `data/locks/nmwater-cron.lock`
with the nightly and the hourly flood job and skips a run when either holds it. Builds count against Cloudflare Pages' 500 deploys a month together with the flood job's.

### export-site-data

Writes the data bundle the website renders: JSON, GeoJSON and CSV files (and the share images) with a versioned contract; no drawings or sentences (the website writes those). Output goes to
`dist/site-data/` (not in git). The site is a separate repository that builds every page from the bundle; the files
and conventions are in [site-data/README.md](site-data/README.md), with JSON Schemas in `docs/site-data/v2/`.

```
nmwater export-site-data                         # every river (about 25 minutes)
nmwater export-site-data --river "Rio Tesuque"   # one river; the others in the bundle are kept
nmwater export-site-data --no-csv --no-social    # a small bundle for tests
python -m nmwater.site.schema dist/site-data     # check a bundle against the schemas again
```

Every run checks the whole bundle against the schemas and a set of consistency rules a schema cannot state
(parallel arrays the same length, every listed file present, every cited source defined, the map key matching the
segments) and exits non-zero if anything is wrong. The tree is built in a temporary directory and swapped in at the
end, so a failed run leaves the previous bundle in place. 

**Scheduling and publishing.** `scripts/cron/site_data.sh [--update] [--publish]` wraps the export for cron (lock,
log in `data/logs/site_data.log`). `--publish` runs `scripts/cron/publish_site_data.sh` after a good export: it
uploads the bundle to a Cloudflare R2 bucket as `bundles/<build id>/`, writes `latest.json` last (so a reader always
sees one complete snapshot), keeps the newest seven bundles, and, if `WEB_REPO` is set, sends the site repository a
`data-updated` event so it rebuilds. R2 and GitHub settings go in `.env` (see `.env.example`). Try it with
`scripts/cron/publish_site_data.sh --dry-run` first: it checks the bundle and prints what it would do.
After the bundle folder is uploaded and before the pointer, the script also writes the home page's one-line summary: it runs the website repository's `scripts/summarize.ts` (default `~/projects/newmexicowater/nmwater-web`, `WEB_DIR` to change; needs `bun` and `ANTHROPIC_API_KEY` in `.env`) on the new bundle and uploads the result as `state-now.json` beside `latest.json`. The site checks the line against its own data before using it and falls back to its own wording when the file is missing, so a failure in that step never stops the publish.

**Nightly on the owner's machine (cron).** The crontab runs `scripts/cron/nightly.sh` at 02:00 (`crontab -l`):

```
MAILTO=""
0 2 * * * /home/vance/projects/water_newmexico/scripts/cron/nightly.sh
```

`nightly.sh` runs `scripts/cron/site_data.sh --update --publish` (the bundle goes to R2, bucket `nmwater-site-data`, served at `https://data.newmexicowater.org`; if `WEB_REPO` and `GH_TOKEN` are set in `.env` the website repository is told to rebuild, otherwise its daily 12:30 UTC run picks the new bundle up; a failed publish fails the job and raises the notification) as a transient user systemd unit with the limits below, because cron itself gives a
job no memory cap, and the machine is also a desktop where systemd-oomd kills a user session under memory pressure: low priority, 8 GB soft and 14 GB hard memory. If the user's systemd manager is
not reachable (logged out) it runs under `nice`/`ionice` alone. The wrapper runs `nmwater update` (set `UPDATE_JOBS=3` in the cron environment to update three sources at a time; unset, one at a time) (fetch, compact, watershed precipitation, catalog build), checks the catalog (an `update` records a
failed catalog build instead of failing, which leaves a stub database; the wrapper rebuilds it once), then `export-site-data`; a failed export leaves the previous bundle. On success `nightly.sh` restarts
the dev server unit `nmwater-web-dev` so the site shows the new data; on failure a desktop notification appears. A catch-up run after a long gap takes hours (the last was 3.5 h for the update); a normal
night takes under an hour plus about 27 minutes for the export. Plain cron has no catch-up: a night the machine is off is skipped (the next run catches up the data, since `update` fetches from each
source's last success).

```bash
crontab -l                                                  # the schedule
tail -f data/logs/site_data.log                             # progress and the result of the last run
scripts/cron/nightly.sh                                     # run it now (hours); the lock stops two runs at once
NIGHTLY_COMMAND=/bin/true scripts/cron/nightly.sh           # test the plumbing only
```

**Hourly flood status (cron).** `scripts/cron/flood_hourly.sh` runs at seven minutes past every hour (`7 * * * *`). It takes the nightly's lock, so it skips the hours the nightly refresh is
running, fetches the latest National Weather Service readings (`nmwater fetch nwps`, about 2.5 minutes), merges the new files (`nmwater compact nwps`, 3 seconds) and runs `nmwater flood-hourly --publish --redeploy`:
that makes the flood status (the same `statewide/flooding.json` the bundle holds, checked against its schema), uploads it as `flooding-now.json` beside `latest.json`, and starts the
website's build (`gh workflow run ci.yml`) **only when what the home page's flood band says has changed**: a gauge reaches or leaves a category, a river falls out of flood, the band appears or clears,
or a flood is on and the page is more than 6 hours old; and never more than 6 times a day (`nmwater/site/flooding_now.py`; state in `data/flood_hourly_state.json`). The site downloads `flooding-now.json`
when it builds (`scripts/fetch-data.ts`) and uses it in place of the bundle's own file when it is newer, so the band is in the page's HTML and nothing loads after the page. `--dry-run` makes the file and uploads
nothing. Log: `data/logs/flood_hourly.log`.

`scripts/cron/systemd/` keeps an equivalent systemd user timer and service (linked but the timer disabled) for a machine without cron: `systemctl --user enable --now nmwater-nightly.timer`. Use one scheduler, not both.

### What the river data contains

`export-site-data` writes, for every river with gauges, the data the website's river pages present (the website, in the
separate `nmwater-web` repository, owns every pixel: layout, charts, text, accessibility, search and sharing tags). The files and
their fields are described in [site-data/README.md](site-data/README.md); this is what each one means.

- **Overview** (`summary.json`): the river from the headwaters down, one entry per segment (a segment is the HUC8
  watershed a gauge sits in) with last week's flow, its rating, dry days, towns and acequias; reservoirs, irrigation
  districts, public water systems, 2020 county water use, and the cited background. Two kinds of content, always labelled:
  - counted from the archive (`nmwater/derived/river_context.py`): reservoirs (National Inventory of Dams and the
    reservoir registry), irrigation districts, public water systems, 2020 county water use, and acequias in the State
    Engineer's acequia map within 1.5 km of the river;
  - cited background: `config/river_context/<river>.yaml` (summary, habitats, culture, users, reservoir notes) and
    `config/acequia_governance.yaml` (acequias with published evidence of their governance, which join the mapped acequias).
    Each statement has numbered sources. A file that still has the line `# Not yet checked by a reviewer` is ignored until
    someone checks it against its sources and replaces that line with a `# Checked <date>: ...` note. Rivers without a checked
    file fall back to `config/river_descriptions.yaml`.
  - Geometry for the river map is drawn today by `nmwater/site/mapsvg.py` from NHDPlus, WBD, NHD and TIGER; it is being
    replaced by GeoJSON the website draws.
- **Flow** (`flow.json`): weekly mean flow per segment for the whole record, and the gauges behind it.
- **Compared with normal** (`normal.json`): each week of the last year rated against the same week in 1991-2020 (USGS
  WaterWatch classes), per segment and per gauge (`nmwater/derived/river_normal.py`).
- **Drying** (`drying.json`): days per year a gauge in the segment read below 0.1 cfs; gauges dry on 90% or more of their days
  (just below a diversion) are left out and named.
- **Temperature and salinity** (`quality.json`): water temperature from sensors (this year against other years, the hottest
  7-day stretch each year) and specific conductance by segment and decade (`nmwater/derived/river_quality.py`). Only where
  the river has such data.
- **Watershed** (`watershed.json`): daily precipitation for the last 90 days with the last-30-days total against the 1991-2020
  normal for the same dates, monthly precipitation for 36 months against normal, PRISM air temperature, SNODAS snowpack and
  the Drought Monitor index for each segment's watershed. Precipitation comes from the catalog's `watershed_precip` view
  (`nmwater watershed-precip`; see [reports/watershed-precipitation.md](reports/watershed-precipitation.md)); a watershed the grid
  covers only partly says so, and one it barely covers has no precipitation. Temperature and snow come from
  `nmwater/derived/river_watershed.py` (averages cached in
  `data/parquet/reference/source=river_reports/huc8_climate.parquet`; only new months and weeks, and watersheds not yet filled,
  are computed on later runs).
- **Data notes** (`notes.json`, `notes.md`): removed values, reviewed notes and automatic findings.

Which rivers, and per-river settings (for example, the Rio Grande is New Mexico segments only), are in
`config/river_reports.yaml`. Rivers are identified by their NHD GNIS id, so two rivers with the same name get separate entries
labelled by basin, such as "Rio Hondo (Upper Pecos)". The method is in the docstring of `nmwater/derived/river_flow.py`.

**Data gaps, disparities and bad values.** The notes list, in order:
- **removed values**: daily values left out of every number because they are known to be wrong. A daily mean above that
  water year's USGS instantaneous peak is removed automatically; other known errors are listed by hand in
  `config/river_exclusions.yaml`, with a reason;
- **reviewed notes** from `config/river_notes.yaml`, each marked verified or inferred;
- **automatic findings** from `nmwater/derived/river_issues.py` (seasonal records, gaps, discontinued gauges, agency copies that
  disagree, spikes, flat lines, zero-flow runs and more), recomputed on every export.

The old standalone HTML pages (`nmwater report-rivers`, `dist/rivers/`) were removed on 2026-10-01: the website replaced them.

### Querying by river

`nmwater fetch nhdplus` (after `nmwater fetch wbd`) pulls the NHDPlus v2 stream network for every
HUC8 in scope and snaps stream, canal, diversion and return-flow sites onto their nearest reach,
producing `site_reaches`.

```sql
SELECT s.site_uid, s.name, r.totdasqkm
FROM site_reaches r JOIN sites s USING (site_uid)
WHERE r.gnis_name = 'Rio Chama' ORDER BY r.totdasqkm DESC;
```

`totdasqkm` orders sites downstream to upstream by cumulative drainage area, which is a more
reliable ordering than trying to parse it out of station names. `comid` is the reach's identifier
in the national network and the join key a National Water Model integration would need.

The same fetch also pulls reservoir and lake polygons (`waterbodies`) and matches reservoir/lake
sites onto them (`site_waterbodies`), so every sensor an agency operates on a given reservoir can
be found by the reservoir's actual name rather than by guessing at station-name spelling:

```sql
SELECT site_uid, match_type, distance_m FROM site_waterbodies
WHERE gnis_name = 'Elephant Butte Reservoir' ORDER BY match_type, distance_m;
```

### Reservoir fill percentage over time

`nmwater fetch nid` pulls the National Inventory of Dams and matches each dam to a reservoir
polygon, so `reservoir_capacity.normal_storage_af` joins to `reservoir_storage` observations
through `site_waterbodies` with no name matching:

```sql
WITH cap AS (
  SELECT DISTINCT comid, normal_storage_af FROM reservoir_capacity WHERE dam_name = 'Elephant Butte Dam'
)
SELECT date_trunc('year', o.datetime_utc) AS year,
       round(100.0 * avg(o.value) / cap.normal_storage_af, 1) AS pct_of_normal_capacity
FROM observations o
JOIN site_waterbodies sw ON sw.site_uid = o.site_uid
JOIN cap ON cap.comid = sw.comid
WHERE o.variable = 'reservoir_storage'
GROUP BY 1, cap.normal_storage_af ORDER BY 1;
```

Use `normal_storage_af`, not `nid_storage_af`, for an ordinary fill percentage - see
[data-model.md](data-model.md#reservoir_capacity) for why they differ by a factor of eight at
Abiquiu.

### Water balance of a reach

```
uv run python scripts/water_balance.py                     # Elephant Butte, Middle Rio Grande, Elephant Butte Dam to Caballo Dam
uv run python scripts/water_balance.py --only elephant_butte
```

Writes `reports/water_balance_<reach>_water_year.csv` and `..._month.csv` (acre-feet; ignored by git) and regenerates `docs/reports/water-balance.md`. The equation is
`unaccounted = inflow - outflow - change in storage - evaporation`; positive means measured water went missing, negative means more left than was measured arriving. A period needs
95% of its days in every series, otherwise it has no balance. See [reports/water-balance.md](reports/water-balance.md) for the method, the series and the results; the code is `nmwater/derived/water_balance.py`.

### Querying by municipality or tract

`nmwater fetch tiger` downloads Census boundaries and `catalog build` joins every located site
against them, producing `site_regions`.

```sql
SELECT r.region_name AS place, count(*) FILTER (WHERE s.site_type = 'well') AS wells
FROM site_regions r JOIN sites s USING (site_uid)
WHERE r.region_type = 'place' GROUP BY 1 ORDER BY wells DESC;
```

`region_id` is the Census GEOID, so it joins directly to American Community Survey population and
housing tables. Read [interpretation.md](interpretation.md) first: this geography answers
demand-side questions and misleads on supply-side ones.

### query

```bash
nmwater query "SELECT count(*) FROM observations"
```

Runs SQL against the DuckDB catalog in read-only mode and prints the result. For anything
larger than a quick look, open `data/duckdb/nmwater.duckdb` directly in DuckDB, Python, or R.

## Workflows

### First full backfill

The `justfile` groups sources into phases by value and by risk. USGS legacy endpoints retire in
February 2027, so the federal backbone is worth pulling first.

```bash
just phase1     # USGS, Reclamation, USACE, NRCS, NOAA networks, Water Quality Portal
just phase2     # NM state agencies, neighbor states, research networks
just phase3     # gridded climate, drought, water use, reference layers
just catalog    # compact, then build
```

Phases are independent and restartable. Running them in separate terminals is fine; the ledger
uses SQLite in WAL mode and tolerates concurrent writers.

### Keeping current

```bash
nmwater update --dry-run          # show each source's start date and policy
nmwater update                    # fetch the delta everywhere, compact, rebuild the catalog
nmwater update usgs nrcs          # only these sources
nmwater update --revise            # force the long look-back now (--routine forces new-data-only)
nmwater update --jobs 3           # three sources at a time: about 1.3 h instead of 3.9 h (ziamet alone takes 80 min); more jobs need more memory
nmwater update --since 2026-09-01 # one fixed start date for everything
just update                       # update, then regenerate the reservoir reports
```

`update` starts each source 30 days (`--margin-days`) before the earlier of its last successful
fetch and its newest observation, then fetches, compacts and rebuilds the catalog. The margin
re-pulls a month that providers revise after first publication: USGS promotes provisional data to
approved, NRCS and the Corps edit recent values, PRISM revises grids for six months. Compaction
keeps the newest copy of any re-pulled observation, so the overlap costs time, not duplicates.

`update` runs each fetch as a revision pass. Some sources normally treat `--since` as "catch up":
a manual `nmwater fetch usgs --kind continuous --since 2026-08-01` skips ahead to whatever the
ledger says was already fetched. Under `update` those sources (USGS 15-minute, the Corps, NRCS and
the NWS DCP archive) honour the start date exactly, so the overlap is really re-pulled.

Policies are in `config/sources.yaml` under `update:`. Reference layers (census boundaries,
NHDPlus, the dam registry, watershed boundaries) and static or blocked sources are skipped with a
stated reason; `kinds:` chooses what a delta covers, for example USGS includes the 15-minute
archive and the Corps includes its capacity tables and pool levels. Sources that have never
completed a fetch are skipped.

Two sources re-download whole files for any delta: Reclamation HydroData and NOAA GHCN-Daily
publish each series as one full-history file. Only new rows are written, but the download is the
full file. Colorado caps data per day and PRISM limits each file to two downloads a day, so a
large delta may need a second day for those.

#### The update log

Every run appends one row per source to `reports/update_log.csv`, plus a `_catalog_build` row and
a `_total` row, all sharing an `update_id`. It is committed, so it accumulates into a record of how
fast the archive grows and what keeping it current costs.

| Column | Meaning |
|---|---|
| `update_id` | UTC timestamp identifying one run |
| `source`, `policy`, `since`, `status` | what was attempted and how it ended (`ok`, `partial`, `error`, `skipped`) |
| `fetch_seconds`, `compact_seconds` | wall-clock time |
| `n_requests`, `n_cached`, `n_errors` | requests made, answered from the raw archive, failed |
| `bytes_downloaded` | bytes received from the network, from the ledger |
| `rows_fetched` | rows written by the fetch, before deduplication |
| `duplicates_removed` | rows dropped by compaction: mostly the re-pulled margin |
| `rows_before`, `rows_after`, `net_new_rows` | rows in the source's Parquet before and after |
| `raw_bytes_*`, `parquet_bytes_*`, `grid_bytes_*` | size on disk of the raw archive, Parquet and grids for the source, before and after |
| `disk_bytes_delta` | total change on disk |
| `notes` | the source's own summary, or why it was skipped |

Growth per update is `net_new_rows` and `disk_bytes_delta`; consumption is `bytes_downloaded`,
`n_requests` and the two time columns. `rows_fetched` minus `net_new_rows` is roughly what the
margin re-pulled.

### Resuming after failures

Nothing needs to be tracked by hand. A failed request is recorded with `status = error`, and a
later run retries exactly those. Three situations are normal:

- **Provider quotas.** Colorado DWR enforces a daily data limit; re-run on later days.
- **Rate limits.** The USGS API allows 1,000 requests per hour and the fetcher paces itself, but
  a large job still takes hours.
- **Transient server errors.** USACE returns 408 on long windows; the fetcher halves the window
  and retries automatically.

See [resume_needed.md](resume_needed.md) for the sources that need more than one run.

### Testing a change safely

```bash
nmwater fetch <source> --limit 2 -v         # small live pull, verbose
nmwater reprocess <source> --replace        # rebuild from the archive after a parser fix
uv run pytest -q                            # offline unit tests
```

Because the raw archive is immutable and complete, a parser can be rewritten and replayed
without touching the network.

## Configuration

`config/scope.yaml` defines the geography: the New Mexico bounding box, a buffer that catches
gauges just over the state line, the HUC regions that touch the state, and an explicit
allow-list of out-of-state sites that define basin inflows and outflows (Rio Grande headwaters
in Colorado, the El Paso and Fort Quitman gauges in Texas, the Gila into Arizona, the Canadian
into Oklahoma).

`config/sources.yaml` holds per-source settings: `concurrency`, `min_interval_s`, `timeout_s`,
`max_retries`, `base_url`, `verify_ssl`, and arbitrary source-specific options read through
`self.opt()`. The `defaults` block applies to anything not named.

Credentials live in `.env`, never in config. `.env.example` lists each one with the URL where
you request it. All are optional; sources needing a missing token skip with a clear message.

## Where things land

```
data/raw/<source>/<kind>/<hash>.<ext>.gz    every response as received, plus a .meta.json
data/parquet/timeseries/source=/variable=/year=/   observations
data/parquet/sites/source=/sites.parquet    site metadata
data/parquet/{waterquality,wateruse,reference,forecasts}/   non-timeseries tables
data/grids/<dataset>/                       NetCDF clipped to New Mexico
data/duckdb/nmwater.duckdb                  the catalog
data/ledger.sqlite                          every request and its outcome
```

`data/` is gitignored in full. It is rebuildable from the code and the ledger, and it gets
large.


### Routine nights and the weekly revision

Providers revise recent values for weeks or months, so every source has to be re-read over a long look-back now and then, but not every night: a month of data re-downloaded to find a few changes costs us hours and the providers bandwidth. `nmwater update` therefore alternates:

- a **routine run** asks for new data only: it starts `--routine-margin-days` (2) before each source's last fetch, sources that track their own progress (usgs continuous, usace_cwms, nrcs, iem_dcp) continue from where the ledger says they stopped, PRISM re-pulls only the last `routine_revision_days` (7) of grids, and sources with a `revise_kinds` policy (Seven Rivers chemistry, which returns a series' whole history on every request) leave those kinds out;
- a **revision run**, once every `--revise-every-days` (7), starts `--margin-days` (30) back, PRISM re-pulls its full `revision_days` (190) window, and `revise_kinds` are included.

The day of the last revision run is kept in `data/update_state.json` (no file means one is due). `--revise` and `--routine` force either kind; `--since` is a revision run that does not count towards the schedule; `--dry-run` shows which kind it would be. A source's policy in `config/sources.yaml` can read `update: {kinds: [levels], revise_kinds: [levels, chemistry]}`. Measured on 2026-11-03: Seven Rivers took 36 s and 73 requests on a routine night against 1,387 s and 2,774 requests on a revision night.

### Deep revision nights, and is every source still bringing in data (#48, #49)

**Deep revision.** Some providers load old records late (the SensorThings servers, the Water Quality Portal), so a 30-day look-back never sees them. A source with `deep_margin_days` in its `update:` policy (180 days for `wqp`, `nmed_st2`, `nmwdi_st2`) is read that far back on one revision night in `DEEP_EVERY_DAYS` (28). The day of the last one is `last_deep` in `data/update_state.json`; with none recorded the clock starts on the first run, so the first deep night comes 28 days after it. Its cost has not been measured yet: look at the update log for that night.

**Freshness.** After the catalog is rebuilt, `nmwater update` compares the newest observation each fetched source holds with how old it may be (`stale_after_days`, default 7, set longer for sources that publish late or monthly). A source behind its limit fails the run (exit 1, and the nightly's desktop notification), and the line says whether the last fetch ran and stored nothing newer, which is how a feed can fail while reporting success. A source already known to be behind carries `known_stale: "reason"` in `config/sources.yaml`: it is listed with the reason and does not fail the run; remove the line when the source is fixed. The SNODAS grids are judged by their newest file. `nmwater freshness` makes the same check at any time.

**Rolling windows.** A source with `window_days` (`usbr_albuq` 7, `nwps` 30) is checked before the fetch: when the last good fetch is more than half the provider's window ago the run says so, and past the window it says which days are gone for good.
