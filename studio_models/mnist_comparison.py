"""Show and export the completed 225/400 series and published reference values."""
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from digits import full_report as report
from digits.curves import plot


def tables(run):
    rows = [(report.LABELS[k], report.pair(r["mean_percent"], r["sample_sd_percent"]),
             report.pair(r["paper_mean"], r["paper_sd"]), report.fmt(r["mean_difference_pp"]))
            for k, r in run["table2"].items()]
    yield ("Таблица 2 · точность в процентах, среднее ± выборочное стандартное отклонение",
           [("Стадия", 320), ("Studio", 120), ("Статья", 120), ("Studio − статья, п.п.", 150)], rows)
    rows = [(p["images"], *(report.pair(p[k]["mean_percent"], p[k]["sample_sd_percent"])
                           for k in ("stdp", "astdp", "difference_pp"))) for p in run["equal_budget"]]
    yield ("Равный бюджет дообучения · разность A-STDP − STDP посчитана внутри каждой пары",
           [("Изображений на ветвь", 200), ("STDP, %", 140), ("A-STDP, %", 140), ("Разность, п.п.", 160)], rows)


def html_report(runs):
    parts = ['<!doctype html><html lang="ru"><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width, initial-scale=1"><title>Восстановление MNIST</title>',
             '<style>body{max-width:56rem;margin:2rem auto;padding:0 1rem;font:16px/1.5 system-ui;color:#172a39}'
             'table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}'
             'td,th{padding:.35rem;text-align:right;border-bottom:1px solid #ccd5dc}'
             'td:first-child,th:first-child{text-align:left}svg{width:100%;max-width:48rem}h2{margin-top:2rem}</style>',
             '<h1>Восстановление MNIST при 80% повреждений</h1>',
             '<p>По пять повторов для каждого размера. В сравнении со статьёй используется точность STDP '
             'после 60 000 изображений и лучшая измеренная точность A-STDP в каждом повторе. '
             f'<a href="{report.PAPER}">Rastogi и соавт., таблица 2</a>.</p>']
    with TemporaryDirectory() as tmp:
        for run in runs:
            n = run["outputs"]
            parts.append(f'<h2>{n} выходных нейронов</h2>')
            for description in run.get("rule_descriptions", ()):
                parts.append('<p>'+escape(description)+'</p>')
            for title, columns, rows in tables(run):
                parts.append('<h3>'+escape(title)+'</h3><table><thead><tr>')
                parts.extend('<th>'+escape(name)+'</th>' for name, _ in columns)
                parts.append('</tr></thead><tbody>')
                for row in rows:
                    parts.append('<tr>'+''.join('<td>'+escape(str(v))+'</td>' for v in row)+'</tr>')
                parts.append('</tbody></table>')
            curves = {rule: [{"images": row["images"], "mean_percent": row[rule]["mean_percent"]}
                             for row in run["equal_budget"]] for rule in ("stdp","astdp")}
            figure = Path(tmp) / "curve.svg"
            plot(figure, curves, run["table2"]["normalized"]["mean_percent"], f"Точность восстановления · {n} выходов")
            parts.append(figure.read_text(encoding="utf-8"))
    return "\n".join(parts) + "</html>\n"


def show(parent, runs):
    win = tk.Toplevel(parent)
    win.title("MNIST · Сравнение с таблицей 2")
    win.geometry("920x615")
    tabs = ttk.Notebook(win)
    tabs.pack(fill="both", expand=True, padx=10, pady=8)
    for run in runs:
        frame = ttk.Frame(tabs, padding=8)
        tabs.add(frame, text=f"{run['outputs']} выходов")
        for description in run.get("rule_descriptions", ()):
            ttk.Label(frame, text=description, wraplength=840).pack(anchor="w")
        for title, columns, rows in tables(run):
            ttk.Label(frame, text=title).pack(anchor="w", pady=4)
            box = ttk.Frame(frame)
            box.pack(fill="both", expand=True)
            tree = ttk.Treeview(box, columns=list(range(len(columns))), show="headings", height=min(8, len(rows)))
            for i, (name, width) in enumerate(columns):
                tree.heading(i, text=name)
                tree.column(i, width=width, minwidth=64, anchor="w" if i == 0 else "center")
            for row in rows:
                tree.insert("", "end", values=row)
            tree.pack(side="left", fill="both", expand=True)
            scroll = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
            scroll.pack(side="right", fill="y")
            tree.configure(yscrollcommand=scroll.set)
    def export():
        file = filedialog.asksaveasfilename(parent=win, title="Сохранить отчёт с графиками",
                                            defaultextension=".html", initialfile="Сравнение MNIST.html",
                                            filetypes=[("Отчёт с графиками", "*.html")])
        if file:
            try:
                report.replace_file(Path(file), html_report(runs))
            except OSError as exc:
                messagebox.showerror("Сохранение отчёта", str(exc), parent=win)
    ttk.Button(win, text="Сохранить отчёт…", command=export).pack(anchor="e", padx=12, pady=(0, 8))
    return win
