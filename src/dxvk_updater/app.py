"""All Tk calls live on the UI thread; workers only put messages into a queue."""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import queue
import sys
import threading
import tkinter as tk
import webbrowser
from datetime import datetime
from functools import partial
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from . import __version__
from .engine import Installer, StaleRestore
from .game import game_support
from .model import FILES, RELEASES_URL, UpdaterError
from .network import FeedClient
from .settings import remember_game, settings_directory, suggested_game
from .program_update import fetch_program, prepare_update, handoff, cancel_prepared
from .windows import window_work_size

BG = "#0B1018"
PANEL = "#111B28"
CARD = "#162232"
EDGE = "#23374A"
CYAN = "#5DE2E7"
TEXT = "#ECF3F9"
MUTED = "#91A6B9"
GREEN = "#8EE0B2"
AMBER = "#F3CA86"
LOG = logging.getLogger("dxvk_updater")


def human_size(size):
    return f"{size / 1024**2:.2f} MB" if size >= 1024**2 else f"{size / 1024:.1f} KB"


class KeyboardButton(ctk.CTkButton):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        width, color = self.cget("border_width"), self.cget("border_color")
        tk.Frame.configure(self, takefocus=lambda path: int(self.cget("state") != "disabled"))
        tk.Misc.bind(self, "<FocusIn>", lambda event: self.configure(border_width=2, border_color=TEXT))
        tk.Misc.bind(self, "<FocusOut>", lambda event: self.configure(border_width=width, border_color=color))
        tk.Misc.bind(self, "<Return>", self._activate)
        tk.Misc.bind(self, "<space>", self._activate)

    def _activate(self, event):
        self.invoke()
        return "break"


