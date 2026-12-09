#!/usr/bin/env python3
import csv
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
ROOT=Path(__file__).resolve().parents[1]
rows=list(csv.DictReader((ROOT/"outputs/tables/signal_flip_summary.csv").open()))
bands=["0-0.5%","0.5-1%","1-2%","2-5%",">=5%"]
labels=["<0.5","0.5-1","1-2","2-5",">=5"]
fig,ax=plt.subplots(figsize=(7.5,4.2))
for leg,label,marker in [("weekly_to_psm","Weekly to PSM","o"),("weekly_to_final","Weekly to final","s")]:
 vals=[]
 for band in bands:
  r=next(x for x in rows if x["level"]=="first_release_change_band" and x["leg"]==leg and x["group"]==band)
  vals.append(100*float(r["flip_rate_nonzero"]))
 ax.plot(labels,vals,marker=marker,label=label)
ax.set_xlabel("Absolute first-release monthly change, percent of prior level")
ax.set_ylabel("Build/draw signal flip rate, percent")
ax.set_title("Small first-release changes often reverse direction")
ax.legend(frameon=False)
fig.tight_layout()
out=ROOT/"outputs/figures/signal_flip_by_change_band.pdf"
fig.savefig(out); fig.savefig(out.with_suffix(".png"),dpi=200)
print(out)
