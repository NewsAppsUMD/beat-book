"""
store.py
--------
Persistent metadata index for generated beat books.

A single JSON file (``output/library.json``) holds one record per beat book.
It is the source of truth for the sidebar list and status dots; the heavy,
in-flight generation state lives in memory in ``jobs/worker.py`` only while a job runs.

Design notes:
- Single-user / local scale, so a flat JSON list guarded by a per-library
  ``threading.Lock`` is plenty — no database needed.
- The file is the source of truth. Every mutation does a full
  load-modify-write **inside the lock** and writes atomically (tmp + os.replace)
  so a crash mid-write can't leave a torn index.
- Stems must be unique because output files live at ``output/<stem>.*``.
  Uniqueness is resolved *inside* ``create_book`` (under the lock) so two
  concurrent creates can't reserve the same stem.

Status lifecycle: ``queued`` -> ``generating`` -> ``ready`` | ``failed``.
An update to a ready book moves it ``ready`` -> ``updating`` -> ``ready``; the
book stays readable throughout because its files are replaced only at the end.

Versions: before an update replaces a book's files, ``snapshot_version`` copies
them to ``output/versions/<stem>/v<n>/``. The record's ``version`` is the
number of the files now in ``output/`` (1 for a book that was never updated),
and ``versions`` lists the earlier snapshots.

Organizing: a book may carry ``folder_id`` (a folder in ``folders.json``,
one level, chosen by the reporter) and ``source_group`` (books built from the
same stories; see source_groups.py). Neither moves any file: everything stays
flat under ``output/``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Iterable, Optional

from beatbook.library import source_groups
from beatbook.paths import data_dir

OUTPUT_DIR = data_dir() / "output"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
LIBRARY_PATH = OUTPUT_DIR / "library.json"

VALID_STATUSES = {"queued", "generating", "updating", "ready", "failed"}

# Every file a book keeps under output/<stem><suffix>. app._BOOK_FILES maps
# the reader's file names onto these; a test keeps the two in step.
FILE_SUFFIXES = (".md", ".draft.md", ".untrimmed.md", ".json", "_sources.json", ".manifest.json")


MAX_FOLDER_NAME = 60


class FolderError(ValueError):
    """A folder name that can't be used; the message is for the reporter."""


def _load_json(path: Path, kind: type):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return kind()
    return data if isinstance(data, kind) else kind()


def _save_json(path: Path, data) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _now() -> float:
    return time.time()


def _slugify_stem(desired: str) -> str:
    """Normalize a desired stem to lowercase snake_case (defensive — the agent's
    ``_derive_filename`` already produces this shape)."""
    s = re.sub(r"[^a-z0-9]+", "_", (desired or "").lower()).strip("_")
    return s or "beat_book"


def _clean_folder_name(name: object, taken: Iterable[str]) -> str:
    clean = re.sub(r"\s+", " ", "".join(c for c in str(name or "") if ord(c) >= 32)).strip()
    if not clean:
        raise FolderError("A folder needs a name.")
    if len(clean) > MAX_FOLDER_NAME:
        raise FolderError(f"A folder name can be at most {MAX_FOLDER_NAME} characters.")
    if clean.lower() in {t.lower() for t in taken}:
        raise FolderError(f"There is already a folder named “{clean}”.")
    return clean


