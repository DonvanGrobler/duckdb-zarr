"""Generate figures from validated P3 CSV outputs; no recomputed episode decisions."""
import argparse
import csv
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path
from xml.sax.saxutils import escape
import math
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.patches import Patch
from matplotlib.ticker import MaxNLocator, ScalarFormatter
import numpy as np
from shapely import wkt

p=argparse.ArgumentParser(description=__doc__)
p.add_argument("inputs",type=Path)
p.add_argument("output",type=Path)
a=p.parse_args()
a.output.mkdir(exist_ok=True,parents=True)
plt.rcParams.update({"figure.dpi":120, "savefig.dpi":300,"font.family":"DejaVu Sans",
 "font.size":10,"axes.spines.top":False,"axes.spines.right":False,
 "axes.labelcolor":"#24354a","text.color":"#24354a","svg.fonttype":"none","svg.hashsalt":"P3"})
blue, orange, grey, rain="#0072B2","#D55E00","#e1e4e9","#56B4E9"
def read(name):
    with (a.inputs/f"{name}.csv").open(newline="",encoding="utf-8") as f:
        return list(csv.DictReader(f))
def write(name,rows,keys=None):
    keys=keys or list(rows[0])
    with (a.output/f"{name}.csv").open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,keys)
        w.writeheader(); w.writerows(rows)
def title(ax,s):
    ax.set_title(s,loc="left",weight="bold",pad=12)
def save(fig,name):
    for typ,meta in [("svg",{"Date":None}),("png",{})]:
        fig.savefig(a.output/f"{name}.{typ}",metadata=meta,facecolor="white",bbox_inches="tight",pad_inches=.16)
    svg=a.output/f"{name}.svg"
    markup=svg.read_text(encoding="utf-8")
    headings=[ax.get_title(loc="left") for ax in fig.axes if ax.get_title(loc="left")]
    headline=getattr(fig,"_suptitle",None)
    label=headline.get_text() if headline else headings[0] if headings else name
    start=markup.index("<svg ")
    close=markup.index(">",start)
    description = {
        "03-stress-series": f"Parcel {pid} has {len(es)} qualifying episodes, marked against the weekly observations and illustrative threshold.",
        "04-precipitation": f"Two aligned panels compare parcel {pid}'s vegetation observations and precipitation without implying causation.",
        "05-characteristics": "Horizontal bars show stressed and total parcel counts, grouped by crop type and soil class.",
        "06-data-flow": "GeoZarr observations, GeoParquet polygons, Parquet precipitation, and DuckDB tables feed a ranked parcel result."
    }[name] if name != "01-vegetation-map" and name != "02-stress-map" else (
        f"{len(pixels)} pixel centres; grey pixels are missing." if name == "01-vegetation-map"
        else f"{sum(int(r['episodes'])>0 for r in ranked)} of {len(ranked)} parcels have a qualifying episode, shown with hatching.")
    markup=(markup[:close]+' role="img" aria-labelledby="figure-title figure-desc"'+markup[close:close+1]
            +f'<title id="figure-title">{escape(label)}</title>'
            +f'<desc id="figure-desc">{escape(description)} Synthetic example.</desc>'
            +markup[close+1:])
    svg.write_text(markup,encoding="utf-8")
    plt.close(fig)
def number(v):
    return float(v) if str(v).strip().lower() not in ("","null","none") else math.nan
def true(v):
    return str(v).strip().lower() in ("true","1","t","yes")
pixels,parcels,daily,episodes,ranked=map(read,("pixels","parcels","daily","episodes","ranked"))
poly={r["parcel_id"]:wkt.loads(r["wkt"]) for r in parcels}
stats={r["parcel_id"]:r for r in ranked}
assert len(stats)==len(parcels) and set(stats)==set(poly)
def outlines(ax, classified=False):
    for pid,g in poly.items():
        x,y=g.exterior.xy
        stressed=int(stats[pid]["episodes"])>0
        if classified:
            ax.fill(x,y,color="#f7cba8" if stressed else "#dceef6",edgecolor="#24354a",hatch="///" if stressed else None, linewidth=.9)
            pt=g.representative_point()
            ax.text(pt.x,pt.y,pid,ha="center",va="center",fontsize=8,bbox={"fc":"white","ec":"none","alpha":.84,"pad":1})
        else:
            ax.plot(x,y,color="white",lw=1.5)
            ax.plot(x,y,color="#15283a",lw=.7)
    ax.set_aspect("equal")
    ax.set(xlabel="Easting (m) · EPSG:32632",ylabel="Northing (m)")
    for axis in (ax.xaxis,ax.yaxis):
        fmt=ScalarFormatter(useOffset=False); fmt.set_scientific(False)
        axis.set_major_formatter(fmt); axis.set_major_locator(MaxNLocator(5))
