# ArcGIS Pro toolboxes

## DRC_MapSeries.pyt: Make Map Series

Automates map layouts with `arcpy.mp`. Pick one or more measurements, years and a
statistic (Median, Mean, Min, Max); the tool makes one layout page per
measurement x year and exports each to PDF and/or PNG, plus `map_series_index.csv`
and, optionally, one combined multi-page PDF.

- Input: `SiteYear_Summary` in `DRC_TimeExplorer.gdb` (built by the year-geodatabase script).
- Output: `MapSeries_Sites` in the same gdb, the layout "DRC Map Series Layout"
  (built on the first run, reused after, so manual styling is kept), and the exported maps.
- Units are never converted. Sites with only flagged or missing values are drawn
  grey as "No numeric value", not dropped or shown as zero.
- By default all years of a measurement share the same classes, so maps are comparable.

**Use:** in ArcGIS Pro, Catalog pane > Toolboxes > Add Toolbox > `DRC_MapSeries.pyt`.
No pandas needed.

Status: plain-Python helpers tested; ArcGIS Pro run still to be confirmed.