class Workspace:
    """One library: its books' files, index, folders and sandboxes.

    The app normally has a single one, ``DEFAULT``, in ``output/``. A hosted
    demo gives each visitor their own (see ``workspace``). Whoever handles a
    request or a job is handed its workspace and uses nothing else, so one
    visitor's work cannot reach another's."""

    def __init__(self, root: Optional[Path] = None, id: str = ""):
        self.id = id
        self._root = root
        self._lock = threading.Lock()

    # The default workspace follows OUTPUT_DIR and LIBRARY_PATH, which tests
    # and evaluations point elsewhere.
    @property
    def output_dir(self) -> Path:
        return OUTPUT_DIR if self._root is None else self._root

    @property
    def library_path(self) -> Path:
        return LIBRARY_PATH if self._root is None else self._root / "library.json"

    @property
    def sandbox_root(self) -> Path:
        """Working files of the research and update steps, by book id."""
        return self.output_dir / "sandboxes"

    def _folders_path(self) -> Path:
        # Beside the library, wherever a test has pointed it.
        return self.library_path.with_name("folders.json")

    def _groups_path(self) -> Path:
        return self.library_path.with_name("source_groups.json")

    def _load(self) -> list[dict]:
        """Load the index, tolerating a missing / empty / corrupt file."""
        if not self.library_path.exists():
            return []
        try:
            raw = self.library_path.read_text(encoding="utf-8")
        except OSError:
            return []
        if not raw.strip():
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            # Never crash the whole app over a corrupt index.
            print("[store] WARNING: library.json is unreadable; ignoring it.", flush=True)
            return []
        return data if isinstance(data, list) else []

    def _save(self, records: list[dict]) -> None:
        """Atomically replace the index file (tmp write + os.replace)."""
        tmp = self.library_path.with_name(self.library_path.name + ".tmp")
        tmp.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.library_path)

    def _unique_stem_locked(self, records: list[dict], desired: str) -> str:
        """Return a stem used by no record and present on no disk file. Lock held."""
        base = _slugify_stem(desired)
        existing = {r.get("stem") for r in records}

        def free(stem: str) -> bool:
            if stem in existing:
                return False
            # Belt-and-suspenders: don't reuse a stem with orphaned files on disk.
            if (self.output_dir / f"{stem}.json").exists() or (self.output_dir / f"{stem}.md").exists():
                return False
            return True

        if free(base):
            return base
        i = 2
        while True:
            candidate = f"{base}-{i}"
            if free(candidate):
                return candidate
            i += 1

    def list_books(self) -> list[dict]:
        """All books, newest first."""
        with self._lock:
            records = self._load()
        return sorted(records, key=lambda r: r.get("created_at", 0), reverse=True)

    def get_book(self, book_id: str) -> Optional[dict]:
        with self._lock:
            for r in self._load():
                if r.get("id") == book_id:
                    return dict(r)
        return None

    def create_book(
        self,
        *,
        title: str,
        desired_stem: str,
        num_stories: int,
        num_topics: int,
        selected_topics: list[str],
        style: str = "narrative",
        custom_instructions: str = "",
        source_keys: Optional[Iterable[str]] = None,
        folder_id: Optional[str] = None,
    ) -> dict:
        """Create a ``queued`` book record with a unique stem. Returns the record
        (with its generated ``id`` and resolved ``stem``)."""
        with self._lock:
            records = self._load()
            stem = self._unique_stem_locked(records, desired_stem)
            now = _now()
            rec = {
                "id": uuid.uuid4().hex[:8],
                "title": title,
                "stem": stem,
                "style": style,
                "status": "queued",
                "created_at": now,
                "updated_at": now,
                "error": "",
                "num_stories": num_stories,
                "num_topics": num_topics,
                "selected_topics": selected_topics,
                "opened_at": None,
            }
            if custom_instructions:
                # Kept with the book so a later update follows them too.
                rec["custom_instructions"] = custom_instructions
            if source_keys:
                rec["source_group"] = self._group_for_locked(list(source_keys))
            folders = {f["id"] for f in _load_json(self._folders_path(), list)}
            if folder_id in folders:
                rec["folder_id"] = folder_id
            elif folder_id is None and rec.get("source_group"):
                # Earlier builds of these stories all sit in one folder: join them.
                homes = {r.get("folder_id") for r in records if r.get("source_group") == rec["source_group"]}
                if len(homes) == 1 and (home := homes.pop()) in folders:
                    rec["folder_id"] = home
            records.append(rec)
            self._save(records)
            return dict(rec)

    def update_book(self, book_id: str, **fields) -> Optional[dict]:
        """Apply ``fields`` to a book, bump ``updated_at``, persist. Returns the
        updated record, or None if no such book."""
        with self._lock:
            records = self._load()
            for r in records:
                if r.get("id") == book_id:
                    r.update(fields)
                    r["updated_at"] = _now()
                    self._save(records)
                    return dict(r)
        return None

    def delete_book(self, book_id: str) -> Optional[dict]:
        """Remove a book from the index and return the removed record (so the
        caller can clean up its output files — do that *outside* the lock)."""
        with self._lock:
            records = self._load()
            for i, r in enumerate(records):
                if r.get("id") == book_id:
                    removed = records.pop(i)
                    self._save(records)
                    return dict(removed)
        return None

    def mark_opened(self, book_id: str) -> Optional[dict]:
        """Record that the reader opened this book (clears the 'unread' dot)."""
        return self.update_book(book_id, opened_at=_now())

    def reconcile_on_startup(self) -> int:
        """Mark any book left ``queued``/``generating`` (from a prior crash/restart)
        as ``failed`` — its in-memory job state is gone and can't resume. A book
        left ``updating`` goes back to ``ready``: its files are replaced only at
        the end of an update, so the version in ``output/`` is still the last good
        one. Returns the number of records changed."""
        with self._lock:
            records = self._load()
            n = 0
            for r in records:
                if r.get("status") in ("queued", "generating"):
                    r["status"] = "failed"
                    r["error"] = "interrupted by server restart"
                    r["updated_at"] = _now()
                    n += 1
                elif r.get("status") == "updating":
                    r["status"] = "ready"
                    r["update_error"] = "The update was interrupted by a server restart; the book is unchanged."
                    r["updated_at"] = _now()
                    n += 1
            if n:
                self._save(records)
        return n

    def adopt_orphan_files(self) -> int:
        """Discover finished ``.md`` beat books in ``output/`` that have no
        library.json record and create ``ready`` entries for them. Ignores
        ``.draft.md`` files (intermediate artifacts). Returns the count of
        newly adopted books."""
        with self._lock:
            records = self._load()
            known_stems = {r.get("stem") for r in records}
            adopted = 0
            for md in sorted(self.output_dir.glob("*.md")):
                if md.name.endswith((".draft.md", ".untrimmed.md")):
                    continue
                stem = md.stem
                if stem in known_stems:
                    continue
                title = stem.replace("_", " ").replace("-", " ").title()
                stat = md.stat()
                rec = {
                    "id": uuid.uuid4().hex[:8],
                    "title": title,
                    "stem": stem,
                    "status": "ready",
                    "created_at": stat.st_mtime,
                    "updated_at": stat.st_mtime,
                    "error": "",
                    "num_stories": 0,
                    "num_topics": 0,
                    "selected_topics": [],
                    "opened_at": None,
                }
                records.append(rec)
                known_stems.add(stem)
                adopted += 1
            if adopted:
                self._save(records)
        return adopted

    # ── Versions ─────────────────────────────────────────────────────────────────

    def version_dir(self, stem: str, n: int) -> Path:
        """Where version ``n`` of a book's files is kept."""
        return self.output_dir / "versions" / stem / f"v{n}"

    def snapshot_version(self, book_id: str) -> Optional[int]:
        """Copy the book's current files to ``output/versions/<stem>/v<n>/``, where
        n is the record's ``version`` (1 if it was never updated), and list the
        snapshot in the record's ``versions``. Returns n, or None if there is no
        such book. Call it just before replacing the files."""
        rec = self.get_book(book_id)
        if rec is None:
            return None
        stem = rec["stem"]
        n = int(rec.get("version") or 1)
        dest = self.version_dir(stem, n)
        dest.mkdir(parents=True, exist_ok=True)
        for suffix in FILE_SUFFIXES:
            src = self.output_dir / f"{stem}{suffix}"
            if src.is_file():
                shutil.copy2(src, dest / f"{stem}{suffix}")
        # What made the files being saved: the previous update, or the build.
        made_by = (rec.get("last_update") or {}).get("kind") or "initial"
        entry = {"n": n, "kind": made_by, "saved_at": _now()}
        versions = [v for v in (rec.get("versions") or []) if v.get("n") != n] + [entry]
        self.update_book(book_id, versions=sorted(versions, key=lambda v: v["n"]))
        return n

    def forget_version(self, book_id: str, n: int) -> None:
        """Undo ``snapshot_version`` for an update that then failed to save: the
        files in ``output/`` are still version n, so the copy is not an earlier
        version of anything."""
        rec = self.get_book(book_id)
        if rec is None:
            return
        self.update_book(book_id, versions=[v for v in (rec.get("versions") or []) if v.get("n") != n])
        shutil.rmtree(self.version_dir(rec["stem"], n), ignore_errors=True)

    def delete_versions(self, stem: str) -> None:
        """Remove every saved version of a book (when the book is deleted)."""
        if stem:
            shutil.rmtree(self.output_dir / "versions" / stem, ignore_errors=True)

    # ── Folders ──────────────────────────────────────────────────────────────────

    def list_folders(self) -> list[dict]:
        """All folders, by name."""
        with self._lock:
            folders = _load_json(self._folders_path(), list)
        return sorted(folders, key=lambda f: f.get("name", "").lower())

    def create_folder(self, name: str) -> dict:
        with self._lock:
            folders = _load_json(self._folders_path(), list)
            folder = {"id": uuid.uuid4().hex[:8], "name": _clean_folder_name(name, (f["name"] for f in folders)),
                      "created_at": _now()}
            folders.append(folder)
            _save_json(self._folders_path(), folders)
            return dict(folder)

    def rename_folder(self, folder_id: str, name: str) -> Optional[dict]:
        with self._lock:
            folders = _load_json(self._folders_path(), list)
            for f in folders:
                if f.get("id") == folder_id:
                    f["name"] = _clean_folder_name(name, (o["name"] for o in folders if o is not f))
                    _save_json(self._folders_path(), folders)
                    return dict(f)
        return None

    def delete_folder(self, folder_id: str) -> Optional[int]:
        """Remove a folder. Its books are kept and go back to unfiled. Returns
        how many books that was, or None if there is no such folder."""
        with self._lock:
            folders = _load_json(self._folders_path(), list)
            kept = [f for f in folders if f.get("id") != folder_id]
            if len(kept) == len(folders):
                return None
            records = self._load()
            moved = 0
            for r in records:
                if r.get("folder_id") == folder_id:
                    r.pop("folder_id")
                    moved += 1
            if moved:
                self._save(records)
            _save_json(self._folders_path(), kept)
            return moved

    def move_book(self, book_id: str, folder_id: Optional[str]) -> Optional[dict]:
        """File a book in a folder, or unfile it with None. Does not bump
        ``updated_at``: the book itself has not changed. Raises FolderError for
        a folder that does not exist."""
        with self._lock:
            if folder_id is not None and folder_id not in {f["id"] for f in _load_json(self._folders_path(), list)}:
                raise FolderError("That folder no longer exists.")
            records = self._load()
            for r in records:
                if r.get("id") == book_id:
                    if folder_id is None:
                        r.pop("folder_id", None)
                    else:
                        r["folder_id"] = folder_id
                    self._save(records)
                    return dict(r)
        return None

    # ── Books built from the same stories ────────────────────────────────────────

    def _group_for_locked(self, keys: list[str]) -> str:
        """The source group for a book with these story keys: an existing one
        that matches, or a new one founded on them. Lock held."""
        groups = _load_json(self._groups_path(), dict)
        gid = source_groups.closest_group(keys, groups)
        if gid is None:
            gid = uuid.uuid4().hex[:8]
            groups[gid] = sorted(set(keys))
            _save_json(self._groups_path(), groups)
        return gid

    def backfill_source_groups(self) -> int:
        """Give a group to each finished book that has none, from the stories in
        its ``_sources.json``, oldest book first so the earliest build founds the
        group. Also records the writing model from the build record, which the
        library shows beside each build. Returns the number of records changed."""
        with self._lock:
            records = self._load()
            changed = 0
            for r in sorted(records, key=lambda r: r.get("created_at", 0)):
                stem = r.get("stem") or ""
                touched = False
                if not r.get("source_group"):
                    sources = _load_json(self.output_dir / f"{stem}_sources.json", list)
                    if not sources:
                        wrapped = _load_json(self.output_dir / f"{stem}_sources.json", dict)
                        sources = wrapped.get("articles") or wrapped.get("sources") or []
                    keys = source_groups.fingerprint(sources)
                    if keys:
                        r["source_group"] = self._group_for_locked(keys)
                        touched = True
                if "write_model" not in r and r.get("status") == "ready":
                    chat = (_load_json(self.output_dir / f"{stem}.manifest.json", dict).get("providers") or {}).get("chat") or {}
                    r["write_model"] = str(chat.get("write_model") or "")
                    touched = True
                changed += touched
            if changed:
                self._save(records)
        return changed