fig,ax=plt.subplots(figsize=(7.1,5.3),layout="constrained")
xs=sorted({float(r["x"]) for r in pixels});ys=sorted({float(r["y"]) for r in pixels})
xi={x:i for i,x in enumerate(xs)};yi={y:i for i,y in enumerate(ys)}
z=np.full((len(ys),len(xs)),np.nan)
for r in pixels:z[yi[float(r["y"])],xi[float(r["x"])]]=number(r["ndvi"])
cmap=matplotlib.colormaps["cividis"].with_extremes(bad=grey)
mesh=ax.pcolormesh(xs,ys,z,cmap=cmap,shading="nearest",vmin=0,vmax=1)
fig.colorbar(mesh,ax=ax,label="NDVI (unitless)",shrink=.86)
outlines(ax)
title(ax,f"1  Vegetation observations · {pixels[0]['date']}")
ax.legend(handles=[Patch(color=grey,label="Missing pixel")],loc="upper center",bbox_to_anchor=(.5,-.17),frameon=False)
save(fig,"01-vegetation-map");write("01-vegetation-map",pixels)
write("01-parcel-boundaries",parcels)

fig,ax=plt.subplots(figsize=(7,5.1),layout="constrained")
outlines(ax,True); ax.autoscale_view()
title(ax,"2  Parcels with prolonged vegetation stress")
ax.legend(handles=[Patch(fc="#f7cba8",ec="#24354a",hatch="///",label="At least one episode"),
                   Patch(fc="#dceef6",ec="#24354a",label="No qualifying episode")],
          bbox_to_anchor=(.5,-.17),loc="upper center",ncol=2,frameon=False)
save(fig,"02-stress-map");write("02-stress-map",[dict(r,wkt=poly[r["parcel_id"]].wkt) for r in ranked])

by={pid:[r for r in daily if r["parcel_id"]==pid] for pid in poly}
stress_ids=[pid for pid in poly if int(stats[pid]["episodes"])>0]
assert stress_ids
pid=max(stress_ids,key=lambda k:(any(not true(r["eligible"]) for r in by[k]),int(stats[k]["episodes"]),int(stats[k]["longest_observations"]),k))
ds=sorted(by[pid],key=lambda r:r["date"])
es=[r for r in episodes if r["parcel_id"]==pid]
dates=[date.fromisoformat(r["date"]) for r in ds]
ok=[true(r["eligible"]) for r in ds]
step=min((b-c).days for c,b in zip(dates,dates[1:]))
half=timedelta(days=step/2)
vals=[number(r["ndvi_mean"]) if eligible else math.nan for r,eligible in zip(ds,ok)]
def ndvi(ax):
    ax.plot(dates,vals,color=blue,marker="o",ms=3,label="Eligible parcel mean")
    ax.axhline(.35,color=orange,ls="--",lw=1,label="Illustrative threshold (0.35)")
    for i,r in enumerate(es):
        ax.axvspan(datetime.combine(date.fromisoformat(r["start_date"]),time())-half,
                   datetime.combine(date.fromisoformat(r["end_date"]),time())+half,
                   color=orange,alpha=.16,label="Qualifying episode" if i==0 else None)
    if not all(ok):
        bad=[d for d,eligible in zip(dates,ok) if not eligible]
        ax.plot(bad,[.05]*len(bad),"x",transform=ax.get_xaxis_transform(),color="#424b5a",label="Missing / insufficient coverage")
    ax.set_ylabel("Parcel mean NDVI")
    ax.grid(axis="y",alpha=.22)
def calendar(ax):
    locator=mdates.AutoDateLocator(minticks=4,maxticks=8)
    ax.xaxis.set_major_locator(locator); ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
    ax.set_xlabel("Observation date")
fig,ax=plt.subplots(figsize=(9,3.8),layout="constrained")
ndvi(ax);calendar(ax);title(ax,f"3  Stress episodes and observation gaps · {pid}")
ax.legend(loc="upper center",bbox_to_anchor=(.5,-.25),ncol=2,frameon=False)
save(fig,"03-stress-series");write("03-stress-series",ds);write("03-episodes",es)

fig,(ax,bx)=plt.subplots(2,1,sharex=True,figsize=(9,5.7),height_ratios=[2,1],layout="constrained")
ndvi(ax); title(ax,f"4  Vegetation and precipitation · {pid}")
ax.legend(loc="upper center",bbox_to_anchor=(.5,-.04),ncol=2,frameon=False)
bx.bar(dates,[number(r["precip_mm"]) for r in ds],width=step*.65,color=rain)
bx.set_ylabel("Precipitation (mm)");bx.grid(axis="y",alpha=.22);calendar(bx)
save(fig,"04-precipitation");write("04-precipitation",ds)

