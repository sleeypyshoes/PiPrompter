"""
Autocue Edit: a small window that brings a finished edit to this PC.

The prompter makes the edit; this finds the prompter on the network,
shows the newest finished edit, fetches it into a folder here and opens
it in Premiere. Under "More options" the edit can be made on this PC
instead (see cli.make). Run with pythonw so no console shows.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from . import cli, launcher, pull

SETTINGS = Path(os.environ.get("APPDATA") or Path.home()) / "Autocue" / "edit.json"
DEFAULTS: dict[str, Any] = {
    "pi": "",                   # the prompter's address, if typed; empty: found by itself
    "found": "",                # where it was last found
    "edits": str(Path.home() / "Videos" / "Autocue"),
    "template": "",
    "clips": "",                # a folder to take clips from in place of the camera card
    "open_folder": True,
    "open_project": False,
    "watch": False,             # fetch each finished edit by itself
}

# The remote's colours
BG, CARD, LINE, TEXT, MUTED, GOLD, GOOD, BAD = "#0c0c0c", "#171717", "#2a2a2a", "#f2f2f2", "#8d8d8d", "#f0d43a", "#5fd38a", "#ff6b6b"
FONT = "Segoe UI"


def load_settings(path: Path = SETTINGS) -> dict[str, Any]:
    settings = dict(DEFAULTS)
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        settings.update({k: v for k, v in saved.items() if k in DEFAULTS and isinstance(v, type(DEFAULTS[k]))})
    except (OSError, ValueError):
        pass
    if settings["pi"].rstrip("/") == "http://autocue.local:8000":
        settings["pi"] = ""         # the old fixed address: it is tried anyway, and found by itself where the name does not work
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
        with pull.opened(pi.rstrip("/") + "/recordings", 4) as r:
            found = json.loads(r.read().decode("utf-8")).get("recordings") or []
    except (OSError, ValueError) as e:
        if pull.shut_out(e):
            return "This computer has to be let in to the prompter first."
        return "Can't reach the prompter. Is it on, and on this network?"
    current = next((r for r in found if r.get("current")), None)
    if current is None:
        return "The prompter is on, but no session is open on it."
    when = time.strftime("%d %b %H:%M", time.localtime(current.get("updated", 0)))
    takes = current.get("takes") or 0
    return f"{current.get('name')}  ·  {takes} take{'' if takes == 1 else 's'}  ·  {when}"


def newest(pi: str, edits: Path) -> tuple[str, str, bool]:
    """The newest finished edit on the prompter: its name, a line about it, and whether there is anything to fetch."""
    try:
        said = pull.asked(pi, timeout=4)
    except SystemExit:
        return "The prompter stopped answering", "Is it still on, and on this network?", False
    found = said.get("sessions") or []
    if said.get("shut"):
        return "Not let in yet", str(said.get("why") or ""), True       # Fetch asks again
    if not found:
        return "Nothing to fetch yet", str(said.get("why") or "An edit is listed here once the prompter has brought in "
                                           "the footage and made it."), False
    first = found[0]
    here = pull.settled(first, edits)
    size = f"{len(first['files'])} files  ·  {pull.megabytes(first['bytes'])}"
    return first["name"], f"{size}  ·  {'already on this PC' if here else 'ready to fetch'}", True


def on_cards() -> str:
    found = cli.cards()
    if not found:
        return "No camera card in this PC."
    return "  ".join(f"Card in {str(folder)[:2]} ({len(cli.camera_cards.sorted_out(folder)[0])} clips)"
                     for folder in found)


def dress(root: Any) -> None:
    """The window in the remote's dark colours."""
    from tkinter import ttk
    style = ttk.Style(root)
    style.theme_use("clam")
    root.configure(background=BG)
    style.configure(".", background=BG, foreground=TEXT, font=(FONT, 10), bordercolor=LINE, lightcolor=CARD, darkcolor=CARD,
                    troughcolor=LINE, focuscolor=CARD)
    for name, back in (("TFrame", BG), ("Card.TFrame", CARD)):
        style.configure(name, background=back)
    for name, back, fore, font in (("TLabel", BG, TEXT, (FONT, 10)), ("Muted.TLabel", BG, MUTED, (FONT, 9)),
                                   ("Title.TLabel", BG, TEXT, (FONT, 15, "bold")), ("Card.TLabel", CARD, TEXT, (FONT, 10)),
                                   ("Small.Card.TLabel", CARD, MUTED, (FONT, 9)), ("Kicker.Card.TLabel", CARD, GOLD, (FONT, 8, "bold")),
                                   ("Name.Card.TLabel", CARD, TEXT, (FONT, 16, "bold"))):
        style.configure(name, background=back, foreground=fore, font=font)
    style.configure("TButton", background="#262626", foreground=TEXT, borderwidth=0, padding=(12, 6), font=(FONT, 9))
    style.map("TButton", background=[("disabled", "#1b1b1b"), ("active", "#333333")], foreground=[("disabled", "#5a5a5a")])
    style.configure("Go.TButton", background=GOLD, foreground="#000000", padding=(22, 10), font=(FONT, 11, "bold"))
    style.map("Go.TButton", background=[("disabled", "#4a4420"), ("active", "#ffe45c")], foreground=[("disabled", "#8a8250")])
    style.configure("Link.TButton", background=BG, foreground=MUTED, padding=(0, 4), font=(FONT, 9))
    style.map("Link.TButton", background=[("active", BG)], foreground=[("active", TEXT)])
    for name, back in (("TCheckbutton", BG), ("TRadiobutton", BG), ("Card.TCheckbutton", CARD), ("Card.TRadiobutton", CARD)):
        style.configure(name, background=back, foreground=TEXT, indicatorcolor="#262626", indicatorbackground="#262626",
                        indicatorforeground="#000000", upperbordercolor="#555555", lowerbordercolor="#555555", padding=(0, 3),
                        indicatorsize=round(13 * root.winfo_fpixels("1i") / 96.0), indicatormargin=(0, 0, 8, 0))
        radio = name.endswith("TRadiobutton")      # a yellow dot in a round one, a yellow box with a black mark in a square one
        style.map(name, background=[("active", back)], foreground=[("disabled", MUTED)],
                  indicatorbackground=[("selected", "#262626" if radio else GOLD)],
                  indicatorforeground=[("selected", GOLD if radio else "#000000")])
    style.configure("TEntry", fieldbackground="#0f0f0f", foreground=TEXT, insertcolor=TEXT, bordercolor=LINE, padding=5)
    style.configure("Horizontal.TProgressbar", background=GOLD, troughcolor="#262626", bordercolor="#262626",
                    lightcolor=GOLD, darkcolor=GOLD, thickness=6)
    try:        # Windows: a dark title bar to go with it
        import ctypes
        root.update_idletasks()
        window = ctypes.windll.user32.GetParent(root.winfo_id())
        ctypes.windll.dwmapi.DwmSetWindowAttribute(window, 20, ctypes.byref(ctypes.c_int(1)), 4)
    except (AttributeError, OSError):
        pass


