"""
Autocue Edit: a small window for making the edit of a session.

It fetches the recording open on the prompter, gathers its clips from
the camera card, syncs them with the takes and lays out the session
folder (see cli.make). Run with pythonw so no console shows.
"""

from __future__ import annotations

import json
import os
import queue
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from . import cli

SETTINGS = Path(os.environ.get("APPDATA") or Path.home()) / "Autocue" / "edit.json"
DEFAULTS: dict[str, Any] = {
    "pi": "http://autocue.local:8000",
    "edits": str(Path.home() / "Videos" / "Autocue"),
    "template": "",
    "clips": "",                # a folder to take clips from in place of the camera card
    "open_folder": True,
    "open_project": False,
}


def load_settings(path: Path = SETTINGS) -> dict[str, Any]:
    settings = dict(DEFAULTS)
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        settings.update({k: v for k, v in saved.items() if k in DEFAULTS and isinstance(v, type(DEFAULTS[k]))})
    except (OSError, ValueError):
        pass
    return settings


def save_settings(settings: dict[str, Any], path: Path = SETTINGS) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    except OSError:
        pass


def on_prompter(pi: str) -> str:
    """One line on the recording open on the prompter."""
    try:
        with urllib.request.urlopen(pi.rstrip("/") + "/recordings", timeout=4) as r:
            found = json.loads(r.read().decode("utf-8")).get("recordings") or []
    except (OSError, ValueError):
        return "Can't reach the prompter. Is it on, and on this network?"
    current = next((r for r in found if r.get("current")), None)
    if current is None:
        return "The prompter is on, but no recording is open on it."
    when = time.strftime("%d %b %H:%M", time.localtime(current.get("updated", 0)))
    takes = current.get("takes") or 0
    return f"{current.get('name')}  ·  {takes} take{'' if takes == 1 else 's'}  ·  {when}"


def on_cards() -> str:
    found = cli.cards()
    if not found:
        return "No camera card in this PC."
    return "  ".join(f"Card in {str(folder)[:2]} ({sum(1 for p in folder.iterdir() if p.suffix.lower() in cli.media.VIDEO)} clips)"
                     for folder in found)


