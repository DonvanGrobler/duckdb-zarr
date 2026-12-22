-- Inputs: selected_observations, parcel_polygons, precipitation, parcel_attributes, season_dates.
-- Coordinates are projected pixel centres. ST_Contains deliberately excludes polygon edges.
CREATE OR REPLACE TEMP VIEW parcel_pixels AS
SELECT p.parcel_id, s.time AS date, s.x, s.y, s.ndvi
FROM selected_observations AS s
JOIN parcel_polygons AS p ON ST_Contains(p.geometry, ST_Point(s.x, s.y)::GEOMETRY('EPSG:32632'));

CREATE OR REPLACE TEMP VIEW parcel_daily AS
WITH observed AS (
  SELECT parcel_id, date, count(*) AS pixel_count, count(ndvi) AS valid_count,
         avg(ndvi) AS ndvi_mean
  FROM parcel_pixels GROUP BY parcel_id, date
), membership AS (
  SELECT parcel_id, max(pixel_count) AS pixel_count FROM observed GROUP BY parcel_id
)
SELECT m.parcel_id, d.date, coalesce(v.valid_count, 0) AS valid_count, m.pixel_count,
       v.ndvi_mean, r.precip_mm,
       4 * coalesce(v.valid_count, 0) >= 3 * m.pixel_count AS eligible
FROM membership AS m CROSS JOIN season_dates AS d
LEFT JOIN observed AS v USING (parcel_id, date)
LEFT JOIN precipitation AS r USING (parcel_id, date);

CREATE OR REPLACE TEMP VIEW stress_episodes AS
WITH marked AS (
  SELECT *, count(*) FILTER (WHERE NOT coalesce(eligible AND ndvi_mean < 0.35, false))
    OVER (PARTITION BY parcel_id ORDER BY date ROWS UNBOUNDED PRECEDING) AS gap
  FROM parcel_daily
)
SELECT parcel_id, min(date) AS start_date, max(date) AS end_date,
       count(*) AS observations, sum(precip_mm) AS precip_mm
FROM marked
WHERE eligible AND ndvi_mean < 0.35
GROUP BY parcel_id, gap HAVING count(*) >= 3;

CREATE OR REPLACE TEMP VIEW ranked_parcels AS
WITH rollup AS (
  SELECT parcel_id, count(*) AS episodes, max(observations) AS longest_observations,
         sum(observations)::BIGINT AS total_stress_observations, sum(precip_mm) AS stress_precip_mm
  FROM stress_episodes GROUP BY parcel_id
)
SELECT p.parcel_id, p.crop, p.soil, coalesce(e.episodes, 0) AS episodes,
       coalesce(e.longest_observations, 0) AS longest_observations,
       coalesce(e.total_stress_observations, 0) AS total_stress_observations,
       coalesce(e.stress_precip_mm, 0.0) AS stress_precip_mm
FROM parcel_attributes AS p JOIN (SELECT DISTINCT parcel_id FROM parcel_daily) USING (parcel_id)
LEFT JOIN rollup AS e USING (parcel_id);
