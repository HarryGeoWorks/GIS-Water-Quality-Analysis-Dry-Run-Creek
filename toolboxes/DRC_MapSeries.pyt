# -*- coding: utf-8 -*-
"""
DRC_MapSeries.pyt
=================
One ArcGIS Pro Python toolbox, one tool: "Make Map Series".

Pick one or more measurements, one or more years and a statistic. The tool makes
ONE LAYOUT PAGE PER (measurement x year) and exports each page to PDF and/or PNG,
so 3 measurements x 11 years = 33 finished maps from one run.

How it works (each part is a numbered section below, small enough to review alone):
  1. Settings and plain-Python helpers (no arcpy, so they can be tested anywhere)
  2. Read SiteYear_Summary from DRC_TimeExplorer.gdb (made by 05_build_year_gdb)
  3. Write MapSeries_Sites: one point per site x year x measurement, with the
     chosen statistic in Value and a size/colour class 0-5 in SizeClass
  4. Get or build the map and the layout (map frame, title, legend, north arrow,
     scale bar, note). Built once; after that the SAME layout is reused, so you can
     restyle it by hand in Pro and every later run keeps your changes.
  5. Loop: for each page set the layer's definition query, the title and note
     text, then export. Optionally join all PDFs into one multi-page PDF.
  6. The toolbox classes (parameters, dropdown lists, execute)

Rules carried over from the database work (preserve first):
  * Statistics come from SiteYear_Summary, where only ResultFlag = 'Numeric'
    values were used. Flagged and missing cells are counted, never averaged.
  * A site with no numeric value that year is still drawn, as a small grey
    "No numeric value" point, not dropped and not shown as zero.
  * Units are never converted: "Chloride | ppm" and "Chloride | mg/L" are
    different measurements and get different maps.
  * By default every year of one measurement uses the SAME classes, so a big red
    circle in 2016 and in 2024 means the same range of values.

Layout element names the tool looks for (if you make your own layout, give its
text elements these names in Pro: Element > Properties > Name):
  DRC_Title, DRC_Subtitle, DRC_Note, DRC_Legend   (missing ones are skipped)

No pandas: only arcpy, csv, os, re and datetime.
"""

import csv
import datetime as dt
import os
import re

import arcpy

# ---------------------------------------------------------------------------
# 1. Settings and plain-Python helpers
# ---------------------------------------------------------------------------
DEFAULT_GDB = r"D:\GIS_RESEARCH\00_Iowa_WaterQuality\02_ArcGIS\DryRunCreek\TimeExplorer\DRC_TimeExplorer.gdb"
SUMMARY_FC = "SiteYear_Summary"
OUT_FC = "MapSeries_Sites"
LAYER_NAME = "DRC sites"
STAT_FIELDS = {"Median": "MedianVal", "Mean": "MeanVal", "Min": "MinVal", "Max": "MaxVal"}
SHARED, PER_MAP = "Same classes for every year (comparable)", "Own classes for each map"

# class 0 = no numeric value; 1 (low) ... 5 (high)
SIZES = {0: 6, 1: 8, 2: 12, 3: 16, 4: 20, 5: 24}
COLORS = {0: (178, 178, 178), 1: (26, 150, 65), 2: (166, 217, 106),
          3: (255, 255, 0), 4: (253, 174, 97), 5: (215, 25, 28)}
NO_VALUE_LABEL = "No numeric value (flagged or missing only)"


def measure_key(param, units):
    """'Ecoli', 'MPN/100mL' -> 'Ecoli | MPN/100mL' (the text shown in the dropdown)."""
    return f"{param} | {units}"


def safe_name(text):
    """Turn any text into a safe file-name piece: 'TP | ug/L' -> 'TP_ug-L'."""
    text = text.replace("/", "-")
    return re.sub(r"[^A-Za-z0-9.-]+", "_", text).strip("_")


def make_classes(values, n=5):
    """Equal-interval classes between min and max of the numbers given.
    Returns (class_of, labels): class_of(v) -> 0..n, labels {class: 'lo - hi'}."""
    vals = [v for v in values if v is not None]
    labels = {0: NO_VALUE_LABEL}
    if not vals:
        return (lambda v: 0), labels
    lo, hi = min(vals), max(vals)
    if hi == lo:                       # every value the same: one class
        labels[1] = f"{lo:g}"
        return (lambda v: 0 if v is None else 1), labels
    step = (hi - lo) / n
    for i in range(n):
        labels[i + 1] = f"{lo + step * i:.4g} - {lo + step * (i + 1):.4g}"

    def class_of(v):
        if v is None:
            return 0
        return max(1, min(n, int((v - lo) / step) + 1))
    return class_of, labels