class App(ctk.CTk):
    def __init__(self, *, game=None):
        super().__init__()
        self.title(f"ElDewrito DXVK Updater · {__version__}")
        self._fit_window()
        self.configure(fg_color=BG)
        self.events = queue.Queue()
        self.cancel = threading.Event()
        self.busy = False
        self.manifest = None
        self.status = None
        self.local_status = None
        self.program = None
        self.program_deferred = False
        self.check_error = ""
        self.closing = False
        self.game_info = ("Unrecognized ElDewrito build", False)
        self.game = game or suggested_game()
        self.details_visible = False
        self.operation = None
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(60, self._poll)
        self.after(250, self.check)

    def label(self, parent, text, size=14, color=TEXT, weight="normal", **kwargs):
        return ctk.CTkLabel(parent, text=text, text_color=color,
                            font=ctk.CTkFont(family="Segoe UI", size=size, weight=weight), **kwargs)

    def button(self, parent, text, command, primary=False, **kwargs):
        return KeyboardButton(parent, text=text, command=command, height=42,
                             corner_radius=8, font=ctk.CTkFont("Segoe UI", 13, "bold"),
                             fg_color=CYAN if primary else CARD,
                             hover_color="#8BEFF0" if primary else "#20374B",
                             text_color=BG if primary else TEXT,
                             border_width=0 if primary else 1, border_color=EDGE, **kwargs)

    def _build(self):
        content = ctk.CTkScrollableFrame(self, fg_color=BG, corner_radius=0)
        content.grid(row=0, column=0, sticky="nsew")
        content.grid_columnconfigure(1, weight=1)
        side = ctk.CTkFrame(content, width=210, height=700, corner_radius=0, fg_color=PANEL)
        side.grid(row=0, column=0, sticky="nsew")
        side.grid_propagate(False)
        side.grid_columnconfigure(0, weight=1)
        side.grid_rowconfigure(5, weight=1)
        emblem = tk.Canvas(side, width=130, height=108, bg=PANEL, highlightthickness=0)
        emblem.grid(row=0, column=0, pady=(36, 8))
        emblem.create_polygon(65, 8, 108, 32, 108, 79, 65, 103, 22, 79, 22, 32, outline=EDGE, width=2, fill=PANEL)
        emblem.create_polygon(42, 31, 88, 31, 65, 79, outline=CYAN, width=3, fill=PANEL)
        emblem.create_line(50, 47, 80, 47, fill=CYAN, width=2)
        self.label(side, "ELDEWRITO", 20, weight="bold").grid(row=1, column=0)
        self.label(side, "DXVK UPDATER", 11, CYAN, "bold").grid(row=2, column=0, pady=(4, 36))
        self.label(side, "PATCH MANAGER", 10, MUTED, "bold").grid(row=3, column=0, sticky="w", padx=24)
        ctk.CTkFrame(side, height=1, fg_color=EDGE).grid(row=4, column=0, sticky="ew", padx=24, pady=16)
        self.check_button = self.button(side, "Check again", self.check)
        self.check_button.grid(row=6, column=0, padx=20, pady=6, sticky="ew")
        self.repair_button = self.button(side, "Repair patch", self.repair)
        self.repair_button.grid(row=7, column=0, padx=20, pady=6, sticky="ew")
        self.restore_button = self.button(side, "Restore previous update", self.restore)
        self.restore_button.grid(row=8, column=0, padx=20, pady=6, sticky="ew")
        self.label(side, f"VERSION {__version__}\nWindows · ElDewrito 0.7", 11, MUTED, justify="left").grid(row=9, column=0, sticky="w", padx=24, pady=24)

        body = ctk.CTkFrame(content, fg_color="transparent")
        body.grid(row=0, column=1, sticky="nsew", padx=32, pady=28)
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(4, weight=1)
        header = ctk.CTkFrame(body, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 22))
        self.label(header, "A smoother way to play.", 29, weight="bold").pack(anchor="w")
        self.label(header, "Your ElDewrito DXVK patch, kept up to date.", 14, MUTED).pack(anchor="w", pady=(6, 0))

        location = ctk.CTkFrame(body, fg_color=PANEL, corner_radius=10, border_width=1, border_color=EDGE)
        location.grid(row=1, column=0, sticky="ew", pady=(0, 18))
        location.grid_columnconfigure(0, weight=1)
        self.label(location, "GAME FOLDER", 10, MUTED, "bold").grid(row=0, column=0, sticky="w", padx=18, pady=(12, 0))
        self.folder_label = self.label(location, self._folder_text(), 12, anchor="w", wraplength=480)
        self.folder_label.grid(row=1, column=0, sticky="ew", padx=18, pady=(2, 12))
        self.folder_button = self.button(location, "Choose folder", self.choose_folder, width=130)
        self.folder_button.grid(row=0, column=1, rowspan=2, padx=14, pady=14)

        versions = ctk.CTkFrame(body, fg_color="transparent")
        versions.grid(row=2, column=0, sticky="ew", pady=(0, 18))
        versions.grid_columnconfigure((0, 1), weight=1, uniform="versions")
        self.installed_value, self.installed_date = self._version_card(versions, 0, "INSTALLED PATCH", "Not checked", "Select your game folder")
        self.available_value, self.available_date = self._version_card(versions, 1, "AVAILABLE PATCH", "Checking…", "From duckfudge / eldewrito-dxvk")

        self.notice = ctk.CTkFrame(body, fg_color=PANEL, corner_radius=12, border_width=1, border_color=EDGE)
        self.notice.grid(row=3, column=0, sticky="ew", pady=(0, 16))
        self.notice.grid_columnconfigure(0, weight=1)
        self.badge = self.label(self.notice, "CONNECTING TO GITHUB", 10, CYAN, "bold")
        self.badge.grid(row=0, column=0, sticky="w", padx=20, pady=(16, 4))
        self.headline = self.label(self.notice, "Checking for patch updates", 20, weight="bold", anchor="w", wraplength=600)
        self.headline.grid(row=1, column=0, sticky="ew", padx=20)
        self.summary = self.label(self.notice, "This only takes a moment.", 13, MUTED, anchor="w", justify="left", wraplength=600)
        self.summary.grid(row=2, column=0, sticky="ew", padx=20, pady=(6, 8))
        self.file_list = self.label(self.notice, "", 12, MUTED, anchor="w", justify="left")
        self.file_list.grid(row=3, column=0, sticky="w", padx=20)
        actions = ctk.CTkFrame(self.notice, fg_color="transparent")
        actions.grid(row=4, column=0, sticky="w", padx=20, pady=(12, 18))
        self.update_button = self.button(actions, "Update now", self.update, primary=True, width=160)
        self.update_button.pack(side="left")
        self.later_button = self.button(actions, "Later", self.later, width=92)
        self.later_button.pack(side="left", padx=(10, 0))

        progress_area = ctk.CTkFrame(body, fg_color="transparent")
        progress_area.grid(row=4, column=0, sticky="nsew")
        progress_area.grid_columnconfigure(0, weight=1)
        self.progress = ctk.CTkProgressBar(progress_area, height=5, progress_color=CYAN, fg_color=EDGE)
        self.progress.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.progress.set(0)
        self.progress_text = self.label(progress_area, "Ready", 12, MUTED, anchor="w", wraplength=650)
        self.progress_text.grid(row=1, column=0, sticky="ew")
        self.details_button = KeyboardButton(progress_area, text="Show details", command=self.toggle_details,
                                           fg_color="transparent", hover_color=PANEL, text_color=MUTED, width=96, anchor="w")
        self.details_button.grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.logbox = ctk.CTkTextbox(progress_area, height=115, fg_color=PANEL, text_color=MUTED,
                                    font=ctk.CTkFont("Consolas", 11), corner_radius=8)
        self.logbox.configure(state="disabled")
        footer = ctk.CTkFrame(body, fg_color="transparent")
        footer.grid(row=5, column=0, sticky="ew", pady=(12, 0))
        self.label(footer, "Changes are applied only when you choose to update.", 11, MUTED).pack(side="left")
        KeyboardButton(footer, text="GitHub releases ↗", width=115, fg_color="transparent", hover_color=PANEL,
                      text_color=CYAN, command=lambda: webbrowser.open(RELEASES_URL)).pack(side="right")
        body.bind("<Configure>", lambda event: self._wrap_text(event.width / body._get_widget_scaling()))
        self._buttons()

    def _fit_window(self, *, on_dpi_change=False):
        scale = self._get_window_scaling()
        work_size = window_work_size(self.winfo_id()) if on_dpi_change else None
        screen_width, screen_height = work_size or (self.winfo_screenwidth(), self.winfo_screenheight())
        max_width = max(1, int(screen_width / scale) - 40)
        max_height = max(1, int(screen_height / scale) - 80)
        min_width, min_height = min(900, max_width), min(600, max_height)
        width = int(self.winfo_width() / scale) if on_dpi_change else 1060
        height = int(self.winfo_height() / scale) if on_dpi_change else 760
        width = min(max_width, max(min_width, width))
        height = min(max_height, max(min_height, height))
        self.minsize(min_width, min_height)
        position = "" if on_dpi_change else "+20+20"
        self.geometry(f"{width}x{height}{position}")

    def _set_scaled_min_max(self):
        super()._set_scaled_min_max()
        if sys.platform == "win32" and self.state() == "normal":
            # Refit after CustomTkinter releases its temporary bounds for the DPI transition.
            self._fit_window(on_dpi_change=True)

    def _wrap_text(self, width):
        self.headline.configure(wraplength=max(180, width - 40))
        self.summary.configure(wraplength=max(180, width - 40))
        self.progress_text.configure(wraplength=max(180, width))
        self.folder_label.configure(wraplength=max(100, width - 220))
        self.installed_value.configure(wraplength=max(100, width / 2 - 52))
        self.available_value.configure(wraplength=max(100, width / 2 - 52))

    def _version_card(self, parent, col, title, value, detail):
        frame = ctk.CTkFrame(parent, fg_color=PANEL, corner_radius=10)
        frame.grid(row=0, column=col, sticky="ew", padx=(0, 8) if col == 0 else (8, 0))
        self.label(frame, title, 10, MUTED, "bold").pack(anchor="w", padx=18, pady=(14, 4))
        label = self.label(frame, value, 18, TEXT if col == 0 else CYAN, "bold", wraplength=240, justify="left")
        label.pack(anchor="w", padx=18)
        sublabel = self.label(frame, detail, 11, MUTED)
        sublabel.pack(anchor="w", padx=18, pady=(4, 14))
        return label, sublabel

    def _folder_text(self):
        return str(self.game) if self.game else "Choose the folder containing eldorado.exe"

    def _buttons(self):
        available = not self.busy
        for button in (self.check_button, self.folder_button):
            button.configure(state="normal" if available else "disabled")
        ready = available and self.game is not None and self.manifest is not None
        program = self._program_offered()
        offered = available and program or ready and self.status and self.status.kind != "current"
        self.update_button.configure(state="normal" if offered else "disabled")
        self.repair_button.configure(state="normal" if ready and not program else "disabled")
        restore = self.status or self.local_status
        self.restore_button.configure(state="normal" if (available or self.operation == "feeds") and self.game and restore and restore.can_restore else "disabled",
                                      text="Undo restore" if restore and restore.undo_restore else "Restore previous update")
        self.later_button.configure(state="normal" if offered else "disabled")

    def _program_offered(self):
        return bool(self.program and self.program.newer() and not self.program_deferred)

    def emit(self, text, fraction=None):
        self.events.put(("progress", (text, fraction)))

    def _run(self, operation, function):
        if self.busy:
            return
        self.busy = True
        self.operation = operation
        self.cancel.clear()
        self._buttons()
        events = self.events
        def work():
            try:
                result = function()
                events.put(("done", (operation, result)))
            except Exception as exc:
                LOG.exception("Operation failed: %s", operation)
                events.put(("error", str(exc)))
        threading.Thread(target=work, name="dxvk-worker", daemon=operation == "feeds").start()

    def _cancel_feeds(self):
        if self.busy and self.operation == "feeds":
            self.cancel.set()
            # Detached network work can finish only into its original queue.
            self.events = queue.Queue()
            self.cancel = threading.Event()
            self.operation = None
            self.busy = False
            self._buttons()
            return True
        return False

    def _poll(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "progress":
                    message, fraction = value
                    self.progress_text.configure(text=message)
                    if fraction is not None:
                        self.progress.set(fraction)
                    self._log(message)
                elif kind in ("local_status", "restore_changed"):
                    self.local_status = value
                    self.status = value
                    if kind == "restore_changed":
                        self._render()
                    if value and value.repair_id:
                        self._log(f"Pre-repair backup: {self.game / '.dxvk-updater' / 'transactions' / value.repair_id / 'before'}")
                elif kind == "game_info":
                    self.game_info = value
                    self._log(value[0] + ("" if value[1] else " — unsupported; approval required before changes"))
                elif kind == "done":
                    self.busy = False
                    operation, result = value
                    if operation in ("local", "feeds") and self.closing:
                        self.destroy()
                        return
                    if operation == "local":
                        self._fetch_feeds(*result)
                        continue
                    if operation == "feeds":
                        engine, manifest, program, error = result
                        if engine and manifest:
                            self._run("check", partial(self._compare, engine, manifest, program))
                            continue
                        operation, result = "check", (manifest, self.local_status, program, error)
                    if operation == "check":
                        self.manifest, self.status, self.program, self.check_error = result
                        self.local_status = self.status
                        self._render()
                    elif operation == "program":
                        try:
                            if self.closing:
                                cancel_prepared(result)
                            else:
                                handoff(result)
                        except Exception as exc:
                            self.events.put(("error", str(exc)))
                            continue
                        self.destroy()
                        return
                    else:
                        self.status = result
                        self.local_status = result
                        if self.status:
                            self._render()
                        else:
                            self.installed_value.configure(text="Restored locally")
                            self.installed_date.configure(text="Check again for published status")
                            self.file_list.configure(text="")
                        if operation in ("restore", "undo_restore"):
                            undone = operation == "undo_restore"
                            self.badge.configure(text="RESTORE UNDONE" if undone else "RESTORE COMPLETE", text_color=GREEN)
                            self.headline.configure(text="Your patch is back" if undone else "Your previous files are back")
                            self.summary.configure(text="The files from before the restore are active again." if undone else
                                                   "The reverted patch stays optional. Undo restore can reverse this action.")
                            self.progress_text.configure(text="Restored from local backup")
                        self.progress.set(1)
                    self._buttons()
                    if self.closing:
                        self.destroy()
                        return
                elif kind == "error":
                    self.busy = False
                    if self.operation == "check":
                        self.manifest = None
                        self.available_value.configure(text="Unavailable")
                        self.available_date.configure(text="Try checking again")
                    # Clear stale update choices after an error; restoration remains available.
                    self.status = self.local_status
                    self.badge.configure(text="ACTION NEEDED", text_color=AMBER)
                    self.headline.configure(text="We couldn’t finish that step")
                    self.summary.configure(text=value[:600])
                    self.file_list.configure(text="")
                    self.progress_text.configure(text="Check the message above, then try again.")
                    self._log(value)
                    self._buttons()
                    if self.closing:
                        self.destroy()
                        return
        except queue.Empty:
            pass
        self.after(60, self._poll)

    def _log(self, message):
        LOG.info(message)
        self.logbox.configure(state="normal")
        self.logbox.insert("end", f"{datetime.now():%H:%M:%S}  {message}\n")
        if int(self.logbox.index("end-1c").split(".")[0]) > 200:
            self.logbox.delete("1.0", "50.0")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def _render(self):
        manifest, status = self.manifest, self.status
        self.available_value.configure(text=manifest.title if manifest else "Unavailable")
        self.available_date.configure(text=f"{manifest.patch_id[:10]} · {manifest.published_at[:10]}" if manifest else "Check again to reconnect")
        self.progress_text.configure(text="Checked just now · GitHub" if manifest else "Patch feed unavailable")
        if status and status.installed:
            self.installed_value.configure(text=status.installed.title)
            self.installed_date.configure(text=f"{status.installed.patch_id[:10]} · {status.installed.published_at[:10]}")
        elif self.game and self.check_error and status is None:
            self.installed_value.configure(text="Not checked")
            self.installed_date.configure(text="Game folder needs attention")
        else:
            self.installed_value.configure(text="Not managed yet" if self.game else "No folder selected")
            self.installed_date.configure(text="Ready for first installation" if self.game else "Select your ElDewrito folder")
        if self._program_offered():
            self.badge.configure(text="PROGRAM UPDATE AVAILABLE", text_color=CYAN)
            self.headline.configure(text=f"Updater {self.program.version} is ready")
            self.summary.configure(text=self.program.summary + "\nUpdate and restart the program first. Patch installation asks separately. Later continues with compatible patches.")
            self.file_list.configure(text=f"{human_size(self.program.size)} download · Game files are preserved")
            self.update_button.configure(text="Update program")
            return
        if not manifest:
            badge, headline, summary = "OFFLINE / ACTION NEEDED", "Could not check the patch", self.check_error or "Check again when GitHub is available. Existing backups can be restored offline."
            names = ()
        elif not status:
            badge, headline, summary = "READY TO CONNECT", "Choose your game folder", "Select the folder containing eldorado.exe to check your installed patch."
            names = ()
        elif status.suppressed and status.kind != "current":
            badge, headline, summary = "PREVIOUS PATCH KEPT", "This patch was restored away", "You chose to restore your previous patch. This revision will not prompt again. You can still install it explicitly, or wait for different published patch contents."
            names = status.changed or FILES
        elif status.kind == "current":
            badge, headline, summary = "UP TO DATE", "You’re ready to play", "You have the latest published patch. Your local shader cache can continue growing normally."
            names = ()
        elif status.kind == "repair":
            badge, headline, summary = "REPAIR AVAILABLE", "Let’s restore your patch files", "Missing files or a changed rendering DLL can be downloaded again. Affected local files will be backed up."
            names = status.repair_files
        else:
            badge = "UPDATE AVAILABLE" if status.installed else "PATCH AVAILABLE"
            headline = "A new patch is ready" if status.installed else "Bring DXVK to ElDewrito"
            summary = (manifest.summary or "A new curated DXVK patch is available.") + "\nAffected local files will be backed up and replaced."
            names = status.changed if status.installed else FILES
            names = tuple(dict.fromkeys((*names, *status.repair_files)))
        self.badge.configure(text=badge, text_color=GREEN if status and status.kind == "current" else CYAN)
        self.headline.configure(text=headline)
        self.summary.configure(text=summary)
        files = [f for f in manifest.files if f.name in names] if manifest else []
        self.file_list.configure(text="  ·  ".join(f.name for f in files) + (f"\n{human_size(sum(f.size for f in files))} download" if files else ""))
        self.update_button.configure(text="Install anyway" if status and status.suppressed else "Install patch" if status and not status.installed else "Repair patch files" if status and status.kind == "repair" else "Update now")

    def choose_folder(self):
        chosen = filedialog.askdirectory(parent=self, title="Select the folder containing eldorado.exe",
                                         initialdir=str(self.game) if self.game else None)
        if not chosen:
            return
        game = Path(chosen)
        if not (game / "eldorado.exe").is_file():
            messagebox.showerror("Not an ElDewrito folder", "Choose the folder that contains eldorado.exe.", parent=self)
            return
        self.game = game.resolve()
        try:
            remember_game(self.game)
        except (OSError, UpdaterError) as exc:
            self._log(f"Could not remember folder: {exc}")
        self.folder_label.configure(text=self._folder_text())
        self.status = None
        self.local_status = None
        self.installed_value.configure(text="Not checked")
        self.installed_date.configure(text="Checking selected folder")
        self.check()

    def check(self):
        if self.busy:
            return
        game = self.game
        self.manifest = None
        self.status = None
        self.local_status = None
        self.program = None
        self.available_value.configure(text="Checking…")
        self.available_date.configure(text="Connecting to GitHub")
        self.progress.set(0)
        def work():
            try:
                if game:
                    engine = Installer(game, None, self.emit)
                    self.events.put(("game_info", game_support(game)))
                    self.events.put(("local_status", engine.check()))
                    return engine, ""
            except (OSError, UpdaterError) as exc:
                self.emit(f"Could not check the game folder: {exc}")
                return None, str(exc)
            return None, ""
        self._run("local", work)

    def _fetch_feeds(self, engine, error):
        cancel, events = self.cancel, self.events
        def work():
            client = FeedClient()
            try:
                program = None
                try:
                    program = fetch_program(client)
                except (OSError, UpdaterError) as exc:
                    events.put(("progress", (f"Program update check unavailable: {exc}", None)))
                if error or cancel.is_set():
                    return engine, None, program, error
                events.put(("progress", ("Checking the latest published patch…", None)))
                try:
                    manifest = client.fetch_manifest()
                except (OSError, UpdaterError) as exc:
                    return engine, None, program, str(exc)
                return engine, manifest, program, ""
            finally:
                client.close()
        self._run("feeds", work)

    @staticmethod
    def _compare(engine, manifest, program):
        try:
            return manifest, engine.check(manifest), program, ""
        except (OSError, UpdaterError) as exc:
            return None, None, program, str(exc)

    def update(self):
        if self._program_offered():
            if messagebox.askyesno("Update the updater program?", f"Download updater {self.program.version}, replace this program's files, and restart? Game files will be preserved. Windows may ask for administrator approval if this program folder requires it.", parent=self):
                release = self.program
                self._run("program", lambda: prepare_update(release, self.emit, self.cancel.is_set))
            return
        self._install(repair=False)

    def repair(self):
        if messagebox.askyesno("Repair the DXVK patch?", "Download all three published patch files again? Your existing config, cache, and DLL will be backed up and replaced.", parent=self):
            self._install(repair=True)

    def _install(self, repair):
        if not self.game or not self.manifest:
            return
        if not self._approve_game():
            return
        game, manifest = self.game, self.manifest
        def work():
            client = FeedClient()
            try:
                engine = Installer(game, client, self.emit)
                engine.install(manifest, repair=repair, cancelled=self.cancel.is_set)
                return engine.check(manifest)
            finally:
                client.close()
        self._run("repair" if repair else "install", work)

    def restore(self):
        if not self.game:
            return
        status = self.status or self.local_status
        if not status or not status.can_restore:
            return
        undo = status.undo_restore
        interrupted = self._cancel_feeds()
        if not messagebox.askyesno("Undo restore?" if undo else "Restore the previous patch?", "Restore the saved file state? Your current affected files will be backed up so this action can be undone. Repairs retain a separate backup.", parent=self):
            if interrupted:
                self.check()
            return
        game, manifest = self.game, self.manifest
        def work():
            engine = Installer(game, None, self.emit)
            try:
                engine.restore(expected=status)
            except StaleRestore:
                refreshed = None
                try:
                    refreshed = engine.check(manifest)
                finally:
                    self.events.put(("restore_changed", refreshed))
                raise
            return engine.check(manifest)
        self._run("undo_restore" if undo else "restore", work)

    def later(self):
        if self._program_offered():
            self.program_deferred = True
            self._render()
            self._buttons()
            return
        self.badge.configure(text="UPDATE POSTPONED", text_color=MUTED)
        self.headline.configure(text="Play on your own schedule")
        self.summary.configure(text="You can update here when you’re ready.")

    def _approve_game(self):
        description, supported = self.game_info
        return supported or messagebox.askyesno("Unsupported game build", description + "\n\nThis patch is tested for stable ElDewrito 0.7 releases. Continue with this unsupported build?", parent=self)

    def toggle_details(self):
        self.details_visible = not self.details_visible
        if self.details_visible:
            self.logbox.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        else:
            self.logbox.grid_remove()
        self.details_button.configure(text="Hide details" if self.details_visible else "Show details")

    def _close(self):
        self._cancel_feeds()
        if self.busy:
            self.closing = True
            self.cancel.set()
            self.progress_text.configure(text="Cancelling downloads and waiting for the current operation to finish safely, then closing…")
            return
        self.destroy()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--game-dir", type=Path)
    parser.add_argument("--program-health")
    args = parser.parse_args()
    directory = settings_directory()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(directory / "updater.log", maxBytes=512_000, backupCount=2, encoding="utf-8")
        logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(message)s")
    except OSError:
        logging.basicConfig(level=logging.INFO)
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")
    app = App(game=args.game_dir)
    if args.program_health:
        def healthy():
            try:
                from .windows import health_event
                health_event(args.program_health, signal=True)
            except Exception:
                app.destroy()
                raise
        app.after(100, healthy)
    app.mainloop()


if __name__ == "__main__":
    main()
