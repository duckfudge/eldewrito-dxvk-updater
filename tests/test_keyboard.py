"""Drive the mapped patch window using Tk's keyboard events and real worker threads."""
import os
from pathlib import Path
import sys
import time
import tkinter as tk

import pytest

import dxvk_updater.app as ui


@pytest.mark.skipif(sys.platform.startswith("linux") and not os.environ.get("DISPLAY"),
                    reason="Mapped Tk test needs a display or xvfb-run")
def test_keyboard_install_and_restore(game, client, manifest, payloads, monkeypatch):
    if sys.platform == "win32":
        for name, version in (("TCL", tk.TclVersion), ("TK", tk.TkVersion)):
            path = Path(sys.base_prefix) / "tcl" / f"{name.lower()}{version}"
            if path.is_dir() and f"{name}_LIBRARY" not in os.environ:
                monkeypatch.setenv(f"{name}_LIBRARY", str(path))
    client.fetch_manifest = lambda: manifest
    client.close = lambda: None
    monkeypatch.setattr(ui, "FeedClient", lambda: client)
    monkeypatch.setattr(ui, "fetch_program", lambda client: None)
    monkeypatch.setattr(ui, "game_support", lambda folder: ("ElDewrito 0.7", True))
    confirmations = []
    monkeypatch.setattr(ui.messagebox, "askyesno",
                        lambda title, *args, **kwargs: confirmations.append(title) or True)
    (game / "dxvk.conf").write_bytes(b"player configuration")
    app = ui.App(game=game)

    def wait_for(condition):
        deadline = time.monotonic() + 10
        while not condition():
            assert time.monotonic() < deadline, app.progress_text.cget("text")
            ui.ctk.CTk.update(app)
            time.sleep(.01)

    def press(key):
        app.focus_get().event_generate(f"<KeyPress-{key}>")
        ui.ctk.CTk.update(app)

    def tab_to(button):
        seen = set()
        while app.focus_get() != button:
            focus = app.focus_get()
            assert focus not in seen, f"Tab skipped {button.cget('text')}"
            seen.add(focus)
            press("Tab")
            if isinstance(app.focus_get(), ui.KeyboardButton):
                assert app.focus_get().cget("state") != "disabled"
        assert button.cget("border_color") == ui.TEXT and button.cget("border_width") == 2

    try:
        wait_for(lambda: app.status and app.status.kind == "install" and not app.busy)
        assert app.winfo_viewable()
        app.focus_force()
        ui.ctk.CTk.update(app)
        for button in (app.check_button, app.repair_button, app.folder_button, app.later_button, app.update_button):
            tab_to(button)
        assert app.folder_button.cget("border_color") == ui.EDGE
        press("Return")
        wait_for(lambda: app.status.kind == "current" and not app.busy)
        assert all((game / name).read_bytes() == data for name, data in payloads.items())
        assert app.focus_get() == app.update_button and app.update_button.cget("state") == "disabled"
        press("space")
        assert not app.busy
        tab_to(app.restore_button)
        press("space")
        wait_for(lambda: app.status.undo_restore and not app.busy)
        assert confirmations == ["Restore the previous patch?"]
        assert (game / "dxvk.conf").read_bytes() == b"player configuration"
        assert not (game / "d3d9.dll").exists()
        assert app.restore_button.cget("text") == "Undo restore"
    finally:
        app.destroy()
