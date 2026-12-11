"""Modal text editor for a Network Studio JSON configuration."""
import json
import tkinter as tk
from tkinter import messagebox, ttk


def parse_document(text):
    text = text.strip().lstrip("\ufeff")
    lines = text.splitlines()
    if lines and lines[0].strip().lower() in ("```", "```json"):
        if len(lines) < 3 or lines[-1].strip() != "```":
            raise ValueError("Закройте блок JSON строкой из трёх обратных кавычек или вставьте только его содержимое.")
        text = "\n".join(lines[1:-1])
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Строка {exc.lineno}, столбец {exc.colno}: {exc.msg}. "
                         "Вставьте один JSON-объект без сопроводительного текста.") from exc
    if not isinstance(value, dict):
        raise ValueError("Конфигурация должна быть JSON-объектом в фигурных скобках.")
    return value


def edit_json(root, config, install):
    window = tk.Toplevel(root)
    window.title("Конфигурация модели и связей")
    window.transient(root)
    area = tk.Text(window, width=95, height=32, undo=True, exportselection=False)
    area.pack(fill="both", expand=True)
    area.insert("1.0", json.dumps(config, ensure_ascii=False, indent=2))
    area.edit_reset()

    def select_all(event=None):
        area.tag_add("sel", "1.0", "end-1c")
        area.mark_set("insert", "1.0")
        area.see("insert")
        return "break"

    def paste(event=None):
        try:
            content = area.clipboard_get()
        except tk.TclError:
            messagebox.showerror("Вставка", "В буфере обмена нет доступного текста.", parent=window)
            return "break"
        if content:
            content = content.replace("\r\n", "\n")
            selected = area.tag_ranges("sel")
            area.edit_separator()
            if selected:
                area.mark_set("insert", selected[0])
                area.replace(selected[0], selected[1], content)
                area.tag_remove("sel", "1.0", "end")
            else:
                area.insert("insert", content)
            area.edit_separator()
            area.see("insert")
        area.focus_set()
        return "break"

    win32 = root.tk.call("tk", "windowingsystem") == "win32"

    def control_key(event):
        # Tk's Win32 class bindings match Latin keysyms. VK_A/V remain
        # available when the active keyboard layout reports a different keysym.
        if event.state & (0x8 | 0x20000):  # Leave Ctrl+Alt / AltGr alone.
            return None
        symbol = event.keysym.lower()
        if symbol == "v" or (win32 and event.keycode == 0x56):
            return paste()
        if symbol == "a" or (win32 and event.keycode == 0x41):
            return select_all()
        return None

    area.bind("<Control-KeyPress>", control_key)
    area.bind("<<Paste>>", paste)
    area.bind("<Shift-Insert>", paste)
    area.bind("<<SelectAll>>", select_all)

    def apply():
        try:
            install(parse_document(area.get("1.0", "end-1c")))
        except Exception as exc:
            messagebox.showerror("Поле конфигурации", str(exc) or "Не удалось применить конфигурацию.", parent=window)
            area.focus_set()
            return
        window.destroy()

    buttons = ttk.Frame(window, padding=4)
    buttons.pack(fill="x")
    ttk.Button(buttons, text="Вставить", command=paste).pack(side="left")
    ttk.Button(buttons, text="Применить", command=apply).pack(side="right")
    select_all()
    window.grab_set()
    window.after_idle(area.focus_set)