class App:
    def __init__(self, root: Any, settings_path: Path = SETTINGS) -> None:
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk, self.root, self.path = tk, ttk, root, settings_path
        self.settings = load_settings(settings_path)
        self.said: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.busy = False
        self.made: Path | None = None
        root.title("Autocue Edit")
        try:
            ttk.Style().theme_use("vista")
        except tk.TclError:
            pass
        pad = {"padx": 14, "pady": (10, 0)}
        frame = ttk.Frame(root, padding=(0, 6, 0, 12))
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)

        def section(title: str) -> Any:
            box = ttk.LabelFrame(frame, text=title, padding=(12, 8))
            box.grid(sticky="ew", **pad)
            box.columnconfigure(1, weight=1)
            return box

        # ---- the session
        box = section("Session")
        self.source = tk.StringVar(value="pi")
        self.zip = tk.StringVar()
        ttk.Radiobutton(box, text="The recording open on the prompter", variable=self.source, value="pi").grid(
            row=0, column=0, columnspan=2, sticky="w")
        self.pi_line = ttk.Label(box, text="Looking...", foreground="#555")
        self.pi_line.grid(row=1, column=0, columnspan=2, sticky="w", padx=(22, 0))
        ttk.Button(box, text="Refresh", command=self.refresh, width=9).grid(row=0, column=2, rowspan=2, sticky="e")
        ttk.Radiobutton(box, text="An Edit zip or a session folder:", variable=self.source, value="file").grid(
            row=2, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(box, textvariable=self.zip).grid(row=2, column=1, sticky="ew", padx=6, pady=(8, 0))
        pick = ttk.Frame(box)
        pick.grid(row=2, column=2, pady=(8, 0))
        ttk.Button(pick, text="Zip...", width=6, command=self.pick_zip).pack(side="left")
        ttk.Button(pick, text="Folder...", width=8, command=self.pick_session).pack(side="left", padx=(4, 0))

        # ---- the clips
        box = section("Camera clips")
        self.clips_from = tk.StringVar(value="folder" if self.settings["clips"] else "card")
        self.clips = tk.StringVar(value=self.settings["clips"])
        ttk.Radiobutton(box, text="From the camera card", variable=self.clips_from, value="card").grid(
            row=0, column=0, columnspan=2, sticky="w")
        self.card_line = ttk.Label(box, text="", foreground="#555")
        self.card_line.grid(row=1, column=0, columnspan=3, sticky="w", padx=(22, 0))
        ttk.Radiobutton(box, text="From a folder:", variable=self.clips_from, value="folder").grid(
            row=2, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(box, textvariable=self.clips).grid(row=2, column=1, sticky="ew", padx=6, pady=(8, 0))
        ttk.Button(box, text="Browse...", command=lambda: self.pick_folder(self.clips, "card")).grid(
            row=2, column=2, pady=(8, 0))
        ttk.Label(box, text="Only the clips shot during the session are copied, into the session folder.",
                  foreground="#555").grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))

        # ---- where it goes
        box = section("Session folder")
        self.edits = tk.StringVar(value=self.settings["edits"])
        self.template = tk.StringVar(value=self.settings["template"])
        for row, (label, var) in enumerate((("Make it in:", self.edits), ("Start from template:", self.template))):
            ttk.Label(box, text=label).grid(row=row, column=0, sticky="w", pady=2)
            ttk.Entry(box, textvariable=var).grid(row=row, column=1, sticky="ew", padx=6, pady=2)
            ttk.Button(box, text="Browse...", command=lambda v=var: self.pick_folder(v)).grid(row=row, column=2, pady=2)
        self.open_folder = tk.BooleanVar(value=self.settings["open_folder"])
        self.open_project = tk.BooleanVar(value=self.settings["open_project"])
        ticks = ttk.Frame(box)
        ticks.grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Checkbutton(ticks, text="Open the folder when done", variable=self.open_folder).pack(side="left")
        ttk.Checkbutton(ticks, text="Open the Premiere project when done", variable=self.open_project).pack(
            side="left", padx=(18, 0))

        # ---- go
        bar = ttk.Frame(frame)
        bar.grid(sticky="ew", **pad)
        bar.columnconfigure(1, weight=1)
        self.go = ttk.Button(bar, text="Make the edit", command=self.start)
        self.go.grid(row=0, column=0, ipadx=14, ipady=4)
        self.progress = ttk.Progressbar(bar, mode="indeterminate")
        self.progress.grid(row=0, column=1, sticky="ew", padx=12)
        self.folder_btn = ttk.Button(bar, text="Open folder", command=self.show_folder, state="disabled")
        self.folder_btn.grid(row=0, column=2)
        self.project_btn = ttk.Button(bar, text="Open in Premiere", command=self.show_project, state="disabled")
        self.project_btn.grid(row=0, column=3, padx=(6, 0))

        self.log = tk.Text(frame, height=11, wrap="word", state="disabled", relief="flat",
                           background="#ffffff", font=("Segoe UI", 9), padx=8, pady=6)
        self.log.grid(sticky="nsew", padx=14, pady=(10, 0))
        self.log.tag_configure("bad", foreground="#b00020")
        self.log.tag_configure("good", foreground="#0a6b2b")
        frame.rowconfigure(frame.grid_size()[1] - 1, weight=1)

        root.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()
        self.tick()

    # ---- small things

    def pick_zip(self) -> None:
        from tkinter import filedialog
        chosen = filedialog.askopenfilename(title="An Edit zip from the remote", filetypes=[("Zip", "*.zip")],
                                            initialdir=str(Path.home() / "Downloads"))
        if chosen:
            self.zip.set(chosen)
            self.source.set("file")

    def pick_session(self) -> None:
        from tkinter import filedialog
        chosen = filedialog.askdirectory(title="A session folder", initialdir=self.edits.get() or None)
        if chosen:
            self.zip.set(chosen)
            self.source.set("file")

    def pick_folder(self, var: Any, then: str = "") -> None:
        from tkinter import filedialog
        chosen = filedialog.askdirectory(initialdir=var.get() or None)
        if chosen:
            var.set(str(Path(chosen)))
            if then:
                self.clips_from.set("folder")

    def refresh(self) -> None:
        self.pi_line.configure(text="Looking...")
        self.card_line.configure(text=on_cards())
        pi = self.settings["pi"]
        threading.Thread(target=lambda: self.said.put(("pi", on_prompter(pi))), daemon=True).start()

    def say(self, text: str, tag: str = "") -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text.rstrip() + "\n", tag)
        self.log.see("end")
        self.log.configure(state="disabled")

    def keep(self) -> None:
        self.settings.update({
            "edits": self.edits.get().strip(), "template": self.template.get().strip(),
            "clips": self.clips.get().strip() if self.clips_from.get() == "folder" else "",
            "open_folder": bool(self.open_folder.get()), "open_project": bool(self.open_project.get())})
        save_settings(self.settings, self.path)

    def close(self) -> None:
        self.keep()
        self.root.destroy()

    def show_folder(self) -> None:
        if self.made is not None:
            os.startfile(self.made)         # noqa: S606

    def show_project(self) -> None:
        project = cli.project_in(self.made) if self.made is not None else None
        if project is not None:
            os.startfile(project)           # noqa: S606

    # ---- the job, off the window's thread

    def start(self) -> None:
        if self.busy:
            return
        self.keep()
        source = None
        if self.source.get() == "file":
            if not self.zip.get().strip():
                self.say("Choose the zip or the session folder first.", "bad")
                return
            source = Path(self.zip.get().strip())
        clips = Path(self.settings["clips"]) if self.settings["clips"] else None
        template = Path(self.settings["template"]) if self.settings["template"] else None
        edits = Path(self.settings["edits"] or DEFAULTS["edits"])
        self.busy = True
        self.go.configure(state="disabled")
        self.progress.start(12)
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

        def work() -> None:
            try:
                made = cli.make(source, self.settings["pi"], edits, template, clips_from=clips,
                                say=lambda text: self.said.put(("say", str(text))))
                self.said.put(("done", made))
            except cli.NoClips as e:
                self.said.put(("noclips", e))
            except SystemExit as e:
                self.said.put(("failed", str(e.code)))
            except Exception as e:  # noqa: BLE001 - shown to the person, whatever it was
                self.said.put(("failed", f"{type(e).__name__}: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def tick(self) -> None:
        try:
            while True:
                kind, what = self.said.get_nowait()
                if kind == "pi":
                    self.pi_line.configure(text=what)
                elif kind == "say":
                    self.say(what)
                else:
                    self.finish(kind, what)
        except queue.Empty:
            pass
        self.root.after(120, self.tick)

    def finish(self, kind: str, what: Any) -> None:
        self.busy = False
        self.progress.stop()
        self.go.configure(state="normal")
        if kind == "failed":
            self.say(what, "bad")
            return
        self.made = what.root if kind == "noclips" else what
        self.folder_btn.configure(state="normal")
        self.project_btn.configure(state="normal" if cli.project_in(self.made) else "disabled")
        if kind == "noclips":
            self.say(str(what), "bad")
            return
        self.say("Done. Import the two XMLs from the session's XML folder into the Premiere project.", "good")
        if self.open_folder.get():
            self.show_folder()
        if self.open_project.get():
            self.show_project()


def main() -> None:
    import tkinter as tk
    try:        # sharp text on a scaled display, not a stretched picture of it
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    root = tk.Tk()
    try:
        root.tk.call("tk", "scaling", root.winfo_fpixels("1i") / 72.0)
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