DEFAULT = Workspace()

# The default library, by plain function: ``store.list_books()``.
list_books = DEFAULT.list_books
get_book = DEFAULT.get_book
create_book = DEFAULT.create_book
update_book = DEFAULT.update_book
delete_book = DEFAULT.delete_book
mark_opened = DEFAULT.mark_opened
reconcile_on_startup = DEFAULT.reconcile_on_startup
adopt_orphan_files = DEFAULT.adopt_orphan_files
version_dir = DEFAULT.version_dir
snapshot_version = DEFAULT.snapshot_version
forget_version = DEFAULT.forget_version
delete_versions = DEFAULT.delete_versions
list_folders = DEFAULT.list_folders
create_folder = DEFAULT.create_folder
rename_folder = DEFAULT.rename_folder
delete_folder = DEFAULT.delete_folder
move_book = DEFAULT.move_book
backfill_source_groups = DEFAULT.backfill_source_groups


_WORKSPACES: dict[str, Workspace] = {}
_WORKSPACES_LOCK = threading.Lock()
_WORKSPACE_ID = re.compile(r"[a-f0-9]{32}")


def workspaces_root() -> Path:
    return data_dir() / "workspaces"


def workspace(workspace_id: str, create: bool = False) -> Optional[Workspace]:
    """A visitor's workspace by id, or None if there is none. There is one
    object per id, so its lock covers every user of its files."""
    if not _WORKSPACE_ID.fullmatch(workspace_id or ""):
        return None
    with _WORKSPACES_LOCK:
        root = workspaces_root() / workspace_id
        if create:
            root.mkdir(parents=True, exist_ok=True)
        elif not root.is_dir():
            _WORKSPACES.pop(workspace_id, None)
            return None
        return _WORKSPACES.setdefault(workspace_id, Workspace(root, workspace_id))


def all_workspaces() -> list[Workspace]:
    """Every visitor workspace on disk (not the default one)."""
    root = workspaces_root()
    names = sorted(d.name for d in root.iterdir() if d.is_dir()) if root.is_dir() else []
    return [ws for n in names if (ws := workspace(n))]


def delete_workspace(workspace_id: str) -> None:
    """Remove a visitor's workspace and everything in it."""
    ws = workspace(workspace_id)
    if ws is None:
        return
    with _WORKSPACES_LOCK:
        _WORKSPACES.pop(workspace_id, None)
        shutil.rmtree(ws.output_dir, ignore_errors=True)
