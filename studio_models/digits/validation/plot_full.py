"""Plot the equal-budget recovery curves and paired differences from full_report.py (Matplotlib)."""
import argparse
import json
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter


def plot_report(source, destination):
    report = json.loads(source.read_text(encoding="utf-8"))
    runs = report["runs"]
    if [run["outputs"] for run in runs] != [225, 400] or any(run["completed_repeats"] < 2 for run in runs):
        raise ValueError("Two or more completed paired repeats per size are required to plot sample SD")
    colors = {"stdp": "#17658a", "astdp": "#ac4b25", "difference_pp": "#266852"}
    fig, axes = plt.subplots(2, 2, figsize=(10.8, 6.9), sharex=True, sharey="row",
                             gridspec_kw={"height_ratios": [2.05, 1]})
    fig.subplots_adjust(left=.086, right=.978, bottom=.13, top=.78, wspace=.13, hspace=.15)
    fig.text(.087,.955,"Восстановление MNIST при 80% повреждений",fontsize=19,weight="bold",color="#172731")
    fig.text(.087,.90,"Полосы показывают одно стандартное отклонение по маскам. При нулевом бюджете веса уже нормированы.",
             fontsize=10,color="#354856")
    max_accuracy, max_difference = 0., 0.
    min_accuracy, min_difference = 100., 0.
    for col, run in enumerate(runs):
        top, bottom = axes[:, col]
        pairs = run["equal_budget"]
        x = [0] + [p["images"]/1000 for p in pairs]
        norm = run["table2"]["normalized"]
        for key, name, marker, linestyle in [
            ("stdp", "STDP", "o", "-"), ("astdp", "A-STDP", "s", "--"),
            ("difference_pp", "A-STDP − STDP", "o", "-")
        ]:
            axis = bottom if key == "difference_pp" else top
            mean = [0. if axis is bottom else norm["mean_percent"]] + [p[key]["mean_percent"] for p in pairs]
            sd = [0. if axis is bottom else norm["sample_sd_percent"]] + [p[key]["sample_sd_percent"] for p in pairs]
            low = [a-b for a,b in zip(mean,sd)]
            high = [a+b for a,b in zip(mean,sd)]
            axis.fill_between(x,low,high,color=colors[key],alpha=.16,linewidth=0,zorder=1)
            axis.plot(x,mean,linestyle=linestyle,marker=marker,color=colors[key],linewidth=2,
                      markersize=4,label=name,zorder=3)
            if axis is bottom:
                max_difference = max(max_difference,max(high))
                min_difference = min(min_difference,min(low))
            else:
                max_accuracy = max(max_accuracy,max(high))
                min_accuracy = min(min_accuracy,min(low))
        top.set_title(f"{run['outputs']} выходов (n = {run['completed_repeats']})",
                      fontsize=12,weight="semibold",color="#223744",pad=9)
        bottom.axhline(0,color="#70848c",linewidth=.8)
        for ax in (top,bottom):
            ax.grid(axis="y",color="#d8e0e3",linewidth=.65,zorder=0)
            ax.set_axisbelow(True)
            ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}".replace(".", ",")))
            ax.spines[["top","right"]].set_visible(False)
            ax.spines[["left","bottom"]].set_color("#8b9ba5")
            ax.tick_params(labelsize=9,color="#8b9ba5")
            ax.set_xlim(-2,122)
            ax.set_xticks([0, 15, 30, 45, 60, 75, 90, 105, 120])
    axes[0,0].set_ylabel("Точность, %",fontsize=11)
    axes[1,0].set_ylabel("Парная разность, п.п.",fontsize=10)
    axes[0,0].set_ylim(max(0,5*math.floor((min_accuracy-1)/5)),5*math.ceil((max_accuracy+1)/5))
    axes[1,0].set_ylim(min(-.5,math.floor(min_difference-.4)),math.ceil(max_difference+.4))
    handles = axes[0,0].lines[:2] + axes[1,0].lines[:1]
    fig.legend(handles,[h.get_label() for h in handles],loc="center left",
               bbox_to_anchor=(.082,.855),ncol=3,frameon=False,fontsize=10)
    fig.text(.53,.044,"Бюджет дообучения, тыс. изображений",ha="center",fontsize=11)
    destination.parent.mkdir(parents=True,exist_ok=True)
    fig.savefig(destination,dpi=180,facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report",type=Path)
    parser.add_argument("output",type=Path)
    args = parser.parse_args()
    plot_report(args.report,args.output)