fig,axs=plt.subplots(1,2,figsize=(8,3.6),layout="constrained")
groups=[]
for ax,field in zip(axs,("crop","soil")):
    tot=Counter(r[field] for r in ranked)
    pos=Counter(r[field] for r in ranked if int(r["episodes"])>0)
    labs=sorted(tot)
    ax.barh(labs,[tot[k] for k in labs],color="#dce7ee",label="All parcels")
    ax.barh(labs,[pos[k] for k in labs],color=blue,label="With qualifying stress")
    for j,k in enumerate(labs):
        groups.append({"attribute":field,"category":k,"stressed_parcels":pos[k],"total_parcels":tot[k]})
        ax.text(tot[k]+.08,j,f"{pos[k]}/{tot[k]}",va="center")
    ax.set_xlim(0,max(max(tot.values())+1, 2));ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    ax.set_xlabel("Parcels");title(ax,"By crop type" if field=="crop" else "By soil class")
axs[1].legend(loc="upper right",bbox_to_anchor=(1,-.20),frameon=False)
fig.suptitle("5  Qualifying stress by parcel characteristics",fontweight="bold",x=.06,ha="left")
save(fig,"05-characteristics");write("05-characteristics",groups)

fig,ax=plt.subplots(figsize=(10.2,4.0),layout="constrained")
ax.set(xlim=(0,10),ylim=(0,5));ax.axis("off")
title(ax,"6  How the demonstration joins array, vector and tabular data")
nodes=[
 ("GeoZarr\nNDVI by date and centre",1.3,4.2),
 ("GeoParquet\nParcel polygons",1.3,3.1),
 ("Parquet\nPrecipitation by date",1.3,2.0),
 ("DuckDB tables\nCrop, soil and season",1.3,.9),
 ("Select dates and region\nExact point-in-polygon join",4.55,3.65),
 ("Daily NDVI and precipitation\nContiguous stress episodes",7.3,3.65),
 ("Rank parcels\nSummarize rain; join crop and soil",7.3,1.35),
]
for i,(label,x,y) in enumerate(nodes):
    ax.text(x,y,label,ha="center",va="center",fontsize=9,
            bbox=dict(boxstyle="round,pad=.55",fc="#eaf3f9" if i<4 else "#fff0df",ec="#8294a8"))
edges=[(0,4,(2.43,4.2),(3.50,3.90)),(1,4,(2.33,3.1),(3.50,3.42)),
       (4,5,(5.64,3.65),(6.16,3.65)),(5,6,(7.3,3.27),(7.3,1.76)),
       (2,5,(2.40,2.0),(6.13,3.38)),(3,6,(2.40,.9),(6.08,1.21)),
       (3,4,(2.40,1.09),(4.20,3.37))]
for src,dst,start,end in edges:
    ax.annotate("",xy=end,xytext=start,arrowprops={"arrowstyle":"->","color":"#516477","lw":1.3,
                                                      "linestyle":"--" if (src,dst)==(3,4) else "-"})
save(fig,"06-data-flow")
write("06-data-flow",[{"from":nodes[s][0].replace("\n"," — "),"to":nodes[d][0].replace("\n"," — ")} for s,d,*_ in edges])
(a.output/"CAPTIONS.md").write_text(f"""# Agricultural analytics figures

1. **Vegetation observations.** NDVI on {pixels[0]['date']} and parcel outlines in WGS 84 / UTM zone 32N. Grey pixels are missing, not zero. Pixel centres and parcel outlines come from the generated fixture.
2. **Parcel stress classification.** Hatching marks one or more qualifying episodes, not an agronomic classification.
3. **Stress and observation gaps.** Eligible parcel means for {pid}; the line breaks at missing or ineligible dates. Shading extends half a nominal week around each endpoint to make the qualifying observations visible. At least three consecutive eligible observations below 0.35 define an illustrative episode.
4. **Precipitation and NDVI.** The same parcel and observation calendar as Figure 3; precipitation is in millimetres. Temporal alignment does not establish a causal effect.
5. **Crop and soil groups.** Labels show parcels with qualifying stress over all parcels in each group. Counts are descriptive, not estimates of agricultural risk.
6. **Data flow.** The region/date scan and spatial join feed a relational workflow. No automatic geometry pushdown or polygon reduction is implied.

All figures depict a synthetic demonstration. CSV sidecars contain the plotted values, geometries or data-flow edges.
""",encoding="utf-8")
