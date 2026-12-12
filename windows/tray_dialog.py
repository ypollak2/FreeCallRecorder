#!/usr/bin/env python3
"""The tray's "Record which call?" dialog, in its own process (tkinter).

Prints one JSON line on stdout and exits:  {"ok": true, "label": "...", "room": false}
ok=false on Cancel, Esc or closing the window. The tray slugs the label, saves it as the
last project and runs `callrec start [-r] <name>` -- this process only asks.

Same content as the Mac's NSAlert: title and message record_which, hint record_hint, a name
field prefilled from %USERPROFILE%\\.callrec-last-project (placeholder "acme-renewal"), the
in_person checkbox, buttons start_recording / cancel; all in the interface language, right
aligned for Hebrew and Arabic.

ponytail: a separate process because Tk and pystray each want the main thread; in one
process they hang each other intermittently (PLAN §1).
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import tray  # noqa: E402  (the pure core only: pystray/Pillow are never imported from here)

PLACEHOLDER = "acme-renewal"
WIDTH_CHARS = 36


def read_last_project(path=None):
    """The last project name, whitespace trimmed (Swift trims whitespace and newlines)."""
    try:
        with open(path or tray.last_project_path(), encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def config(strings=None, last_project=None):
    """Everything the dialog shows, in the interface language."""
    if strings is None:
        strings = tray.Strings(tray.calls_dir())
    tr = strings.tr
    return {
        "title": tr("record_which"),
        "message": tr("record_which"),
        "hint": tr("record_hint"),
        "in_person": tr("in_person"),
        "start": tr("start_recording"),
        "cancel": tr("cancel"),
        "placeholder": PLACEHOLDER,
        "prefill": read_last_project(last_project),
        "rtl": strings.rtl(),
    }


def result_line(ok, label="", room=False):
    # ensure_ascii: the line is plain ASCII whatever the console code page
    return json.dumps({"ok": bool(ok), "label": label if ok else "", "room": bool(room) and ok})


def show(cfg):
    """Run the Tk dialog; returns (ok, label, room)."""
    import tkinter as tk

    if os.name == "nt":
        try:                                   # crisp text on scaled displays
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass

    rtl = cfg["rtl"]
    anchor, side = ("e", "right") if rtl else ("w", "left")
    answer = {"ok": False}

    root = tk.Tk()
    root.title(cfg["title"])
    root.resizable(False, False)
    root.attributes("-topmost", True)

    body = tk.Frame(root, padx=18, pady=14)
    body.pack(fill="both", expand=True)

    msg = tk.Label(body, text=cfg["message"], anchor=anchor, justify=side,
                   font=("Segoe UI", 11, "bold"))
    msg.pack(fill="x")
    hint = tk.Label(body, text=cfg["hint"], anchor=anchor, justify=side, wraplength=340)
    hint.pack(fill="x", pady=(4, 10))

    name = tk.StringVar(value=cfg["prefill"])
    holder = tk.Frame(body)
    holder.pack(fill="x")
    entry = tk.Entry(holder, textvariable=name, width=WIDTH_CHARS,
                     justify="right" if rtl else "left")
    entry.pack(fill="x", ipady=3)
    # NSTextField-style placeholder: grey text over the empty field, even while it has focus
    ghost = tk.Label(holder, text=cfg["placeholder"], fg="grey55", bg=entry.cget("bg"),
                     anchor=anchor)
    ghost.bind("<Button-1>", lambda e: entry.focus_set())

    def update_ghost(*_):
        if name.get():
            ghost.place_forget()
        elif rtl:
            ghost.place(relx=1.0, x=-6, rely=0.5, anchor="e")
        else:
            ghost.place(x=6, rely=0.5, anchor="w")

    name.trace_add("write", update_ghost)
    update_ghost()

    room = tk.BooleanVar(value=False)
    tk.Checkbutton(body, text=cfg["in_person"], variable=room,
                   justify=side).pack(anchor=anchor, pady=(10, 0))

    def start(*_):
        answer.update(ok=True, label=name.get(), room=room.get())
        root.destroy()

    def cancel(*_):
        answer["ok"] = False
        root.destroy()

    buttons = tk.Frame(body)
    buttons.pack(fill="x", pady=(14, 0))
    # Start next to Cancel at the trailing edge; the order mirrors for right-to-left
    bside = "left" if rtl else "right"
    tk.Button(buttons, text=cfg["cancel"], width=12, command=cancel).pack(side=bside, padx=(6, 0))
    tk.Button(buttons, text=cfg["start"], width=14, command=start,
              default="active").pack(side=bside, padx=(6, 0))

    root.bind("<Return>", start)
    root.bind("<KP_Enter>", start)
    root.bind("<Escape>", cancel)
    root.protocol("WM_DELETE_WINDOW", cancel)

    root.update_idletasks()
    w, h = root.winfo_reqwidth(), root.winfo_reqheight()
    x = (root.winfo_screenwidth() - w) // 2
    y = (root.winfo_screenheight() - h) // 3
    root.geometry(f"+{x}+{y}")

    def grab_focus():
        # the tray called AllowSetForegroundWindow(ASFW_ANY) before starting us, so this
        # process may take the foreground; the field gets the keyboard, text selected (as
        # NSAlert's first responder does) so typing replaces the last project
        root.lift()
        root.focus_force()
        entry.focus_set()
        entry.select_range(0, "end")
        entry.icursor("end")

    root.after(50, grab_focus)
    root.mainloop()
    return answer["ok"], answer.get("label", ""), answer.get("room", False)


def main():
    try:
        ok, label, room = show(config())
    except Exception as e:                     # noqa: the tray shows this as "Recording failed"
        sys.stderr.write(f"start dialog failed: {e!r}\n")
        return 1
    sys.stdout.write(result_line(ok, label, room) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