def plan_series(rows, measures, years, stat, class_mode):
    """rows: dicts from SiteYear_Summary (SiteID, SampleYear, ParamCode, Units,
    N_Numeric, N_Flagged, N_Missing, and the four statistic fields).
    Returns (points, pages):
      points: one dict per site x year x measurement chosen, with Value and SizeClass
      pages:  one dict per map to export, with the labels its legend should show."""
    field = STAT_FIELDS[stat]
    years = [int(y) for y in years]
    points, pages = [], []
    for meas in measures:
        mine = [r for r in rows
                if measure_key(r["ParamCode"], r["Units"]) == meas
                and int(r["SampleYear"]) in years]
        groups = [mine] if class_mode == SHARED else \
            [[r for r in mine if int(r["SampleYear"]) == y] for y in years]
        for grp in groups:
            class_of, labels = make_classes([r[field] for r in grp])
            for r in grp:
                v = r[field] if r["N_Numeric"] else None
                points.append({**r, "Measure": meas, "Value": v,
                               "SizeClass": class_of(v),
                               "ClassRange": labels.get(class_of(v), "")})
            for y in sorted({int(r["SampleYear"]) for r in grp}):
                yr = [r for r in grp if int(r["SampleYear"]) == y]
                pages.append({"Measure": meas, "Year": y, "Labels": labels,
                              "N_Sites": len(yr),
                              "N_WithValue": sum(1 for r in yr if r["N_Numeric"])})
        missing = sorted(set(years) - {int(r["SampleYear"]) for r in mine})
        if missing:
            arcpy.AddWarning(f"{meas}: no data in {missing}; no map for those years.")
    return points, pages


def sql_text(s):
    """Quote a text value for a definition query ("O'Brien" -> 'O''Brien')."""
    return "'" + str(s).replace("'", "''") + "'"


def cosmetic(what, fn):
    """Run a look-and-feel step; if this Pro version refuses it, warn and carry on,
    so the maps are still made."""
    try:
        return fn()
    except Exception as e:
        arcpy.AddWarning(f"Skipped {what}: {e}")


# ---------------------------------------------------------------------------
# 2. Read SiteYear_Summary
# ---------------------------------------------------------------------------
SUMMARY_FIELDS = ["SiteID", "SampleYear", "ParamCode", "Units", "N_Numeric",
                  "N_Flagged", "N_Missing", "MedianVal", "MeanVal", "MinVal", "MaxVal"]


def read_summary(gdb):
    """All rows of SiteYear_Summary as dicts, plus each site's point (SHAPE@XY)."""
    rows = []
    with arcpy.da.SearchCursor(os.path.join(gdb, SUMMARY_FC),
                               SUMMARY_FIELDS + ["SHAPE@XY"]) as cur:
        for rec in cur:
            r = dict(zip(SUMMARY_FIELDS, rec[:-1]))
            r["XY"] = rec[-1]
            rows.append(r)
    return rows


def read_choices(gdb):
    """Dropdown lists: measurements ('ParamCode | Units') and years in the gdb."""
    meas, years = set(), set()
    with arcpy.da.SearchCursor(os.path.join(gdb, SUMMARY_FC),
                               ["ParamCode", "Units", "SampleYear"]) as cur:
        for p, u, y in cur:
            meas.add(measure_key(p, u))
            years.add(str(y))
    return sorted(meas), sorted(years)