class App:
    def __init__(self, root: Any, settings_path: Path = SETTINGS) -> None:
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk, self.root, self.path = tk, ttk, root, settings_path
        self.settings = load_settings(settings_path)
        self.said: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.busy = False
        self.pi = ""                            # where the prompter is, once found
        self.made: Path | None = None
        self.fetching = threading.Lock()        # one fetch at a time, asked for or by itself
        self.open = True
        root.title("Autocue Edit")
        dress(root)
        scale = root.winfo_fpixels("1i") / 96.0        # sizes given in pixels follow the display's scaling

        def px(n: int) -> int:
            return round(n * scale)
        root.minsize(px(680), 0)
        frame = ttk.Frame(root, padding=(20, 16, 20, 16))
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)

        # ---- the top line: what this is, and whether the prompter is there
        top = ttk.Frame(frame)
        top.grid(sticky="ew")
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="Autocue Edit", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        link = ttk.Frame(top)
        link.grid(row=0, column=2, sticky="e")
        self.dot = ttk.Label(link, text="●", foreground=MUTED)
        self.dot.pack(side="left")
        self.link_line = ttk.Label(link, text="Looking for the prompter...", style="Muted.TLabel")
        self.link_line.pack(side="left", padx=(6, 10))
        ttk.Button(link, text="Look again", command=self.connect).pack(side="left")

        # ---- the one thing it is for
        card = ttk.Frame(frame, style="Card.TFrame", padding=(20, 16))
        card.grid(sticky="ew", pady=(14, 0))
        card.columnconfigure(0, weight=1)
        ttk.Label(card, text="NEWEST FINISHED EDIT", style="Kicker.Card.TLabel").grid(row=0, column=0, sticky="w")
        self.name_line = ttk.Label(card, text="Looking...", style="Name.Card.TLabel")
        self.name_line.grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.done_line = ttk.Label(card, text="", style="Small.Card.TLabel", wraplength=px(400), justify="left")
        self.done_line.grid(row=2, column=0, sticky="w", pady=(2, 0))
        self.fetch_btn = ttk.Button(card, text="Fetch to this PC", style="Go.TButton", command=self.fetch, state="disabled")
        self.fetch_btn.grid(row=0, column=1, rowspan=3, sticky="e", padx=(16, 0))
        self.progress = ttk.Progressbar(card, mode="determinate", maximum=1000)
        self.progress.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(14, 0))
        self.status = ttk.Label(card, text="Footage, sound and timelines come over the network, ready to open in Premiere.",
                                style="Small.Card.TLabel", wraplength=px(620), justify="left")
        self.status.grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 0))
        after = ttk.Frame(card, style="Card.TFrame")
        after.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        self.project_btn = ttk.Button(after, text="Open in Premiere", command=self.show_project, state="disabled")
        self.project_btn.pack(side="left")
        self.folder_btn = ttk.Button(after, text="Open folder", command=self.show_folder, state="disabled")
        self.folder_btn.pack(side="left", padx=(8, 0))
        self.watch = tk.BooleanVar(value=self.settings["watch"])
        ttk.Checkbutton(after, text="Fetch each new edit by itself", style="Card.TCheckbutton", variable=self.watch,
                        command=self.keep).pack(side="right")

        # ---- what happened, line by line
        self.log = tk.Text(frame, height=5, wrap="word", state="disabled", relief="flat", background=BG, foreground=MUTED,
                           font=(FONT, 9), padx=2, pady=6, highlightthickness=0, borderwidth=0)
        self.log.grid(sticky="nsew", pady=(8, 0))
        self.log.grid_remove()                          # shown once there is something to say
        self.log.tag_configure("bad", foreground=BAD)
        self.log.tag_configure("good", foreground=GOOD)

        # ---- everything else, out of the way until asked for
        self.more_btn = ttk.Button(frame, text="▸  More options", style="Link.TButton", command=self.toggle_more)
        self.more_btn.grid(row=3, sticky="w", pady=(4, 0))      # rows named: the log above is out of the grid until used
        self.more = more = ttk.Frame(frame)
        more.columnconfigure(0, weight=1)

        def section(title: str, note: str = "") -> Any:
            ttk.Label(more, text=title.upper(), foreground=GOLD, font=(FONT, 8, "bold")).grid(sticky="w", pady=(14, 2))
            if note:
                ttk.Label(more, text=note, style="Muted.TLabel", wraplength=px(620), justify="left").grid(sticky="w", pady=(0, 4))
            box = ttk.Frame(more)
            box.grid(sticky="ew")
            box.columnconfigure(1, weight=1)
            return box

        box = section("Folders on this PC")
        self.edits = tk.StringVar(value=self.settings["edits"])
        self.template = tk.StringVar(value=self.settings["template"])
        for row, (label, var) in enumerate((("Save edits in", self.edits), ("Project template", self.template))):
            ttk.Label(box, text=label).grid(row=row, column=0, sticky="w", pady=3)
            ttk.Entry(box, textvariable=var).grid(row=row, column=1, sticky="ew", padx=8, pady=3)
            ttk.Button(box, text="Browse...", command=lambda v=var: self.pick_folder(v)).grid(row=row, column=2, pady=3)
        self.open_folder = tk.BooleanVar(value=self.settings["open_folder"])
        self.open_project = tk.BooleanVar(value=self.settings["open_project"])
        ticks = ttk.Frame(box)
        ticks.grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Checkbutton(ticks, text="Open the folder when done", variable=self.open_folder).pack(side="left")
        ttk.Checkbutton(ticks, text="Open Premiere when done", variable=self.open_project).pack(side="left", padx=(18, 0))

        box = section("The prompter", "Found by itself on this network. Type its address only if it is not found.")
        self.address = tk.StringVar(value=self.settings["pi"])
        ttk.Label(box, text="Address").grid(row=0, column=0, sticky="w")
        ttk.Entry(box, textvariable=self.address).grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Button(box, text="Connect", command=self.connect).grid(row=0, column=2)

        box = section("Make the edit on this PC instead",
                      "For when the prompter has not made it: the reads come from the prompter and the clips from the camera card.")
        self.source = tk.StringVar(value="pi")
        self.zip = tk.StringVar()
        ttk.Radiobutton(box, text="The session open on the prompter", variable=self.source, value="pi").grid(
            row=0, column=0, columnspan=3, sticky="w")
        self.pi_line = ttk.Label(box, text="", style="Muted.TLabel")
        self.pi_line.grid(row=1, column=0, columnspan=3, sticky="w", padx=(24, 0))
        ttk.Radiobutton(box, text="An Edit zip or a session folder", variable=self.source, value="file").grid(
            row=2, column=0, sticky="w", pady=(4, 0))
        ttk.Entry(box, textvariable=self.zip).grid(row=2, column=1, sticky="ew", padx=8, pady=(4, 0))
        pick = ttk.Frame(box)
        pick.grid(row=2, column=2, pady=(4, 0))
        ttk.Button(pick, text="Zip...", command=self.pick_zip).pack(side="left")
        ttk.Button(pick, text="Folder...", command=self.pick_session).pack(side="left", padx=(4, 0))
        self.clips_from = tk.StringVar(value="folder" if self.settings["clips"] else "card")
        self.clips = tk.StringVar(value=self.settings["clips"])
        ttk.Radiobutton(box, text="Clips from the camera card", variable=self.clips_from, value="card").grid(
            row=3, column=0, columnspan=3, sticky="w", pady=(10, 0))
        self.card_line = ttk.Label(box, text="", style="Muted.TLabel")
        self.card_line.grid(row=4, column=0, columnspan=3, sticky="w", padx=(24, 0))
        ttk.Radiobutton(box, text="Clips from a folder", variable=self.clips_from, value="folder").grid(
            row=5, column=0, sticky="w", pady=(4, 0))
        ttk.Entry(box, textvariable=self.clips).grid(row=5, column=1, sticky="ew", padx=8, pady=(4, 0))
        ttk.Button(box, text="Browse...", command=lambda: self.pick_folder(self.clips, "card")).grid(
            row=5, column=2, sticky="ew", pady=(4, 0))
        self.go = ttk.Button(box, text="Make the edit", command=self.start)
        self.go.grid(row=6, column=0, sticky="w", pady=(12, 0))

        root.protocol("WM_DELETE_WINDOW", self.close)
        threading.Thread(target=self.watching, daemon=True).start()
        self.connect()
        self.tick()

    # ---- small things

    def toggle_more(self) -> None:
        if self.more.winfo_manager():
            self.more.grid_remove()
            self.more_btn.configure(text="▸  More options")
        else:
            self.more.grid(row=4, sticky="ew")
            self.more_btn.configure(text="▾  Fewer options")
            self.card_line.configure(text=on_cards())
        self.root.geometry("")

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

    def known(self) -> list[str]:
        """The addresses to try first: the one typed, then where it was last."""
        return [pull.address(self.settings["pi"]), self.settings["found"]]

    def connect(self) -> None:
        """Find the prompter: at the address typed, where it was last, by name, or by looking round the network."""
        self.keep()
        self.dot.configure(foreground=MUTED)
        self.link_line.configure(text="Looking for the prompter...")
        known = self.known()
        threading.Thread(target=lambda: self.said.put(("at", pull.find(known) or "")), daemon=True).start()

    def found_at(self, url: str) -> None:
        self.pi = url
        if not url:
            self.dot.configure(foreground=BAD)
            self.link_line.configure(text="Prompter not found")
            self.name_line.configure(text="Can't find the prompter")
            self.done_line.configure(text="Is it switched on, and on the same network as this PC?")
            self.fetch_btn.configure(state="disabled")
            return
        self.settings["found"] = url
        save_settings(self.settings, self.path)
        self.dot.configure(foreground=GOOD)
        self.link_line.configure(text=f"Prompter connected  ·  {urllib.parse.urlsplit(url).hostname}")
        self.refresh()

    def refresh(self) -> None:
        """Ask the prompter again what it has."""
        if not self.pi:
            return
        pi, edits = self.pi, Path(self.edits.get().strip() or DEFAULTS["edits"])
        threading.Thread(target=lambda: self.said.put(("pi", on_prompter(pi))), daemon=True).start()
        threading.Thread(target=lambda: self.said.put(("ready", newest(pi, edits))), daemon=True).start()

    def say(self, text: str, tag: str = "") -> None:
        self.log.grid()
        self.log.configure(state="normal")
        self.log.insert("end", text.rstrip() + "\n", tag)
        self.log.configure(height=min(8, max(1, int(self.log.index("end-1c").split(".")[0]) - 1)))
        self.log.see("end-2c")
        self.root.geometry("")              # the window grows to hold it
        self.log.configure(state="disabled")

    def keep(self) -> None:
        self.settings.update({
            "pi": self.address.get().strip(),
            "edits": self.edits.get().strip(), "template": self.template.get().strip(),
            "clips": self.clips.get().strip() if self.clips_from.get() == "folder" else "",
            "open_folder": bool(self.open_folder.get()), "open_project": bool(self.open_project.get()),
            "watch": bool(self.watch.get())})
        save_settings(self.settings, self.path)

    def watching(self) -> None:
        """
        Off the window's thread, for as long as it is open: the prompter is
        looked for again if it was lost, what it has is kept fresh, and each
        edit it finishes is fetched, if that is ticked.
        """
        turn = 0
        while self.open:
            time.sleep(15)
            turn += 1
            if self.busy:
                continue
            if not self.pi:
                url = pull.find(self.known(), look=turn % 4 == 0)       # round the whole network only once a minute
                if url:
                    self.said.put(("at", url))
                continue
            pi, edits = self.pi, Path(self.settings["edits"] or DEFAULTS["edits"])
            try:
                found = pull.sessions(pi)
                for session in reversed(found):
                    if self.settings["watch"] and self.open and not pull.settled(session, edits):
                        self.said.put(("begin", session["name"]))
                        with self.fetching:
                            made = pull.pull(pi, edits, session["stamp"], lambda text: self.said.put(("say", str(text))), found,
                                             progress=lambda *n: self.said.put(("progress", n)))
                        self.said.put(("fetched", made))
                self.said.put(("ready", newest(pi, edits)))
            except SystemExit:
                self.said.put(("at", ""))       # gone: looked for again in a moment
            except (pull.NothingReady, OSError):
                continue

    def close(self) -> None:
        self.open = False
        self.keep()
        self.root.destroy()

    def show_folder(self) -> None:
        if self.made is not None:
            os.startfile(self.made)         # noqa: S606

    def show_project(self) -> None:
        """Premiere, by the folder's own launcher when it has one: that also points the timelines at the media here."""
        if self.made is None:
            return
        opener = next(iter(self.made.glob("Open in Premiere*.bat")), None) or cli.project_in(self.made)
        if opener is not None:
            os.startfile(opener)            # noqa: S606

    # ---- the job, off the window's thread

    def fetch(self) -> None:
        self.start("done")

    def begin(self, line: str, counted: bool) -> None:
        self.busy = True
        self.go.configure(state="disabled")
        self.fetch_btn.configure(state="disabled")
        self.status.configure(text=line)
        self.progress.stop()
        self.progress.configure(mode="determinate" if counted else "indeterminate", value=0)
        if not counted:
            self.progress.start(12)
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.grid_remove()
        self.log.configure(state="disabled")

    def start(self, how: str = "") -> None:
        """Fetch the finished edit ("done"), or make one here from what is chosen under More options."""
        if self.busy:
            return
        self.keep()
        how = how or self.source.get()
        source = None
        if how == "file":
            if not self.zip.get().strip():
                self.say("Choose the zip or the session folder first.", "bad")
                return
            source = Path(self.zip.get().strip())
        elif not self.pi:
            self.say("The prompter has not been found yet.", "bad")
            return
        pi = self.pi
        clips = Path(self.settings["clips"]) if self.settings["clips"] else None
        template = Path(self.settings["template"]) if self.settings["template"] else None
        edits = Path(self.settings["edits"] or DEFAULTS["edits"])
        self.begin("Fetching..." if how == "done" else "Making the edit...", how == "done")

        def work() -> None:
            try:
                if how == "done":
                    with self.fetching:
                        made = pull.pull(pi, edits, say=lambda text: self.said.put(("say", str(text))),
                                         progress=lambda *n: self.said.put(("progress", n)))
                    self.said.put(("fetched", made))
                    return
                made = cli.make(source, pi, edits, template, clips_from=clips,
                                say=lambda text: self.said.put(("say", str(text))))
                self.said.put(("done", made))
            except pull.NothingReady as e:
                self.said.put(("failed", str(e)))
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
                if kind == "at":
                    self.found_at(what)
                elif kind == "pi":
                    self.pi_line.configure(text=what)
                elif kind == "ready":
                    if not self.busy:
                        self.name_line.configure(text=what[0])
                        self.done_line.configure(text=what[1])
                        self.fetch_btn.configure(state="normal" if what[2] else "disabled")
                elif kind == "say":
                    self.say(what)
                elif kind == "begin":
                    self.begin(f"Fetching {what}...", True)
                elif kind == "progress":
                    done, total, rate = what
                    self.progress.configure(value=1000 * done / max(total, 1))
                    self.status.configure(text=f"{pull.megabytes(done)} of {pull.megabytes(total)}  ·  {rate / 1e6:.1f} MB a second")
                else:
                    self.finish(kind, what)
        except queue.Empty:
            pass
        self.root.after(120, self.tick)

    def finish(self, kind: str, what: Any) -> None:
        self.busy = False
        self.progress.stop()
        self.progress.configure(mode="determinate", value=1000 if kind in ("fetched", "done") else 0)
        self.go.configure(state="normal")
        self.fetch_btn.configure(state="normal" if self.pi else "disabled")
        if kind == "failed":
            self.status.configure(text="That did not work. The reason is below.")
            self.say(what, "bad")
            return
        self.made = what.root if kind == "noclips" else what
        self.folder_btn.configure(state="normal")
        can_open = bool(cli.project_in(self.made) or any(self.made.glob("Open in Premiere*.bat")))
        self.project_btn.configure(state="normal" if can_open else "disabled")
        if kind == "noclips":
            self.status.configure(text="No clips were found for it. The reason is below.")
            self.say(str(what), "bad")
            return
        if kind == "fetched":
            timeline = launcher.to_import(self.made)
            named = timeline.name if timeline else "the Premiere.xml"
            self.status.configure(text=f"On this PC: {self.made.name}. Press Open in Premiere, then import {named}.")
            self.say(f"Done. In Premiere, import {named}: it brings in the footage, the sound and both timelines.", "good")
            self.refresh()
        else:
            self.status.configure(text=f"Made: {self.made.name}.")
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
    with contextlib.suppress(tk.TclError):
        root.tk.call("tk", "scaling", root.winfo_fpixels("1i") / 72.0)
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
