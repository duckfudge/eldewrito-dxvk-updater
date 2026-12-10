"""A journaled installer with the installed state as its commit marker."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path

from .model import FILES, Manifest, UpdaterError, read_json, sha256_file
from .storage import (ID_PATTERN, Store, atomic_copy, atomic_json, ensure_game_closed,
                      safe_regular, validate_backup, validate_state)


class StaleRestore(UpdaterError):
    """The restore point changed after the player viewed it."""


@dataclass(frozen=True)
class Status:
    kind: str
    installed: Manifest | None
    changed: tuple[str, ...]
    repair_files: tuple[str, ...]
    can_restore: bool
    undo_restore: bool = False
    suppressed: bool = False
    repair_id: str | None = None
    restore_id: str | None = None


class Installer:
    def __init__(self, game: Path, client, emit=lambda message, fraction=None: None,
                 game_guard=ensure_game_closed):
        self.store = Store(game)
        self.client = client
        self.emit = emit
        self.game_guard = game_guard

    def _read_record(self, transaction):
        folder = self.store.tx_path(transaction)
        record_path = folder / "record.json"
        safe_regular(record_path, missing=False)
        record = read_json(record_path.read_bytes())
        if set(record) != {"schema_version", "id", "before_state", "desired_state", "entries"} or type(record["schema_version"]) is not int or record["schema_version"] not in (1, 2) or record["id"] != transaction:
            raise UpdaterError("The recovery journal is damaged.")
        validate_state(record["before_state"])
        desired = validate_state(record["desired_state"])
        if desired is None or desired["transaction_id"] != transaction:
            raise UpdaterError("The recovery commit marker is damaged.")
        entries = record["entries"]
        if not isinstance(entries, list) or not 1 <= len(entries) <= len(FILES):
            raise UpdaterError("Invalid recovery file list.")
        names = []
        for entry in entries:
            validate_backup(entry, folder / "before")
            names.append(entry["name"])
        if len(names) != len(set(names)):
            raise UpdaterError("Duplicate recovery file.")
        return record

    def _rollback(self, record):
        self.game_guard(self.store.root)
        folder = self.store.tx_path(record["id"]) / "before"
        # Verify every backup before restoring any file.
        for entry in record["entries"]:
            validate_backup(entry, folder)
        for entry in record["entries"]:
            target = self.store.game_file(entry["name"])
            if entry["existed"]:
                if target.exists() and target.stat().st_size == entry["size"] and sha256_file(target) == entry["sha256"]:
                    continue
                atomic_copy(folder / entry["name"], target, temp_dir=folder)
            else:
                target.unlink(missing_ok=True)
        self.store.save_state(record["before_state"])
        self.store.journal_path.unlink()
        self._discard_unstarted(record["id"])

    def _discard_unstarted(self, transaction):
        # Never discard backups while a journal may still need them for recovery.
        if self.store.journal_path.exists():
            return
        try:
            self.store.remove_transaction(transaction)
        except (OSError, UpdaterError):
            pass

    def _recover(self):
        safe_regular(self.store.journal_path)
        current = self.store.state()
        if self.store.journal_path.exists():
            pointer = read_json(self.store.journal_path.read_bytes())
            if set(pointer) != {"transaction_id"}:
                raise UpdaterError("The recovery pointer is damaged.")
            transaction = pointer["transaction_id"]
            # A matching commit marker is sufficient even if an old backup was damaged.
            if current and current["transaction_id"] == transaction:
                self.store.journal_path.unlink()
                self.emit("Finished cleanup for the completed update.")
            else:
                record = self._read_record(transaction)
                self.emit("Recovering the interrupted update…")
                self._rollback(record)
                current = self.store.state()
                self.emit("Your previous patch has been restored.")
        if current is None and any(
            (self.store.tx_path(entry.name) / "record.json").exists()
            for entry in self.store.transactions.iterdir() if ID_PATTERN.fullmatch(entry.name)
        ):
            raise UpdaterError("Installed patch state is missing but backup records remain. "
                               "Keep .dxvk-updater intact. Recover installed.json from a matching "
                               "backup or recover the original files from the transaction backups.")
        self.store.cleanup(self._retained(current))
        self._migrate(current)

    @staticmethod
    def _retained(state):
        return {state.get(key) for key in ("transaction_id", "restore_id", "repair_id")} - {None} if state else set()

    def _migrate(self, state):
        if state and state["schema_version"] == 1:
            backup = self.store.meta / "installed-1.0-backup.json"
            if not backup.exists():
                atomic_copy(self.store.state_path, backup)
            self.store.save_state(dict(state, schema_version=2, restore_id=state["transaction_id"],
                                       repair_id=None, undo_restore=False, suppressed_patch=None))

    def recover(self):
        with self.store.lock():
            self._recover()

    def _status(self, available: Manifest | None, *, adopt=False):
        state = self.store.state()
        if adopt and state and available and state["suppressed_patch"] and state["suppressed_patch"] != available.patch_id:
            state = dict(state, suppressed_patch=None)
            self.store.save_state(state)
        installed = Manifest.parse(state["manifest"]) if state and state["manifest"] else None
        repair_files = tuple(name for name in FILES if not self.store.game_file(name).exists())
        can_restore = bool(state and state["restore_id"])
        extra = (bool(state and state["undo_restore"]),
                 bool(state and available and state["suppressed_patch"] == available.patch_id),
                 state["repair_id"] if state else None, state["restore_id"] if state else None)
        if available is None:
            return Status("offline", installed, (), repair_files, can_restore, *extra)
        if installed is None:
            matching = not repair_files and all(sha256_file(self.store.game_file(f.name)) == f.sha256 for f in available.files)
            if matching and adopt:
                adopted = dict(state) if state else self._state(None, None)
                adopted["manifest"] = available.to_dict()
                self.store.save_state(adopted)
                return Status("current", available, (), (), can_restore, *extra)
            return Status("adopt" if matching else "install", None, FILES, repair_files, can_restore, *extra)
        old_hashes = {file.name: file.sha256 for file in installed.files}
        if "d3d9.dll" not in repair_files and sha256_file(self.store.game_file("d3d9.dll")) != old_hashes["d3d9.dll"]:
            repair_files = tuple(name for name in FILES if name == "d3d9.dll" or name in repair_files)
        changed = tuple(f.name for f in available.files if old_hashes[f.name] != f.sha256)
        if changed:
            kind = "update"
        elif repair_files:
            kind = "repair"
        else:
            kind = "current"
        return Status(kind, installed, changed, repair_files, can_restore, *extra)

    def check(self, available: Manifest | None = None):
        with self.store.lock():
            self._recover()
            return self._status(available, adopt=True)

    @staticmethod
    def _state(manifest, transaction):
        return {"schema_version": 2, "manifest": manifest, "transaction_id": transaction,
                "restore_id": transaction, "repair_id": None,
                "undo_restore": False, "suppressed_patch": None}

    def _prepare(self, names, desired_manifest):
        transaction = uuid.uuid4().hex
        folder = self.store.tx_path(transaction)
        folder.mkdir()
        try:
            (folder / "before").mkdir()
            record = {"schema_version": 2, "id": transaction, "before_state": self.store.state(),
                      "desired_state": self._state(desired_manifest, transaction), "entries": []}
            for name in names:
                source = self.store.game_file(name)
                existed = source.exists()
                entry = {"name": name, "existed": existed, "size": None, "sha256": None}
                if existed:
                    # Local shader caches can grow beyond the upstream download limit.
                    backup = folder / "before" / name
                    atomic_copy(source, backup)
                    entry.update(size=backup.stat().st_size, sha256=sha256_file(backup))
                record["entries"].append(entry)
        except Exception:
            self._discard_unstarted(transaction)
            raise
        return folder, record

    def _commit(self, folder, record, actions):
        try:
            self.game_guard(self.store.root)
            # Recheck files against their backups before the first write.
            for entry in record["entries"]:
                current = self.store.game_file(entry["name"])
                if current.exists() != entry["existed"] or entry["existed"] and sha256_file(current) != entry["sha256"]:
                    raise UpdaterError("A patch file changed while preparing the update. Close the game and try again.")
            atomic_json(folder / "record.json", record)
            atomic_json(self.store.journal_path, {"transaction_id": record["id"]})
        except Exception:
            self._discard_unstarted(record["id"])
            raise
        try:
            for i, (name, source) in enumerate(actions):
                self.game_guard(self.store.root)
                self.emit(f"Installing {name}…", 0.8 + 0.18 * i / len(actions))
                target = self.store.game_file(name)
                if source is None:
                    target.unlink(missing_ok=True)
                else:
                    atomic_copy(source, target, temp_dir=folder / "before")
            self.store.save_state(record["desired_state"])
        except Exception as exc:
            try:
                self._rollback(record)
            except Exception as recovery:
                raise UpdaterError("Update interrupted. Close the game and reopen the updater to finish recovery. "
                                   "Keep the .dxvk-updater folder intact.") from recovery
            raise UpdaterError(f"Update failed; your previous files were restored. {exc}") from exc
        # The new state is now committed; a cleanup failure is recovered next launch.
        try:
            self.store.journal_path.unlink()
            self.store.cleanup(self._retained(record["desired_state"]))
        except OSError:
            pass
        self.emit("Patch installed successfully.", 1.0)

    def install(self, manifest: Manifest, *, repair=False, cancelled=lambda: False):
        with self.store.lock():
            self._recover()
            self.game_guard(self.store.root)
            status = self._status(manifest)
            if status.kind == "adopt" and not repair:
                self._status(manifest, adopt=True)
                return
            names = FILES if repair or status.installed is None else tuple(name for name in FILES if name in status.changed or name in status.repair_files)
            if not names:
                self.emit("Your patch is already up to date.", 1.0)
                return
            # Stage before backup so a network failure never starts an installation.
            staging_id = uuid.uuid4().hex
            staging = self.store.tx_path(staging_id)
            staging.mkdir()
            (staging / "stage").mkdir()
            try:
                files = [f for f in manifest.files if f.name in names]
                total, downloaded = sum(f.size for f in files), 0
                def progress(count):
                    nonlocal downloaded
                    downloaded += count
                    self.emit("Downloading patch files…", downloaded / total * 0.7)
                for file in files:
                    self.emit(f"Downloading {file.name}…")
                    self.client.download(manifest, file, staging / "stage" / file.name, progress, cancelled)
                if cancelled():
                    raise UpdaterError("Download cancelled. Your installed files were not changed.")
                self.game_guard(self.store.root)
                self.emit("Backing up affected files…", 0.75)
                folder, record = self._prepare(names, manifest.to_dict())
                before = record["before_state"]
                if before:
                    record["desired_state"]["repair_id"] = before["repair_id"]
                if repair:
                    record["desired_state"]["repair_id"] = record["id"]
                if status.installed and status.installed.patch_id == manifest.patch_id:
                    record["desired_state"].update(restore_id=before["restore_id"], repair_id=record["id"],
                                                   undo_restore=before["undo_restore"],
                                                   suppressed_patch=before["suppressed_patch"])
                self._commit(folder, record, [(name, staging / "stage" / name) for name in names])
                if record["desired_state"]["repair_id"] == record["id"]:
                    self.emit(f"Pre-repair backup retained at {folder / 'before'}")
            finally:
                # On recovery failure, the separate backup transaction remains intact.
                try:
                    self.store.remove_transaction(staging_id)
                except (OSError, UpdaterError):
                    pass

    def restore(self, expected: Status | None = None):
        with self.store.lock():
            self._recover()
            self.game_guard(self.store.root)
            current = self.store.state()
            if expected is not None and (
                not current or not expected.can_restore or expected.restore_id != current["restore_id"]
                or expected.undo_restore != current["undo_restore"]
            ):
                raise StaleRestore("The restore point changed. Review the current patch and confirm again.")
            if not current or not current["restore_id"]:
                raise UpdaterError("There is no previous update to restore for this game folder.")
            previous = self._read_record(current["restore_id"])
            previous_folder = self.store.tx_path(previous["id"]) / "before"
            old_state = previous["before_state"]
            old_manifest = old_state["manifest"] if old_state else None
            names = [entry["name"] for entry in previous["entries"]]
            folder, record = self._prepare(names, old_manifest)
            record["desired_state"].update(repair_id=current["repair_id"],
                                           undo_restore=not current["undo_restore"],
                                           suppressed_patch=(None if current["undo_restore"] else
                                                             current["manifest"]["patch_id"] if current["manifest"] else None))
            actions = [(entry["name"], previous_folder / entry["name"] if entry["existed"] else None)
                       for entry in previous["entries"]]
            self._commit(folder, record, actions)
            self.emit("Previous patch restored.", 1.0)
