"""Exercise queued UI outcomes without opening a window or making network calls."""
import queue
import threading
import time
from types import SimpleNamespace

import pytest

import dxvk_updater.app as module
from dxvk_updater.app import App
from dxvk_updater.engine import Status
from dxvk_updater.model import UpdaterError
from dxvk_updater.program_update import ProgramRelease


class Widget:
    def __init__(self):
        self.options = {}

    def configure(self, **kwargs):
        self.options.update(kwargs)

    def set(self, value):
        self.value = value


def ui(manifest):
    app = SimpleNamespace(events=queue.Queue(), cancel=threading.Event(), busy=True,
                          game="game", manifest=manifest, status=None, local_status=None, operation="check",
                          program=None, program_deferred=False, check_error="", closing=False)
    for name in ("check_button", "folder_button", "update_button", "repair_button",
                 "restore_button", "later_button", "available_value", "available_date",
                 "installed_value", "installed_date", "badge", "headline", "summary",
                 "file_list", "progress", "progress_text"):
        setattr(app, name, Widget())
    app._buttons = lambda: App._buttons(app)
    app._fetch_feeds = lambda *args: App._fetch_feeds(app, *args)
    app._compare = App._compare
    app._cancel_feeds = lambda: App._cancel_feeds(app)
    app._render = lambda: App._render(app)
    app._program_offered = lambda: App._program_offered(app)
    app._log = lambda text: None
    app._poll = lambda: None
    app.after = lambda *args: None
    return app


def test_failed_check_disables_repair_using_stale_manifest(manifest):
    app = ui(manifest)
    app.events.put(("error", "GitHub is unavailable"))
    App._poll(app)
    assert app.manifest is None
    assert app.repair_button.options["state"] == "disabled"
    assert app.restore_button.options["state"] == "disabled"


def test_offline_restore_clears_stale_installed_details():
    app = ui(None)
    app.operation = "restore"
    app.installed_value.configure(text="old patch ID")
    app.events.put(("done", ("restore", None)))
    App._poll(app)
    assert app.installed_value.options["text"] != "old patch ID"
    assert app.file_list.options["text"] == ""


@pytest.mark.parametrize("undo", [False, True])
def test_offline_restore_reports_the_completed_action(monkeypatch, game, client, manifest, undo):
    engine = module.Installer(game, client, game_guard=lambda root: None)
    engine.install(manifest)
    if undo:
        engine.restore()
    app = ui(None)
    app.game, app.local_status = game, engine.check()
    app.emit = lambda *args: None
    app._run = lambda operation, work: app.events.put(("done", (operation, work())))
    monkeypatch.setattr(module, "Installer", lambda *args: engine)
    confirmations = []
    monkeypatch.setattr(module.messagebox, "askyesno", lambda title, *args, **kwargs: confirmations.append(title) or True)

    App.restore(app)
    App._poll(app)

    assert confirmations == ["Undo restore?" if undo else "Restore the previous patch?"]
    assert app.badge.options["text"] == ("RESTORE UNDONE" if undo else "RESTORE COMPLETE")
    assert app.progress_text.options["text"] == "Restored from local backup"
    assert app.restore_button.options["text"] == ("Restore previous update" if undo else "Undo restore")


def test_damaged_dll_is_offered_as_repair(game, client, manifest):
    from dxvk_updater.engine import Installer
    engine = Installer(game, client, game_guard=lambda root: None)
    engine.install(manifest)
    (game / "d3d9.dll").write_bytes(b"")
    app = ui(manifest)
    app.game, app.busy, app.status = game, False, engine.check(manifest)
    App._render(app)
    App._buttons(app)
    assert app.update_button.options["state"] == "normal"
    assert app.update_button.options["text"] == "Repair patch files"
    assert "d3d9.dll" in app.file_list.options["text"]
    assert "dxvk.conf" not in app.file_list.options["text"]


@pytest.mark.parametrize("scale", [1, 1.5, 2])
def test_window_and_minimum_fit_screen_at_high_dpi(scale):
    app = SimpleNamespace(_get_window_scaling=lambda: scale,
                          winfo_screenwidth=lambda: 1920, winfo_screenheight=lambda: 1080)
    sizes = {}
    app.geometry = lambda value: sizes.update(geometry=value, window=tuple(map(int, value.partition("+")[0].split("x"))))
    app.minsize = lambda w, h: sizes.update(minimum=(w, h))
    App._fit_window(app)
    assert sizes["geometry"].endswith("+20+20")
    assert sizes["minimum"][0] <= sizes["window"][0] < 1920 / scale
    assert sizes["minimum"][1] <= sizes["window"][1] < 1080 / scale


def test_text_wraps_to_narrower_body():
    app = SimpleNamespace(**{name: Widget() for name in
                          ("headline", "summary", "progress_text", "folder_label", "installed_value", "available_value")})
    App._wrap_text(app, 580)
    assert app.headline.options["wraplength"] == 540
    assert app.summary.options["wraplength"] == 540
    assert app.folder_label.options["wraplength"] == 360