# ---------------------------------------------------------------------------
# 3. Write MapSeries_Sites (created once, emptied and refilled on later runs,
#    so the layer in the map keeps pointing at it)
# ---------------------------------------------------------------------------
def write_points(gdb, points):
    fc = os.path.join(gdb, OUT_FC)
    if not arcpy.Exists(fc):
        sr = arcpy.Describe(os.path.join(gdb, SUMMARY_FC)).spatialReference
        arcpy.management.CreateFeatureclass(gdb, OUT_FC, "POINT", spatial_reference=sr)
        arcpy.management.AddFields(fc, [
            ["SiteID", "TEXT", "Site", 10], ["SampleYear", "SHORT", "Year"],
            ["Measure", "TEXT", "Measurement", 80], ["Value", "DOUBLE", "Value"],
            ["N_Numeric", "SHORT", "n numeric"], ["N_Flagged", "SHORT", "n flagged"],
            ["N_Missing", "SHORT", "n missing"], ["SizeClass", "SHORT", "Class"],
            ["ClassRange", "TEXT", "Class range", 60]])
    arcpy.management.TruncateTable(fc)
    cols = ["SHAPE@XY", "SiteID", "SampleYear", "Measure", "Value", "N_Numeric",
            "N_Flagged", "N_Missing", "SizeClass", "ClassRange"]
    with arcpy.da.InsertCursor(fc, cols) as cur:
        for p in points:
            cur.insertRow([p["XY"], p["SiteID"], int(p["SampleYear"]), p["Measure"],
                           p["Value"], p["N_Numeric"], p["N_Flagged"], p["N_Missing"],
                           p["SizeClass"], p["ClassRange"]])
    return fc


# ---------------------------------------------------------------------------
# 4. Map, layer, symbols and layout
# ---------------------------------------------------------------------------
def get_map(aprx, name):
    """The map called `name`; made (with a light grey basemap) if it is not there."""
    for m in aprx.listMaps(name):
        return m
    m = aprx.createMap(name)
    cosmetic("basemap", lambda: m.addBasemap("Light Gray Canvas"))
    return m


def get_layer(m, fc, gdb):
    """The sites layer on MapSeries_Sites (added once), plus the watershed if the
    gdb has one."""
    for lyr in m.listLayers(LAYER_NAME):
        return lyr
    ws = os.path.join(gdb, "Watershed_Boundary")
    if arcpy.Exists(ws) and not m.listLayers("Watershed_Boundary"):
        cosmetic("watershed layer", lambda: m.addDataFromPath(ws))
    lyr = m.addDataFromPath(fc)
    lyr.name = LAYER_NAME

    def labels():
        lc = lyr.listLabelClasses()[0]
        lc.expressionEngine = "Arcade"
        lc.expression = "$feature.SiteID"
        lc.visible = True
        lyr.showLabels = True
    cosmetic("site labels", labels)
    return lyr


def apply_symbols(lyr, labels):
    """Unique-value renderer on SizeClass: 0 grey (no numeric value),
    1 small green ... 5 large red. Only classes present in the layer's current
    definition query get a symbol, so set the query before calling this."""
    sym = lyr.symbology
    sym.updateRenderer("UniqueValueRenderer")
    r = sym.renderer
    r.fields = ["SizeClass"]
    for grp in r.groups:
        for itm in grp.items:
            try:
                k = int(float(itm.values[0][0]))
            except (ValueError, TypeError, IndexError):
                continue
            itm.symbol.size = SIZES.get(k, 8)
            itm.symbol.color = {"RGB": list(COLORS.get(k, (0, 0, 0))) + [100]}
            itm.label = labels.get(k, str(k))
    cosmetic("hide 'all other values'", lambda: setattr(r, "showOtherValues", False))
    lyr.symbology = sym


def build_layout(aprx, m, name):
    """A new letter-landscape layout with every element the tool fills in.
    Runs only the first time; later runs reuse (and keep your edits to) it."""
    lyt = aprx.createLayout(11, 8.5, "INCH", name)
    mf = lyt.createMapFrame(arcpy.Extent(0.4, 0.9, 7.9, 7.4), m, "DRC_MapFrame")

    def text(x, y, txt, size, elname):
        aprx.createTextElement(lyt, arcpy.Point(x, y), "POINT", txt, size, name=elname)
    text(0.4, 8.0, "Title", 20, "DRC_Title")
    text(0.4, 7.6, "Subtitle", 11, "DRC_Subtitle")
    text(0.4, 0.4, "Note", 8, "DRC_Note")

    def surrounds():
        lg = lyt.createMapSurroundElement(arcpy.Point(8.2, 7.4), "LEGEND", mf,
                                          name="DRC_Legend")
        lg.fittingStrategy = "AdjustFrame"
        na = aprx.listStyleItems("ArcGIS 2D", "NORTH_ARROW", "ArcGIS North 1")[0]
        lyt.createMapSurroundElement(arcpy.Point(9.4, 2.4), "NORTH_ARROW", mf, na,
                                     "DRC_NorthArrow")
        sb = aprx.listStyleItems("ArcGIS 2D", "SCALE_BAR", "Scale Line 1")[0]
        lyt.createMapSurroundElement(arcpy.Point(8.2, 1.2), "SCALE_BAR", mf, sb,
                                     "DRC_ScaleBar")
    cosmetic("legend / north arrow / scale bar", surrounds)
    arcpy.AddMessage(f"Built layout '{name}'. Restyle it in Pro if you like; "
                     "later runs reuse it.")
    return lyt


