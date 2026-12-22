# How much of a satellite archive does one question need?

**Donvan Grobler** · 22 December 2026 · DuckDB and GeoZarr · Part 1 of 2

*A field guide to time series, Cloud Optimized GeoTIFFs and the experimental DuckDB-Zarr reader. [Skip to the SQL example](#choosing-the-work-for-one-scan) or [read part two](reductions.md).*

A farmer points to a pale patch in a field. Did it appear last week, or has it been there since the start of the growing season?

A few recent satellite images might settle the first question. The second calls for a history of the same patch. We wanted to know what would happen if an analyst could ask for that history in SQL and leave the work of finding the right pieces of the archive to the database.

Consider this map of 16 invented fields. On 1 June, some strips look darker than their neighbours. A single image cannot tell us whether the difference lasted, or what happened in the grey squares where observations are missing.

![Synthetic vegetation index on 1 June 2026. Each pixel represents a 10 m square. Grey marks missing observations.](figures/01-vegetation-map.svg)

*Synthetic vegetation index on 1 June 2026. Each pixel represents a 10 m square. Grey marks missing observations.*

We wanted to ask a more useful question. **Which parcels had prolonged periods of low vegetation activity during the growing season, and how did those periods relate to crop, rainfall and soil?** We built a synthetic season with known answers so we could check the result all the way from individual pixels to a list of fields.

Our first clue came from a surprisingly slow query. On a small test dataset, asking for 64 measurements at one location took more than a second. Giving the reader the location a second time, in a form it understood directly, brought the answer back in about 15 milliseconds.

The data was already arranged for a quick answer. What got lost on the way from the question to the storage system?

The answer turned out to depend on two decisions. **How did the publisher group the data? And could the reader use the conditions in our query before it opened those groups?** We could change one without changing the other.

## From scenes to histories

A Cloud Optimized GeoTIFF (COG) divides an image into tiles. A reader can fetch the part covering a field without downloading an entire scene. If a collection stores one image per day, a catalog can identify which files cover the field and the growing season. DuckDB’s [COG extension](https://duckdb.org/community_extensions/extensions/cog) can sample those images and calculate statistics in SQL.

Zarr is a storage format for arrays. It lets a publisher divide a multidimensional array into blocks called chunks. A chunk can hold a broad patch of land on one date or a smaller patch over many dates. GeoZarr conventions describe how the grid relates to places on Earth. A reader still needs to interpret those conventions to turn a location on a map into a selection in the array. The same choice of layout arises outside satellite imagery. A manufacturing engineer might inspect all sensors at noon or follow one sensor through a shift.

The [Development Seed study for CNES](https://guide.cloudnativegeo.org/decision-framework/case-studies.html) makes a useful distinction. It recommends COGs for distributing and displaying individual scenes and explores the case for a time cube for analysis. Its Sentinel-1 measurements covered individual two-dimensional stores. The proposed cube across dates remained an open question in that comparison.

We tested a small version of that idea using synthetic measurements. This let us vary the layout while keeping the values fixed. Our cube held 64 dates, each covering 256 by 256 cells. We stored the same uncompressed measurements three ways. One COG per date gave us a familiar image collection. In the first Zarr layout, each chunk covered 128 by 128 cells on one date. In the second, it covered 32 by 32 cells on 16 dates. Each Zarr chunk held exactly 16,384 values.

![Each chunk contains either one date over 128 × 128 cells or 16 dates over 32 × 32 cells.](figures/layout.svg)

*Each chunk contains either one date over 128 × 128 cells or 16 dates over 32 × 32 cells.*

![Median first query in milliseconds for one point over 1, 4, 16, 32 and 64 dates. COG leads at 1 and 4 dates. Time-grouped Zarr leads at the other three lengths.](figures/depth.svg)

*Median first query in milliseconds for one point over 1, 4, 16, 32 and 64 dates. COG leads at 1 and 4 dates. Time-grouped Zarr leads at the other three lengths.*

For the complete history of one point, the first Zarr layout needed 64 value chunks. The second needed four. The reader and database were identical in this comparison. Changing the shape of the chunks cut the value payload from 4 MiB to 256 KiB.

Location mattered, too. We asked for the mean of a 16 by 16 patch on each date. Moving the patch eight cells along each axis placed it across four spatial chunks instead of one. The time-grouped array now needed 16 chunks for the season. The question covered exactly as many cells as before.

![The window moves eight cells along each axis. Multiply the spatial chunks touched by four blocks of dates.](figures/boundary.svg)

*The window moves eight cells along each axis. Multiply the spatial chunks touched by four blocks of dates.*

### When the image collection won

COG returned the fastest answers for one and four dates. Time-grouped Zarr led at 16, 32 and 64 dates. We did not test the intervening lengths. The result also changed when we widened the window.

| Window across 64 dates | COG | One-date Zarr | Time-grouped Zarr |
|---|---:|---:|---:|
| 16 × 16 within one chunk footprint | 81 ms | 53 ms | 18 ms |
| 64 × 64 across tile boundaries | 189 ms | 252 ms | 89 ms |
| 128 × 128 aligned with one tile | 92 ms | 289 ms | 296 ms |
| 256 × 256, the entire grid | 163 ms | 422 ms | 419 ms |

Why could a bigger area take less time? The 64 × 64 window straddled four image tiles per date. The 128 × 128 window fitted neatly inside one. A practical archive design needs a sample of where people actually draw their windows.

These are median times for the first query after setup in five runs. We used loopback HTTP, which means the server and client ran on the same computer. We could count the requests without introducing Internet latency.

**The software differed.** We tested a private experimental Zarr reader on DuckDB 2.0.1. At the time of the test, the Linux DuckDB-COG 0.3.0 binary offered to us for that version identified itself as a 1.5.5 build. We ran it on DuckDB 1.5.5. COG used `RS_ZonalStats` for the windows, while DuckDB computed `AVG` over the Zarr rows. These results tell us which combination finished first in this setup. They cannot establish a universal cutoff or predict cloud latency.

Here is the COG point query. Our catalogue had one row per date, with a file path and the acquisition date. The two numbers are map coordinates at a pixel centre.

```sql
SELECT t, acquired, RS_Value(path, 600000.0, 5250000.0, 1) AS answer
FROM catalog
ORDER BY t;
```

## The instruction the reader was missing

Return to the one-second query. Here is a simplified version, using grid indices for our synthetic point.

```sql
SELECT t, value
FROM read_zarr('observations.zarr')
WHERE x = 0 AND y = 0
ORDER BY t;
```

The original reader could use bounds passed directly into its function. With the conditions written only in the SQL WHERE clause, it handed over far more data for DuckDB to filter. The correct answer hid a large amount of unnecessary work.

We built a research version that gives the reader access to eligible coordinate conditions. It determines which chunks can contain matches and which cells within them to pass on. DuckDB keeps the original conditions and checks the answer. Database developers call this kind of early filtering *predicate pushdown*.

In a fresh five-run comparison over loopback HTTP on the same time-grouped array, the original reader took 1,158 ms with ordinary filters and 14.77 ms with explicit bounds added. The experimental reader took 16.95 ms with ordinary filters alone. For an analyst who already knew how to specify the bounds, the manual query remained competitive. For everyone else, the advantage was getting that selective read from a familiar SQL expression.

That comparison changed several things at once. To isolate coordinate pruning, we switched selection off and on in a single earlier build with a private planning bridge. First-query medians fell from 1,013.70 to 13.75 ms over local HTTP. The reader requested four value chunks instead of 256.

![The same point query with selection disabled and enabled in the same private build. DuckDB retains the exact filter in both cases.](figures/pruning.svg)

*The same point query with selection disabled and enabled in the same private build. DuckDB retains the exact filter in both cases.*

Those two comparisons ending in four chunks answer different questions. **64 to four** measures how the publisher arranged the observations. **256 to four** measures whether the reader used the location in the query. Multiplying the improvements would count the same avoided work twice.

In a separate private experiment across 20 selective cases, we measured each case five times locally after warm-up. We calculated the percentage decrease for each pair of medians and took the median of those decreases. It was 96.4%. This describes selective queries on those layouts. A request for the entire cube gives the reader little to exclude.

## Can we do this with an unmodified DuckDB?

Yes, for the selections we tested. We installed an experimental version of the Zarr extension on stock DuckDB 2.0.1. The extension used the conditions in the query to skip irrelevant chunks and then selected individual cells inside the chunks it opened. DuckDB still checked the original conditions.

Take the same 64 dates at one location. With selection disabled, the reader requested 256 value chunks and passed 4,194,304 rows to DuckDB. Selecting chunks brought that down to four requests and 65,536 rows. Selecting cells kept the **same four requests** and passed on just **64 rows**, one per date.

![First-query medians for the 64-date time series. All three methods shown fetched four value chunks over loopback HTTP.](figures/stock.svg)

*First-query medians for the 64-date time series. All three methods shown fetched four value chunks over loopback HTTP.*

On local files, the median first-query time went from 1,142.73 ms with selection disabled to 4.46 ms with automatic selection. Writing the bounds by hand took 4.56 ms. The practical gain for the analyst was being able to write the ordinary WHERE clause and get much the same performance.

We repeated the comparison for 20 selective queries across five layouts. We calculated the percentage decrease in median time for each case, then took the median of those decreases. First queries took **97.27% less time locally** and **92.92% less over loopback HTTP** with automatic selection than with selection disabled in the same build. In this earlier experiment both modes computed candidate bounds. Only the enabled mode used them. Full-array means showed no consistent benefit.

There is a reason to keep the final SQL check. For a range above 7 and up to 11, the reader could not tell whether the lower endpoint was included after the optimizer rewrote the expression. It passed on two extra observations at 7. DuckDB removed them. If a reader ever skipped a needed observation, that final check could never bring it back.

### What if DuckDB reuses a scan?

Imagine asking for two fields in one query. A shortcut that skips every pixel outside the first field would be disastrous if DuckDB reused it for the second. The rule is simple. **A saved restriction must be safe for every scan that uses it.**

In a [DuckDB developer discussion on 18 December](https://github.com/duckdb/duckdb/discussions/27525), maintainer Maxxen indicated that the extension should be able to store these hints alongside the scan when DuckDB plans the query, and that DuckDB should preserve their validity as it rewrites the plan. That guidance led us to put a proposed engine change on hold. We kept the feature off by default while we test the limits of that assumption.

We then combined the selective reader with faster code for passing values and coordinates to DuckDB. In a separate integration check, we asked for different locations in the same query, reused prepared queries with changing coordinates and repeated scans with one unrestricted branch. All 128 recorded execution checks agreed with their controls. These tests cover the query shapes we tried. They cannot guarantee the behaviour of every future optimizer rewrite.

The integrated prototype kept the four value requests and 64 output rows for the time series. Its local first-query median was 4.39 ms, compared with 4.52 ms for the earlier selective reader in this same check. With just three runs per configuration, the useful finding is that the combined reader still did the same small amount of work. The bigger change came when we needed **every** value. [Part two](reductions.md) follows that calculation.

### Choosing the work for one scan

The [research quickstart](https://github.com/DonvanGrobler/duckdb-zarr/blob/8aaa3a183b84f6f5e8e85ced5691a5b5d2abb3ad/research/QUICKSTART.md) builds the extension on Linux x86-64 with stock DuckDB 2.0.1 and generates a small array. In the [point example](https://github.com/DonvanGrobler/duckdb-zarr/blob/8aaa3a183b84f6f5e8e85ced5691a5b5d2abb3ad/research/examples/basic-selection/README.md), we ask for the same location on 16 dates. The path below is relative to the folder containing the generated store.

```sql
SELECT t, value
FROM read_zarr_experimental('demo.zarr', pruning := 'cell')
WHERE x = 4 AND y = 8
ORDER BY t;
```

The WHERE clause tells us **which observations** we want. The optional argument tells the reader **how early to narrow the search**. Leave it out or use `'off'` to let DuckDB filter the scan. Use `'chunk'` to skip irrelevant chunks or `'cell'` to narrow the rows emitted from those chunks too. The setting belongs to this function call, so two scans in one query can choose different modes.

In a separate eight-cell check with a repeated coordinate, all three choices returned the same two matches. The difference was visible before the final SQL filter.

| Mode | Value requests on local HTTP | Rows passed to DuckDB |
|---|---:|---:|
| Omitted or `'off'` | 4 | 8 |
| `'chunk'` | 2 | 4 |
| `'cell'` | 2 | 2 |

You can [run the eight-cell check](https://github.com/DonvanGrobler/duckdb-zarr/blob/8aaa3a183b84f6f5e8e85ced5691a5b5d2abb3ad/research/tests/advisory/README.md) on the public research branch. The earlier speed measurements used a process-wide setting. In a smaller replay, choosing the mode in SQL preserved the results and the observed value requests.

## What does a coordinate mean?

The example above uses grid indices. An analyst usually has a location on a map. Some datasets store every horizontal and vertical coordinate explicitly. On a regular grid, a publisher can instead store a rule that converts row and column positions into map coordinates, together with the coordinate reference system.

A separate private prototype read the [spatial](https://github.com/zarr-conventions/spatial/blob/v0.1/README.md) and [projection](https://github.com/zarr-conventions/proj/blob/v0.1/README.md) conventions at version 0.1. It reconstructed the centres of cells on a synthetic north-up grid from that rule. In one untimed, unsharded example, enabling the private planning bridge cut successful value requests for a window from 128 to one. The public reader still needs explicit coordinates for the projected-axis examples in this article. For irregular boundaries we also tried a conservative rectangle around a known shape and kept an exact spatial test to remove extra cells. We supplied the rectangle explicitly. Automatically inferring it from a geometry in SQL remains future work.

## Taking the question to a real map

[Taylor Geospatial’s republication of the Meta/WRI Canopy Height Model V2](https://source.coop/tge-labs/meta-chm-v2) gave us a stringent test of what the word “support” means. It offers COGs, a geographic catalog in GeoParquet and a virtual GeoZarr backed by Icechunk. The virtual array points to existing image data.

DuckDB’s COG reader could sample the original TIFF. Our Zarr reader could not open the virtual Icechunk store directly. We therefore made a physical Zarr copy of a 4,096 × 4,096 window, preserving the original grid. All 16,777,216 encoded pixels matched the reference.

![Successful value requests for the materialised canopy crop. Automatic selection reduced reads from 253 to 1 for a point, 4 for a small window and 16 for a larger one. Both readers used 253 for the entire crop.](figures/canopy.svg)

*Successful value requests for the materialised canopy crop. Automatic selection reduced reads from 253 to 1 for a point, 4 for a small window and 16 for a larger one. Both readers used 253 for the entire crop.*

One point illustrates what the analyst gains. Its value payload fell from 3,993,424 bytes to 23,205 bytes. A single query also connected the 19 m measurement to the intersecting tile in the publisher’s GeoParquet catalog and returned its identifier and file size.

![The query used the physical canopy crop and the publisher’s tile catalog. The drawing shows how the records relate.](figures/join.svg)

*The query used the physical canopy crop and the publisher’s tile catalog. The drawing shows how the records relate.*

These measurements apply only to our physical crop. We counted successful value requests, excluding metadata and missing keys. Three zero-filled chunks were absent from the store. A further limitation concerns what the pixels mean. Across the crop, 4,765,733 cells contained zero. We could not distinguish genuinely treeless locations from missing coverage in that encoding. A faster mean over those cells still cannot tell us the mean height of valid canopy.

In a separate local test of the stock-engine prototype, we used an earlier copy of the same pixels with different root metadata. For a 1,024 × 1,024 window, the first-query median fell from 3,337 ms with selection disabled to 222 ms with automatic selection. Explicit bounds took 235 ms. For the entire crop the direction changed between first and repeat queries. Choosing which cells to skip helps most when there are cells to skip.

## What happens when every chunk is needed?

We could read a real soil-moisture observation directly from [ESA’s CCI COMBINED v07.1 Zarr archive](https://catalogue.ceda.ac.uk/uuid/c7e974411cfe4cf99cb077f7cb4d75d4/). To measure queries repeatedly, we copied the publisher’s metadata and nine compressed value objects unchanged.

One date at one point needed only one value chunk. Over 122 days, every window we tested needed the same nine. Each source chunk spanned all latitudes and half the longitudes for up to 16 days. A smaller field could change the answer without changing the number of value bytes transferred.

The next opportunity lay inside the reader. If an analyst asks for one average, why pass 228,384 individual measurements into the database? Could the reader send nine summaries instead? [Part two](reductions.md) follows that experiment and explains why missing observations make it trickier than averaging nine averages.

## Back to the 16 fields

We created 40 weekly images of the normalised difference vegetation index (NDVI), a measure of vegetation greenness. Each image contained 32 × 32 pixels. We stored the series in two Zarr layouts with geospatial metadata and explicit projected coordinates. DuckDB read parcel boundaries from GeoParquet, rainfall from Parquet, and crop and soil attributes from a table.

The reader could use dates and coordinates to narrow the search. DuckDB’s spatial extension then decided which fields contained the remaining pixel centres. We excluded centres on boundaries. Across the whole grid, 839 centres belonged to a parcel and 185 were outside or on an edge.

For a **15 × 15 window over 16 weeks**, the stored layout changed the number of requests. The time-grouped layout needed eight value requests with selection enabled, down from 80. The spatial layout needed 64, down from 640. On both layouts, the local HTTP server sent 16,384 bytes of vegetation values instead of 163,840. For the entire season and grid, selection saved zero value bytes.

That 90% saving came from the rectangle and the dates we supplied in SQL. The reader did not infer either from the polygons. The spatial join, weekly averages, episode detection and rainfall totals all happened in DuckDB.

For this demonstration, a week counted as low if at least 75% of a parcel’s assigned pixels had valid readings and the mean NDVI was below 0.35. We required at least three consecutive low weeks. A missing or poorly observed week broke the sequence. These are illustrative choices. A crop specialist would need to define and validate a suitable rule for a real season.

![Eight hatched parcels met the synthetic rule. The other eight had no qualifying episode.](figures/02-stress-map.svg)

*Eight hatched parcels met the synthetic rule. The other eight had no qualifying episode.*

**Eight fields had nine qualifying episodes.** P05, P09 and P13 had the longest runs, each with eight weekly observations and 24 mm of rain across those weeks. They were all barley fields, on sand, clay and silt respectively. We designed these patterns into the data, so they tell us nothing about whether a particular soil or crop causes stress.

The parcel that best tests the analysis is one the map leaves unhatched. P03 had four low readings. Why didn’t it qualify? [Part two](reductions.md) shows how a missing week changes the answer.

The practical benefit is that one SQL workflow can follow a measurement from a pixel into a field, a run of dates and a table of crop characteristics. For example, once the [parcel workflow](https://github.com/DonvanGrobler/duckdb-zarr/blob/8aaa3a183b84f6f5e8e85ced5691a5b5d2abb3ad/research/examples/agricultural-analytics/workflow.sql) has built its views, we can ask which barley fields had the longest episodes.

```sql
SELECT parcel_id, longest_observations, stress_precip_mm
FROM ranked_parcels
WHERE crop = 'Barley' AND episodes > 0
ORDER BY longest_observations DESC, parcel_id;
```

A shared SQL interface could also give a language model one way to express the joins, filters and calculations. A useful assistant would still need to show the chosen variables, dates, units and missing-data rules. A query can run perfectly while answering the wrong agricultural question.

For an archive team, a useful first test costs little. Pick a question people repeatedly ask, count the objects the reader actually fetches, then repeat with explicit bounds. If the count drops sharply, improving the reader may save a costly rewrite of the archive. If both counts are high, examine the layout. If both counts are low and the query is still slow, follow the observations into the calculation.

## What’s next for a field drawn on a map?

We supplied the dates and a rectangle around the area of interest. A farmer could instead draw the field boundary on a map. First we need the reader to recover the same pixel centres when a store supplies only the grid rule. Then we can test whether a supplied polygon can drive the same selective reads while DuckDB checks the exact shape.

**[Continue to part two — What if every chunk is needed?](reductions.md)**

---

## How we tested

- **Storage layout and pruning.** The two Zarr layouts ran on the same reader. The earlier filtering experiments used a private planning bridge. The later stock-engine tests used the public DuckDB C API v2 with advisory filters. The 20-case comparison covers four selective questions across five layouts, with five interleaved runs per case and transport. First queries and immediate repeats were recorded separately. We retained operating-system caches.
- **Integration.** We checked the combined reader on synthetic data in three interleaved blocks per transport. The separate stock-reader canopy replay used local files. The original canopy and soil-moisture checks predate the public snapshot.
- **Agriculture.** The demonstration used projected coordinates in EPSG:32632, 16 synthetic parcels and strict containment of pixel centres. The regional window included every assigned centre of each selected parcel. Its byte counts are individual loopback observations for the vegetation values alone.
- **Related work.** For a complementary experiment on map display, see the [rio-tiler tile request study](https://cogeotiff.github.io/rio-tiler/latest/blog/2026/11/19/anatomy-of-a-tile-request-cog-vs-geozarr/).

*Try it yourself.* The examples use DuckDB-Zarr [revision `8aaa3a183b`](https://github.com/DonvanGrobler/duckdb-zarr/tree/8aaa3a183b84f6f5e8e85ced5691a5b5d2abb3ad). Follow the [quickstart](https://github.com/DonvanGrobler/duckdb-zarr/blob/8aaa3a183b84f6f5e8e85ced5691a5b5d2abb3ad/research/QUICKSTART.md) to build the extension from source. Installing the community extension gives you a different build. The [scope and limitations](https://github.com/DonvanGrobler/duckdb-zarr/blob/8aaa3a183b84f6f5e8e85ced5691a5b5d2abb3ad/research/LIMITATIONS.md) describe which queries can use the experimental reader.

### Data and acknowledgements

We thank the European Space Agency’s Climate Change Initiative, the Soil Moisture CCI project, the individual sensor and data providers, and the Centre for Environmental Data Analysis (CEDA). We used the archived release below to keep the measurements reproducible.

Dorigo, W., Preimesberger, W., Moesinger, L., Pasik, A., Scanlon, T., Hahn, S., Van der Schalie, R., Van der Vliet, M., De Jeu, R., Kidd, R., Rodriguez-Fernandez, N. and Hirschi, M. (2023). [ESA Soil Moisture Climate Change Initiative (Soil_Moisture_cci), COMBINED product, Version 07.1](https://catalogue.ceda.ac.uk/uuid/c7e974411cfe4cf99cb077f7cb4d75d4/). NERC EDS Centre for Environmental Data Analysis. Cited 22 December 2026. [Version 07.1 collection](https://doi.org/10.5285/ea3eb0714dc6402b905fe9f7ee50dbbc) · [Data terms](https://artefacts.ceda.ac.uk/licences/specific_licences/esacci_soilmoisture_terms_and_conditions.pdf).

For the data record and its methods, see [Gruber et al. (2019)](https://doi.org/10.5194/essd-11-717-2019) and [Dorigo et al. (2017)](https://doi.org/10.1016/j.rse.2017.07.001).

The [canopy data](https://source.coop/tge-labs/meta-chm-v2) are © Meta / Data for Good, created with World Resources Institute and repackaged by Taylor Geospatial Engine Labs under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). We cropped and re-encoded a window without resampling. See [Tolan et al. (2024)](https://arxiv.org/abs/2304.07213) and [Brandt et al. (2026)](https://arxiv.org/abs/2603.06382).

*Disclosure.* Donvan Grobler directed this independent research. ChatGPT, Codex and Dot assisted with development, testing, analysis, illustrations and writing. The linked fork is experimental. The findings are the author’s own.