def test_live_dpi_change_refits_to_current_monitor(monkeypatch):
    monkeypatch.setattr(module, "window_work_size", lambda hwnd: (1920, 1008) if hwnd == 37 else None)
    sizes = {}
    app = SimpleNamespace(_get_window_scaling=lambda: 1.5, winfo_id=lambda: 37,
                          winfo_width=lambda: 2400, winfo_height=lambda: 1500,
                          geometry=lambda value: sizes.update(geometry=value),
                          minsize=lambda w, h: sizes.update(minimum=(w, h)))
    App._fit_window(app, on_dpi_change=True)
    assert sizes == {"geometry": "1240x592", "minimum": (900, 592)}


def test_offline_known_restore_point_remains_available(manifest):
    from dxvk_updater.engine import Status
    app = ui(None)
    app.busy = False
    app.local_status = Status("offline", manifest, (), (), True, True)
    App._buttons(app)
    assert app.restore_button.options["state"] == "normal"
    assert app.restore_button.options["text"] == "Undo restore"
    assert app.repair_button.options["state"] == "disabled"


def poll_until(app, predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline, "The UI worker did not finish"
        App._poll(app)
        time.sleep(.002)


@pytest.mark.parametrize("action", ["restore", "close"])
def test_blocked_feed_does_not_delay_local_action_or_start_another_request(monkeypatch, game, client, manifest, action):
    app = ui(None)
    app.game, app.busy = game, False
    app._run = lambda op, work: App._run(app, op, work)
    app.emit = lambda *args: None
    engine = module.Installer(game, client, game_guard=lambda path: None)
    engine.install(manifest)
    started, release, closed = threading.Event(), threading.Event(), threading.Event()
    destroyed, patch_calls = [], []
    app.destroy = lambda: destroyed.append(True)
    network = SimpleNamespace(fetch_manifest=lambda: patch_calls.append(True), close=closed.set)
    def slow_program(_):
        started.set()
        assert release.wait(10)
    monkeypatch.setattr(module, "FeedClient", lambda: network)
    monkeypatch.setattr(module, "fetch_program", slow_program)
    monkeypatch.setattr(module, "Installer", lambda *args: engine)
    monkeypatch.setattr(module.messagebox, "askyesno", lambda *args, **kwargs: True)
    App.check(app)
    try:
        poll_until(app, started.is_set)
        assert app.restore_button.options["state"] == "normal"
        if action == "close":
            App._close(app)
            assert destroyed == [True]
        else:
            App.restore(app)
            poll_until(app, lambda: not app.busy)
            assert app.status.undo_restore
            assert app.badge.options["text"] == "RESTORE COMPLETE"
    finally:
        release.set()
        assert closed.wait(5)
    assert not patch_calls
    assert app.events.empty()


def test_stale_restore_refreshes_action_without_reversing_another_window(monkeypatch, game, client, manifest):
    engine = module.Installer(game, client, game_guard=lambda path: None)
    engine.install(manifest)
    app = ui(None)
    app.game, app.busy, app.local_status = game, False, engine.check()
    app.emit = lambda *args: None
    app._run = lambda op, work: App._run(app, op, work)
    monkeypatch.setattr(module, "Installer", lambda *args: engine)
    # Simulate another updater completing Restore during the confirmation.
    monkeypatch.setattr(module.messagebox, "askyesno", lambda *args, **kwargs: engine.restore() or True)
    App.restore(app)
    poll_until(app, lambda: not app.busy)
    assert app.badge.options["text"] == "ACTION NEEDED"
    assert app.restore_button.options["text"] == "Undo restore"
    assert not (game / "d3d9.dll").exists()


def test_program_offer_precedes_patch_and_later_allows_compatible_patch(manifest):
    from dxvk_updater.engine import Status
    from dxvk_updater.program_update import ProgramRelease
    app = ui(manifest)
    app.busy = False
    app.status = Status("install", None, (), (), False)
    app.program = ProgramRelease("1.2.0", "a" * 40, 100, "b" * 64, "2026-11-13T00:00:00+00:00", "Program notes")
    App._render(app)
    App._buttons(app)
    assert app.update_button.options["text"] == "Update program"
    assert app.repair_button.options["state"] == "disabled"
    App.later(app)
    assert app.program_deferred
    assert app.update_button.options["text"] == "Install patch"
    assert app.repair_button.options["state"] == "normal"


def test_close_during_operation_exits_after_safe_completion():
    import threading
    app = ui(None)
    app.cancel, app.progress_text = threading.Event(), Widget()
    destroyed = []
    app.destroy = lambda: destroyed.append(True)
    App._close(app)
    assert app.cancel.is_set() and app.closing
    app.events.put(("done", ("restore", None)))
    App._poll(app)
    assert destroyed == [True]


@pytest.mark.parametrize("closing", [False, True])
def test_prepared_program_handoff_respects_close(monkeypatch, closing):
    app = ui(None)
    app.operation, app.closing = "program", closing
    job, actions = object(), []
    monkeypatch.setattr(module, "handoff", lambda result: actions.append(("handoff", result)))
    monkeypatch.setattr(module, "cancel_prepared", lambda result: actions.append(("cancel", result)))
    app.destroy = lambda: actions.append(("destroy", None))
    app.events.put(("done", ("program", job)))
    App._poll(app)
    assert actions == [("cancel" if closing else "handoff", job), ("destroy", None)]


def run_check(app):
    app.busy = False
    app.emit = lambda text: app.events.put(("progress", (text, None)))
    app._run = lambda operation, work: app.events.put(("done", (operation, work())))
    App.check(app)
    App._poll(app)


@pytest.mark.parametrize("failure", ["construct", "recover", "after_feed"])
def test_game_errors_preserve_program_offer_and_clear_patch_actions(monkeypatch, game, manifest, failure):
    app = ui(manifest)
    app.game = game
    stale = Status("update", manifest, (), (), True)
    app.status = app.local_status = stale
    program = ProgramRelease("1.2.0", "a" * 40, 100, "b" * 64,
                             "2026-11-13T00:00:00+00:00", "Program notes")
    calls = []

    class Engine:
        def __init__(self, *args):
            calls.append("construct")
            if failure == "construct":
                raise PermissionError("Game folder is read-only")

        def check(self, available=None):
            calls.append("recover" if available is None else "after_feed")
            if failure == ("recover" if available is None else "after_feed"):
                raise UpdaterError("Recovery journal is damaged")
            return Status("offline", manifest, (), (), True)

    def fetch_patch():
        calls.append("patch")
        return manifest

    def fetch_program(client):
        calls.append("program")
        return program

    client = SimpleNamespace(fetch_manifest=fetch_patch, close=lambda: calls.append("close"))
    monkeypatch.setattr(module, "Installer", Engine)
    monkeypatch.setattr(module, "FeedClient", lambda: client)
    monkeypatch.setattr(module, "fetch_program", fetch_program)
    monkeypatch.setattr(module, "game_support", lambda game: ("supported", True))
    run_check(app)
    assert calls == ({
        "construct": ["construct", "program", "close"],
        "recover": ["construct", "recover", "program", "close"],
        "after_feed": ["construct", "recover", "program", "patch", "close", "after_feed"],
    }[failure])
    assert app.program == program
    assert app.manifest is app.status is app.local_status is None
    assert app.check_error
    assert app.installed_value.options["text"] == "Not checked"
    assert app.update_button.options["state"] == "normal"
    assert app.update_button.options["text"] == "Update program"
    assert app.repair_button.options["state"] == app.restore_button.options["state"] == "disabled"
    App.later(app)
    assert app.update_button.options["state"] == "disabled"
    assert app.summary.options["text"] == app.check_error


@pytest.mark.parametrize("failed_feed", ["program", "patch"])
def test_feed_errors_keep_independent_results(monkeypatch, game, manifest, failed_feed):
    app = ui(manifest)
    app.game = game
    local = Status("offline", manifest, (), (), True)
    updated = Status("update", manifest, ("dxvk.conf",), (), True)
    program = ProgramRelease("1.2.0", "a" * 40, 100, "b" * 64,
                             "2026-11-13T00:00:00+00:00", "Program notes")
    calls = []

    def check(available=None):
        calls.append("local" if available is None else "compare")
        return local if available is None else updated

    def fetch_patch():
        calls.append("patch")
        if failed_feed == "patch":
            raise UpdaterError("Patch feed unavailable")
        return manifest

    def fetch_program(client):
        calls.append("program")
        if failed_feed == "program":
            raise UpdaterError("Program feed unavailable")
        return program

    client = SimpleNamespace(fetch_manifest=fetch_patch, close=lambda: calls.append("close"))
    monkeypatch.setattr(module, "Installer", lambda *args: SimpleNamespace(check=check))
    monkeypatch.setattr(module, "FeedClient", lambda: client)
    monkeypatch.setattr(module, "fetch_program", fetch_program)
    monkeypatch.setattr(module, "game_support", lambda game: ("supported", True))
    run_check(app)
    assert calls == ["local", "program", "patch", "close", *(["compare"] if failed_feed == "program" else [])]
    if failed_feed == "program":
        assert app.program is None
        assert app.manifest == manifest and app.status == updated
        assert app.repair_button.options["state"] == "normal"
    else:
        assert app.program == program
        assert app.manifest is None and app.status == local
        App.later(app)
        assert app.repair_button.options["state"] == "disabled"
        assert app.later_button.options["state"] == "disabled"
        assert app.progress_text.options["text"] == "Patch feed unavailable"
    assert app.restore_button.options["state"] == "normal"
