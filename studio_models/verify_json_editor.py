"""Windows Tk regression. A private desktop and an injected clipboard reader isolate user state."""
import ctypes
import json
import os
from pathlib import Path
from unittest.mock import patch


def run():
    from tkinter import Text, Tk, Toplevel, ttk
    from editor import Editor

    root = Tk()
    try:
        # The editor is real; device discovery is unrelated to editing JSON.
        with patch.object(Editor, "discover", lambda self: None):
            editor = Editor(root, Path(__file__).parent / "digits" / "smoke.json")
        root.update()
        editor.json_dialog()
        root.update()
        window = next(w for w in root.winfo_children() if isinstance(w, Toplevel))
        entry = next(w for w in window.winfo_children() if isinstance(w, Text))
        frame = next(w for w in window.winfo_children() if isinstance(w, ttk.Frame))
        buttons = {w["text"]: w for w in frame.winfo_children()}
        assert root.focus_get() == entry, f"text did not receive focus: {root.focus_get()}"
        assert entry.index("sel.first") == "1.0" and entry.index("sel.last") == entry.index("end-1c")

        def key(vk, state):
            entry.event_generate("<KeyPress>", keycode=vk, state=state)
            root.update()

        with patch.object(entry, "clipboard_get", return_value="текст") as clipboard:
            key(0x56, 4)
            assert entry.get("1.0", "end-1c") == "текст"
            assert clipboard.call_count == 1
            key(0x41, 4)
            assert entry.get("sel.first","sel.last") == "текст"
            clipboard.return_value = "тест"
            key(0x2d, 1)
            assert entry.get("1.0","end-1c") == "тест"
            entry.tag_add("sel","1.1","1.3")
            clipboard.return_value = "екc"
            buttons["Вставить"].invoke()
            assert entry.get("1.0","end-1c") == "текcт"
            entry.mark_set("insert","end-1c")
            clipboard.return_value = "!"
            entry.event_generate("<<Paste>>")
            assert entry.get("1.0","end-1c") == "текcт!"

            original = json.dumps(editor.config,ensure_ascii=False,sort_keys=True)
            with patch("json_editor.messagebox.showerror") as errors:
                for bad in ("{", '{"format":"studio-author-1","populations":[{"id":"new","type":"missing"}],"types":[]}'):
                    key(0x41,4)
                    clipboard.return_value = bad
                    buttons["Вставить"].invoke()
                    buttons["Применить"].invoke()
                    assert window.winfo_exists() and entry.get("1.0","end-1c") == bad
                    assert json.dumps(editor.config,ensure_ascii=False,sort_keys=True) == original
                assert errors.call_count == 2

            cfg = dict(editor.config,outputs=400)
            clipboard.return_value = "```json\r\n" + json.dumps(cfg,ensure_ascii=False) + "\r\n```"
            key(0x41,4)
            key(0x56,4)
            buttons["Применить"].invoke()
            assert not window.winfo_exists() and editor.config["outputs"] == 400
        print("PASS Tk",root.tk.call("info","patchlevel"),"focus, selection, raw VK_A/V, Shift+Insert, button, virtual paste, rollback and fenced JSON")
    finally:
        root.destroy()


if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("This regression exercises Windows virtual-key events.")
    user32 = ctypes.WinDLL("user32",use_last_error=True)
    pointer = ctypes.c_void_p
    user32.CreateDesktopW.argtypes = [ctypes.c_wchar_p,pointer,pointer,ctypes.c_ulong,ctypes.c_ulong,pointer]
    user32.CreateDesktopW.restype = pointer
    user32.SetThreadDesktop.argtypes = [pointer]
    desktop = user32.CreateDesktopW("StudioJSONTest" + str(os.getpid()),None,None,0,0x1ff,None)
    if not desktop or not user32.SetThreadDesktop(desktop):
        raise ctypes.WinError(ctypes.get_last_error())
    layouts = (pointer*32)()
    count = user32.GetKeyboardLayoutList(len(layouts),layouts)
    ru = next((h for h in layouts[:count] if h & 0xffff == 0x0419),None)
    if ru:
        user32.ActivateKeyboardLayout.argtypes = [pointer,ctypes.c_uint]
        user32.ActivateKeyboardLayout(ru,0)
    print("Private desktop keyboard layout:",hex(user32.GetKeyboardLayout(0) & 0xffffffff))
    run()
