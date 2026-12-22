# How DuckDB calculated one average from nine chunks

**Donvan Grobler** · 22 December 2026 · DuckDB and GeoZarr · Part 2 of 2

*What happens when a query needs every chunk? [Read part one](reader.md) or [try the small example](#a-small-check-before-using-a-real-archive).*

We asked DuckDB for the mean soil moisture across a region over 122 days. On a local copy of the original Zarr chunks, the ordinary SQL query took 944 milliseconds. An experimental function took 87 milliseconds. These were median first-query times over five runs.

What changed? The reader sent DuckDB **nine summaries in place of 228,384 rows**. In separate HTTP tests on the same computer, both queries requested exactly the same nine compressed value objects.

[Part one](reader.md) followed a query from its SQL filters to the chunks it needed. This time we followed the data in the other direction, from decoded chunks into the database. The question was how much information needed to cross that boundary.

A calculation that combines many observations into a smaller result is called a *reduction*. We explicitly asked the reader to perform one while processing each decoded chunk. DuckDB still had to finish the calculation. The first thing to decide was what should count as an observation.

## Start with the denominator

We selected 36 latitude rows and 52 longitude columns from [ESA CCI Soil Moisture COMBINED v07.1](https://catalogue.ceda.ac.uk/uuid/c7e974411cfe4cf99cb077f7cb4d75d4/), from 1 April through 31 July 2020. That gives 228,384 cell-days. Of those, 44,168 were missing.

We wanted the mean of the 184,216 valid measurements, giving every valid cell-day equal weight. This differs from averaging the daily means. Imagine one clear day with 100 valid observations and a second day with only one. Averaging the two daily means gives the lone measurement as much influence as the other 100 combined.

![Both answers are meaningful. Which one to use depends on whether the question gives equal weight to dates or to observations.](figures/weights.svg)

*Both answers are meaningful. Which one to use depends on whether the question gives equal weight to dates or to observations.*

The same problem appears when merging chunks. Each partial result needs a sum and a valid count. Add the sums, add the counts, then divide once. Keep the number of selected cells separately so that a day with no valid observations can still appear in the output. Five dates in our smaller window had exactly that property.

For this study we treated the source sentinel of −9999 as missing. We applied no additional quality mask. The larger window covered cell centres from 43.125° to 51.875° N and 5.125° to 17.875° E. Its mean was **0.279573 m³/m³**. This is an equal-cell statistic over a geographic grid. A physical-area mean would require appropriate weights.

## Where the original time went

In an early test on a synthetic 64-date grid, Xarray completed a full spatial-layout mean in about 71 ms. The signed DuckDB-Zarr v0.2.2 reader on DuckDB 1.5.6 took about 785 ms. Those were warm local medians from five runs. We kept that result because it exposed a question that early filtering alone could never answer. What can a reader skip when every value matters?

A later diagnostic held retrieval steady. Two windows touched the same 64 spatial chunks, but one selected 16,384 cells and the other 1,048,576. The grouped local query rose from 10.05 to 255.32 ms. Running the grouping over tables prepared in advance took 0.81 and 6.49 ms. The plans differed, so subtracting the measurements would give a misleading estimate of the cost of any one function. The profiles nevertheless pointed us toward the work inside the scan.

We first made the existing reader more efficient at producing individual values and coordinates. In separate matched loopback tests the dense value change lowered a global mean from 478 to 244 ms. The coordinate change lowered a full-grid per-date calculation from 556 to 330 ms. Each test started from a different build, so the two savings cannot be added.

Then we changed what the reader returned.

## Let the chunk carry a summary

A conventional scan produces a row for each selected cell. DuckDB can then filter, join or group those rows however the query demands. That flexibility is valuable when we want to know which individual observations exceeded a threshold.

To calculate a mean, a worker can decode a chunk, check each selected cell for validity and send on a small partial result. Other workers do the same. DuckDB merges those results, grouping by the actual time coordinate when requested. A global calculation needs no per-cell coordinate columns in the result stream.

The first native prototype, B5a, cut the schema-matched 128 × 128 per-date query from 308.75 to 45.32 ms on the temporal layout over local HTTP. We repeated the comparison after finding that some group keys and extrema had different output types. The figures here use the matching types.

That early reducer also rejected common Float32 measurements such as 0.1. A vegetation index rarely has the courtesy to land on a convenient numerical grid.

## Getting the same sum in a different order

Parallel workers finish in different orders. Ordinary floating-point addition can lose a small term when adding numbers of very different sizes. Later cancellation can make that lost term the most important part of the answer.

Our second prototype, B5b, exploits a property of the stored data. Every finite Float32 value is an integer multiple of 2⁻¹⁴⁹. We can add those integer coefficients exactly within the supported observation-count bound. The implementation uses a 384-bit accumulator inside a 56-byte partial state. It merges the states and rounds the finite sum once to Float64, using nearest-even rounding.

This reproduces the sum of the **stored values** across worker and chunk merge orders. It cannot restore precision lost when a measurement was originally encoded. The mean divides the rounded sum by the count. Across the tested cases the largest difference from the independent mean reference was one unit in the last place, roughly one representable step at that magnitude. We do not guarantee a correctly rounded rational mean for every possible input.

The numerical suite included 2,500 randomized exact-rational checks, 310 positive SQL executions and six expected rejections. It covered cancellation, extreme magnitudes, missing chunks and prepared executions. Valid zero contributes to the count. A storage fill value can be valid. A SQL-valid NaN also counts, which matters when comparing with software that skips NaNs by default.

![First-query global mean on the controlled temporal layout. General Float32 arithmetic costs more than the restricted implementation, while both beat ordinary SQL in this test.](figures/precision.svg)

*First-query global mean on the controlled temporal layout. General Float32 arithmetic costs more than the restricted implementation, while both beat ordinary SQL in this test.*

In the local controlled test on the time-grouped array of 64 dates and 256 × 256 cells, general Float32 support raised the global mean time from 16.16 to 28.46 ms. Optimized ordinary SQL took 72.52 ms. Over loopback HTTP the corresponding times were 71.04, 92.63 and 151.30 ms. Small queries did not reliably benefit. One synthetic temperature selection took about 7% longer with the reducer.

## The query we ran

Here is the soil-moisture calculation with the cache path shortened. The stored time coordinates are integer day keys. We checked their correspondence to calendar dates before running the query.

```sql
SELECT
    coalesce(sum(valid_count), 0)::BIGINT AS n,
    b5b_sum(partial_exact) AS total,
    b5b_sum(partial_exact)
        / nullif(coalesce(sum(valid_count), 0)::BIGINT, 0) AS mean,
    min(partial_min)::FLOAT AS lo,
    max(partial_max)::FLOAT AS hi
FROM read_zarr_reduce_b5b(
    'original_cache.zarr',
    array_path := '/sm',
    decode_times := false,
    bounds := [
        ['time', '18353', '18474'],
        ['lat', '43.125', '51.875'],
        ['lon', '5.125', '17.875']
    ]
);
```

These functions belong to our experimental extension. Both the reducer and the later integrated selective reader run on unmodified DuckDB 2.0.1. An ordinary `AVG` still takes the standard SQL path. The reader performs the early reduction only when we call `read_zarr_reduce_b5b` explicitly.

The distinction matters for correctness. If the reader summarizes a chunk before applying a condition such as “keep only observations above 0.25”, the individual values needed to check the condition are gone. We used the ordinary SQL path for that threshold. For monthly results, we merged daily partials by month in SQL.

### A small check before using a real archive

The [research quickstart](https://github.com/DonvanGrobler/duckdb-zarr/blob/8aaa3a183b84f6f5e8e85ced5691a5b5d2abb3ad/research/QUICKSTART.md) generates a 16 × 32 × 32 array. With the ordinary reader and the reduction extension loaded, the two queries below should both return 16,384 valid observations and a mean of 11.5625.

```sql
SELECT count(value), avg(value)
FROM read_zarr('demo.zarr');

SELECT sum(valid_count),
       b5b_sum(partial_exact) / nullif(sum(valid_count), 0)
FROM read_zarr_reduce_b5b('demo.zarr');
```

The named pruning option from part one belongs to the experimental scan. To restrict this reduction to part of the array, pass the bounds to the reducer itself. Once a chunk has become a sum and a count, a later WHERE clause cannot pick out individual pixels.

## What happened on the publisher’s layout?

We checked one observation directly at the public origin. On 1 April 2020, the published value at 51.875° N, 5.125° E matched the cached Float32 value. For timing we used byte-for-byte copies of the original Zarr v2 metadata and value objects. We kept the publisher’s compression and chunk geometry.

All 122-day workloads touched nine value objects containing 64,897,891 compressed bytes. The broad spatial chunks contain about 74.65 million decoded positions. Only 228,384 belonged to the larger selection. Separate profiles showed that the ordinary scan emitted that many rows. The explicit reduction emitted nine partial states for the whole window or 122 for daily results.

![A separate scan profile counted rows and partial states. Paired HTTP traces confirmed identical value requests. The mean is shown in m³/m³.](figures/states.svg)

*A separate scan profile counted rows and partial states. Paired HTTP traces confirmed identical value requests. The mean is shown in m³/m³.*

![First and repeat local query times for the selected soil-moisture window. Ordinary SQL and Dask switch positions on repeat. The explicit reducer remains fastest in this setup.](figures/soil.svg)

*First and repeat local query times for the selected soil-moisture window. Ordinary SQL and Dask switch positions on repeat. The explicit reducer remains fastest in this setup.*

| First query, median milliseconds | Local SQL | Local reducer | Loopback SQL | Loopback reducer |
|---|---:|---:|---:|---:|
| Entire selected window | 944.0 | 86.5 | 946.6 | 188.7 |
| Daily, larger window | 985.1 | 95.0 | 947.7 | 169.9 |
| Daily, smaller window | 873.7 | 86.6 | 809.6 | 163.5 |
| Monthly, larger window | 1,005.5 | 90.4 | 863.8 | 176.3 |

The reducer finished ahead of ordinary SQL in all 80 paired temporal aggregation comparisons across four workloads, two access paths, first and repeated queries, and five blocks. All 40 paired HTTP checks matched on value requests. Median local CPU time for the whole selection fell from 954 to 159 ms. Peak process memory did not consistently decrease.

The request traces rule out a smaller value download as the explanation for these paired results. The reader also did less work passing individual values and coordinates to DuckDB. Our timings combine selection, row production and aggregation, so they cannot assign a precise share of the saving to each stage.

This supports a benefit from changing execution at the reader boundary. It does not isolate a cost per row. The implementations differ in selection, arithmetic, vector production and merging. Both still fetch and decode chunks.

## Once the reader is faster, is summarizing still worth it?

We went back to a synthetic cube with 64 dates and a grid of 256 × 256 cells. We combined the improvements to value and coordinate handling with the selective reader from part one. In the same DuckDB connection we could now use the familiar reader, opt into automatic selection or call the explicit reduction function. The reducer still takes its own bounds. It cannot inherit a WHERE clause from a different scan.

For the **mean of the entire synthetic cube**, every value matters. In this follow-up, the earlier selective reader took 301.27 ms locally. With the integrated reader, the same ordinary SQL mean took 56.61 ms. Asking for summaries inside each chunk brought that down to 52.98 ms. Most of the time saving came before we changed the way we calculated the mean.

Now change the question. How did the mean across a **64 × 64 window** vary from date to date? The ordinary query grouped observations by date. The reducer supplied partial sums and counts for each date. The local median fell from 80.12 to 8.85 ms, about nine times as fast.

![Local first-query medians in the integration check. For a single global mean the two paths finished within four milliseconds of each other. For 64 date groups the explicit reduction saved about 71 milliseconds.](figures/integration.svg)

*Local first-query medians in the integration check. For a single global mean the two paths finished within four milliseconds of each other. For 64 date groups the explicit reduction saved about 71 milliseconds.*

Over loopback HTTP, the first whole-cube mean actually took longer with the reducer, 303.17 ms versus 283.64 ms. The order reversed on the immediate repeat. Both paths fetched the same 256 chunks. For the grouped window, the first HTTP median fell from 141.48 to 48.13 ms.

These were three-block checks on a synthetic array, separate from the ESA study above. For a new dataset, we would start with ordinary SQL and measure the calculation people actually run. When most of the rows go straight into a small set of groups, the explicit reducer is worth testing.

## Where Xarray and Dask fit

The local Xarray/Dask comparison used the source chunk layout and two workers, including opening the store, slicing and computing. For the whole window its first median was 1,743 ms. An immediate repeat took 538 ms, faster than the ordinary SQL repeat of 758 ms. The explicit reducer took 61 ms on repeat. The SQL measurements exclude engine loading. These timings describe the tested workflows, with their different setup costs.

A different workload gave Dask a clear advantage. On a 928 MiB decoded synthetic cube we grouped by pixel across time, a different operation from producing one mean per date. Over loopback HTTP, with a 320 MiB configuration, a Dask strategy that chose chunks to fit the budget took 10.17 seconds of wall time. The earlier DuckDB reader took 69.19 seconds. Dask used more sampled resident memory. Across the broader resource study, 98 of 100 attempts completed with exact answers, including a balanced set of 96. Two generic automatic Dask attempts failed.

Increasing the DuckDB memory setting brought no repeatable gain there. We did not enforce an identical operating-system memory cap. SQL spared us from choosing computational chunks for the supported reductions. It did not solve scheduling for arbitrary array operations or machine learning.

## What we would keep under test

The larger integer workload gave us a warning. Against B5a, first-query B5b medians were 45.5% and then 14.6% slower in two runs. Twelve fresh pairs on a different host with rebuilt binaries did not reproduce that large effect. The median paired change was +0.96% initially and +3.35% on repeat. These are different summaries on different machines. We retained the regression check and have no confirmed cause.

The current implementation handles one eligible dense variable with explicit bounds and optional supported integer time grouping. Float64 reductions, packed values, external quality masks and WebAssembly still need work. Ordinary scans remain essential when the next operation needs individual cells.

## The missing week that changed the map

Return to P03, the wheat field in [part one](reader.md). NDVI is a satellite-derived index of vegetation greenness. In our **synthetic** season, we asked for at least three consecutive weekly observations with mean NDVI below 0.35. We also required valid measurements for at least 75% of the assigned pixels.

| Scheduled observation | P03 mean NDVI | Consecutive low readings |
|---|---:|---:|
| 25 May | 0.236 | 1 |
| 1 June | 0.236 | 2 |
| 8 June | No valid pixels | 0 |
| 15 June | 0.237 | 1 |
| 22 June | 0.237 | 2 |

Dropping 8 June before looking for consecutive weeks turns two short runs into one apparent four-week episode. We kept every scheduled date, including those with no valid observations. A SQL window function counted breaks in the sequence. Only then did we select the low weeks and group them into episodes.

The same gap mattered differently in P01, a barley field. Four low readings before the gap qualified, as did three after it. Rainfall summed to 12 mm for the first episode and 9 mm for the second.

![P01 had no valid observations on 8 June. The shaded periods show two qualifying episodes. The missing week interrupts the line.](figures/03-stress-series.svg)

*P01 had no valid observations on 8 June. The shaded periods show two qualifying episodes. The missing week interrupts the line.*

We ran the deliberately incorrect calculation too. Across all 16 parcels, removing dates with less than 75% coverage before identifying runs produced **12 episodes instead of nine**. The error can create episodes in some fields and merge separate ones in others. Checking just the total can hide both problems.

![All four barley and four maize parcels qualified in this invented dataset. Two of four parcels qualified in each soil class. These associations were designed into the example.](figures/05-characteristics.svg)

*All four barley and four maize parcels qualified in this invented dataset. Two of four parcels qualified in each soil class. These associations were designed into the example.*

So where should the reduction happen? In a separate rectangular selection across all 40 dates, the explicit reducer combined 8,708 valid observations into a mean NDVI of 0.53148. That answered a question about the region as a whole. It discarded the sequence we needed for P03. For the parcel analysis, we used ordinary scans, a spatial join and one summary per parcel per scheduled date. Once we had those summaries, we could discard the individual pixels and still answer the question.

## What’s next for a parcel average?

Before calculating coverage, we need to agree on which pixels belong to the parcel. In P03, 49 pixel centres fall strictly inside the field and another 23 fall on its edges. Including those edges changes the minimum number of valid readings from 37 to 54. Even with perfect arithmetic, two different boundary rules can produce two different answers.

The next experiment starts with a field boundary and a date range. Can the reader derive a safe search window, keep the exact spatial test and reproduce the same 49 centres and the missing week? Until that works, we supply the coordinate limits ourselves.

For a new analysis, decide what you need to keep before asking for a faster average. A mean over a season can lose the missing week. A mean over a rectangle can lose the field.

---

## How we tested

- **Soil moisture.** We compared the ordinary reader with the explicit reducer on native, unpacked Float32 data using DuckDB 2.0.1, two SQL threads, a 512 MiB engine setting and five shuffled blocks. We timed first queries after setup in fresh processes and kept immediate repeats separate. One block overlapped diagnostics and was replaced before scoring. All 230 scored soil-moisture executions matched the independent reference within the specified checks. The first-query table covers the four aggregate workloads. The 80 paired observations include repeats of those workloads.
- **Synthetic arrays.** The controlled Float32 comparison used matched builds on DuckDB 2.0.1. The later integration check covered eight workloads in three interleaved blocks per transport. All 528 timed outputs matched their references. These checks do not update the soil-moisture timings.
- **Synthetic parcels.** We checked 24 combinations of layout, scan mode, spatial and temporal scope, and transport against a separate Python reference. The illustrative weekly threshold has no agronomic validation.

*Try it yourself.* The [native reduction example](https://github.com/DonvanGrobler/duckdb-zarr/blob/8aaa3a183b84f6f5e8e85ced5691a5b5d2abb3ad/research/examples/native-reductions/README.md) uses DuckDB-Zarr [revision `8aaa3a183b`](https://github.com/DonvanGrobler/duckdb-zarr/tree/8aaa3a183b84f6f5e8e85ced5691a5b5d2abb3ad) on stock DuckDB 2.0.1 for Linux x86-64. It generates its own data. The nine ESA objects used for the measurements remain outside the repository. The [parcel example](https://github.com/DonvanGrobler/duckdb-zarr/blob/8aaa3a183b84f6f5e8e85ced5691a5b5d2abb3ad/research/examples/agricultural-analytics/README.md) uses the ordinary spatial join for field boundaries and demonstrates the reducer separately on a rectangular window.

### Data and acknowledgements

We thank the European Space Agency’s Climate Change Initiative, the Soil Moisture CCI project, the individual sensor and data providers, and the Centre for Environmental Data Analysis (CEDA). We used the archived release below to keep the measurements reproducible.

Dorigo, W., Preimesberger, W., Moesinger, L., Pasik, A., Scanlon, T., Hahn, S., Van der Schalie, R., Van der Vliet, M., De Jeu, R., Kidd, R., Rodriguez-Fernandez, N. and Hirschi, M. (2023). [ESA Soil Moisture Climate Change Initiative (Soil_Moisture_cci), COMBINED product, Version 07.1](https://catalogue.ceda.ac.uk/uuid/c7e974411cfe4cf99cb077f7cb4d75d4/). NERC EDS Centre for Environmental Data Analysis. Cited 22 December 2026. [Version 07.1 collection](https://doi.org/10.5285/ea3eb0714dc6402b905fe9f7ee50dbbc) · [Data terms](https://artefacts.ceda.ac.uk/licences/specific_licences/esacci_soilmoisture_terms_and_conditions.pdf).

For the data record and its methods, see [Gruber et al. (2019)](https://doi.org/10.5194/essd-11-717-2019) and [Dorigo et al. (2017)](https://doi.org/10.1016/j.rse.2017.07.001).

*Disclosure.* Donvan Grobler directed this independent research. ChatGPT, Codex and Dot assisted with development, testing, analysis, illustrations and writing. The linked fork is experimental. The findings are the author’s own.
