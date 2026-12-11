"""Exercise archive reopening, paired charts and HTML export on two completed full runs."""
import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import tkinter as tk
from tkinter import ttk
from unittest.mock import patch

from editor import Editor
from mnist_results import DIFFERENCE


class Figures(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)


def children(widget):
    for child in widget.winfo_children():
        yield child
        yield from children(child)


def verify(directories):
    root = tk.Tk()
    root.withdraw()
    errors = []
    root.report_callback_exception = lambda typ, val, tb: errors.append(str(val))
    try:
        with patch.object(Editor, "discover", lambda self: None):
            editor = Editor(root, None)
        for directory in directories:
            summary = json.loads((directory / "summary.json").read_text(encoding="utf-8-sig"))
            with patch("tkinter.filedialog.askdirectory", return_value=str(directory)):
                editor.archive_button.invoke()
            root.update()
            assert editor.tabs.select() == str(editor.results)
            assert editor.mnist_topology.outputs == summary["config"]["outputs"]
            assert len(editor.curves) == 2 + len(summary["repeats"])
            stdp, astdp = (summary["equal_budget"][r] for r in ("stdp", "astdp"))
            paired = editor.curves[DIFFERENCE][2][0][1]
            assert paired[0] == (0, 0)
            for (images, difference), a, b in zip(paired[1:], astdp, stdp, strict=True):
                assert a["images"] == b["images"] == images
                assert abs(difference - (a["mean_percent"]-b["mean_percent"])) < 1e-10
        with patch("tkinter.filedialog.askdirectory", side_effect=[str(d) for d in directories]):
            editor.compare_button.invoke()
        with patch("tkinter.messagebox.showerror", side_effect=lambda *a, **k: errors.append(str(a))):
            deadline = time.monotonic() + 120
            while editor.compare_busy:
                assert time.monotonic() < deadline, "Comparison timed out"
                root.update()
                time.sleep(.025)
        assert not errors, errors
        window = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
        trees = [w for w in children(window) if isinstance(w, ttk.Treeview)]
        assert len(trees) == 4
        for tree, size, baseline in zip(trees[::2], (225, 400), ("89,53", "92,02"), strict=True):
            rows = tree.get_children()
            assert len(rows) == 6 and baseline in tree.item(rows[0], "values"), size
        with TemporaryDirectory() as tmp:
            out = Path(tmp)/"test.html"
            with patch("tkinter.filedialog.asksaveasfilename", return_value=str(out)):
                next(w for w in children(window) if isinstance(w, ttk.Button) and w["text"]=="Сохранить отчёт…").invoke()
            document = Figures()
            document.feed(out.read_text(encoding="utf-8"))
            assert document.tags.count("table")==4 and document.tags.count("svg")==2
        assert not errors, errors
    finally:
        root.destroy()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_225", type=Path)
    parser.add_argument("run_400", type=Path)
    args = parser.parse_args()
    verify([args.run_225, args.run_400])
    print("PASS archived 225/400 results, paired curves, Table 2 and HTML with embedded figures")