def get_layout(aprx, m, name):
    for lyt in aprx.listLayouts(name):
        return lyt
    return build_layout(aprx, m, name)


def set_text(lyt, elname, txt):
    for el in lyt.listElements("TEXT_ELEMENT", elname):
        el.text = txt


def keep_only_layer_in_legend(lyt, lyr):
    """Legend shows the sites layer only (not the basemap or the watershed)."""
    for lg in lyt.listElements("LEGEND_ELEMENT", "DRC_Legend"):
        for itm in list(lg.items):
            if itm.name != lyr.name:
                cosmetic(f"legend item {itm.name}", lambda i=itm: lg.removeItem(i))


def zoom_to(mf, lyr):
    """Zoom the map frame to the sites with a 20 % margin."""
    mf.camera.setExtent(mf.getLayerExtent(lyr, False, True))
    mf.camera.scale *= 1.2


# ---------------------------------------------------------------------------
# 5. The loop that makes the maps
# ---------------------------------------------------------------------------
def make_series(aprx, gdb, pages, stat, class_mode, out_folder, fmt, dpi,
                combine, map_name, layout_name):
    m = get_map(aprx, map_name)
    lyr = get_layer(m, os.path.join(gdb, OUT_FC), gdb)
    lyt = get_layout(aprx, m, layout_name)
    mf = lyt.listElements("MAPFRAME_ELEMENT")[0]
    os.makedirs(out_folder, exist_ok=True)
    made, index = [], []
    today = dt.date.today().isoformat()
    last_sym = None

    for i, pg in enumerate(pages, 1):
        meas, year = pg["Measure"], pg["Year"]
        param, units = [t.strip() for t in meas.split("|")]

        # symbols: once per measurement (shared classes) or once per map
        sym_key = meas if class_mode == SHARED else (meas, year)
        if sym_key != last_sym:
            lyr.definitionQuery = f"Measure = {sql_text(meas)}"
            if class_mode == PER_MAP:
                lyr.definitionQuery += f" AND SampleYear = {year}"
            apply_symbols(lyr, pg["Labels"])
            cosmetic("zoom", lambda: zoom_to(mf, lyr))
            keep_only_layer_in_legend(lyt, lyr)
            last_sym = sym_key

        lyr.definitionQuery = f"Measure = {sql_text(meas)} AND SampleYear = {year}"
        set_text(lyt, "DRC_Title", f"Dry Run Creek: {param} ({units}), {year}")
        set_text(lyt, "DRC_Subtitle", f"{stat} of numeric values per monitoring site")
        set_text(lyt, "DRC_Note",
                 f"{pg['N_WithValue']} of {pg['N_Sites']} sites have a numeric value in "
                 f"{year}. Flagged and missing cells are counted, never averaged; grey "
                 f"points have no numeric value. Classes: "
                 f"{'same for all years' if class_mode == SHARED else 'this map only'}. "
                 f"Source: {os.path.basename(gdb)}\\{SUMMARY_FC}. Made {today}.")
        for lg in lyt.listElements("LEGEND_ELEMENT", "DRC_Legend"):
            cosmetic("legend title", lambda: setattr(lg, "title", f"{stat} {param} ({units})"))

        base = os.path.join(out_folder, f"{safe_name(meas)}_{year}_{stat}")
        if fmt in ("PDF", "PDF and PNG"):
            lyt.exportToPDF(base + ".pdf", resolution=dpi)
            made.append(base + ".pdf")
        if fmt in ("PNG", "PDF and PNG"):
            lyt.exportToPNG(base + ".png", resolution=dpi)
        index.append([os.path.basename(base), meas, year, stat,
                      pg["N_Sites"], pg["N_WithValue"]])
        arcpy.AddMessage(f"[{i}/{len(pages)}] {os.path.basename(base)}")

    # a list of every map made, to check what was exported
    with open(os.path.join(out_folder, "map_series_index.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["File", "Measure", "Year", "Statistic", "N_Sites", "N_WithValue"])
        w.writerows(index)

    if combine and made:
        book = os.path.join(out_folder, f"DRC_MapSeries_{stat}.pdf")
        if os.path.exists(book):
            os.remove(book)
        doc = arcpy.mp.PDFDocumentCreate(book)
        for p in made:
            doc.appendPages(p)
        doc.saveAndClose()
        arcpy.AddMessage(f"All {len(made)} PDF pages joined in {book}")
    return len(index)


# ---------------------------------------------------------------------------
# 6. Toolbox
# ---------------------------------------------------------------------------
class Toolbox(object):
    def __init__(self):
        self.label = "Dry Run Creek Map Series"
        self.alias = "drcmaps"
        self.tools = [MakeMapSeries]


class MakeMapSeries(object):
    def __init__(self):
        self.label = "Make Map Series"
        self.description = ("One layout page per measurement x year, graduated "
                            "symbols on the chosen statistic, exported to PDF/PNG.")
        self.canRunInBackground = False

    def getParameterInfo(self):
        def p(name, label, dtype="GPString", required=True, multi=False):
            return arcpy.Parameter(displayName=label, name=name, datatype=dtype,
                                   parameterType="Required" if required else "Optional",
                                   direction="Input", multiValue=multi)
        gdb = p("gdb", "Geodatabase (DRC_TimeExplorer.gdb)", "DEWorkspace")
        gdb.value = DEFAULT_GDB
        meas = p("measurements", "Measurements (one map each per year)", multi=True)
        years = p("years", "Years", multi=True)
        stat = p("statistic", "Statistic")
        classes = p("classes", "Classes")
        out = p("out_folder", "Export folder", "DEFolder")
        fmt = p("format", "Export as")
        dpi = p("dpi", "Resolution (dpi)", "GPLong")
        combine = p("combine", "Also join all PDFs into one file", "GPBoolean", False)
        map_name = p("map_name", "Map name (made if missing)")
        layout_name = p("layout_name", "Layout name (made if missing)")

        for prm in (meas, years, stat, classes, fmt):
            prm.filter.type = "ValueList"
        stat.filter.list, stat.value = list(STAT_FIELDS), "Median"
        classes.filter.list, classes.value = [SHARED, PER_MAP], SHARED
        fmt.filter.list, fmt.value = ["PDF", "PNG", "PDF and PNG"], "PDF"
        dpi.value, combine.value = 200, True
        map_name.value, layout_name.value = "DRC Map Series", "DRC Map Series Layout"
        return [gdb, meas, years, stat, classes, out, fmt, dpi, combine,
                map_name, layout_name]

    def updateParameters(self, params):
        """Fill the Measurements and Years lists from the chosen gdb."""
        gdb = params[0]
        if gdb.value and (not gdb.hasBeenValidated or not params[1].filter.list):
            try:
                meas, years = read_choices(gdb.valueAsText)
            except Exception:
                return
            params[1].filter.list, params[2].filter.list = meas, years
            if not params[2].value:
                params[2].values = years

    def updateMessages(self, params):
        if params[0].value and not arcpy.Exists(os.path.join(params[0].valueAsText,
                                                             SUMMARY_FC)):
            params[0].setErrorMessage(f"No {SUMMARY_FC} in this gdb. "
                                      "Run 05_build_year_gdb first.")

    def execute(self, params, messages):
        gdb = params[0].valueAsText
        measures, years = params[1].values, params[2].values
        stat, class_mode = params[3].valueAsText, params[4].valueAsText
        out_folder, fmt, dpi = params[5].valueAsText, params[6].valueAsText, params[7].value
        combine = bool(params[8].value)
        map_name, layout_name = params[9].valueAsText, params[10].valueAsText

        rows = read_summary(gdb)
        points, pages = plan_series(rows, measures, years, stat, class_mode)
        if not pages:
            arcpy.AddError("Nothing to map for these choices.")
            return
        write_points(gdb, points)
        arcpy.AddMessage(f"{OUT_FC}: {len(points)} site-year points; "
                         f"{len(pages)} maps to make.")

        aprx = arcpy.mp.ArcGISProject("CURRENT")
        n = make_series(aprx, gdb, pages, stat, class_mode, out_folder, fmt, dpi,
                        combine, map_name, layout_name)
        arcpy.AddMessage(f"Done: {n} maps in {out_folder} "
                         "(see map_series_index.csv for the list).")
