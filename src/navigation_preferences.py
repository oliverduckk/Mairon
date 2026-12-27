"""One device-local, explicit-save preference for the five navigation groups.

The exclusive staging name is the reservation for cooperating writers. Only
the latest head is evidence of publication. No theme state, lock or receipt
is consulted. No APP, Tk or filesystem access on import.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import struct
from threading import Lock, Thread

from theme_settings import _check_handle, _current_sid, _entry, _id, _profile


DEFAULT_MASK = 4
_LIMIT = (1 << 63) - 1
_CAP = 512
_HEAD = "navigation.json"
_STAGE = "navigation.tmp"
_SCOPE = "presentation.navigation.write/v1"
_FAILURES = (ValueError, OSError, TypeError, AttributeError, struct.error)


@dataclass(frozen=True)
class NavResult:
    status: str
    message: str
    can_save: bool = False
    can_check: bool = False
    expanded: int | None = None
    revision: int | None = None


@dataclass(frozen=True)
class _Head:
    generation: str
    revision: int
    expanded: int
    operation: str

    def encode(self):
        body = dict(schema=1, generation=self.generation, revision=self.revision,
                    expanded=self.expanded, operation=self.operation)
        checksum = sha256(_encode(body)).hexdigest()
        return _encode(dict(body, checksum=checksum))


@dataclass(frozen=True)
class _Observed:
    record: _Head | None = None
    identity: tuple | None = None


def _require(valid):
    if not valid:
        raise ValueError("Unverified navigation layout")


def _mask(n):
    return type(n) is int and 0 <= n <= 31


def _encode(doc):
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _decode(raw):
    # Nothing nested or escaped belongs to this exact canonical language.
    _require(0 < len(raw) <= _CAP and raw.startswith(b"{") and raw.endswith(b"}"))
    _require(not any(c in raw[1:-1] for c in b"{}[]\\"))
    data = json.loads(raw.decode("ascii"))
    _require(type(data) is dict and set(data) == {
        "schema", "generation", "revision", "expanded", "operation", "checksum"})
    _require(type(data["schema"]) is int and data["schema"] == 1)
    _require(type(data["revision"]) is int and 1 <= data["revision"] <= _LIMIT)
    _require(_mask(data["expanded"]))
    for field in ("generation", "operation"):
        _require(type(data[field]) is str and re.fullmatch("[0-9a-f]{32}", data[field]))
    record = _Head(data["generation"], data["revision"], data["expanded"], data["operation"])
    # This also rejects duplicate keys, wrong checksum, BOM, alternate spelling
    # or ordering, and any leading or trailing bytes.
    _require(raw == record.encode())
    return record


class _Reserved(Exception):
    pass


def _stamp(info):
    if info is None:
        return None
    return _id(info), info.st_size, info.st_mtime_ns


def _read(path, info):
    with path.open("rb", buffering=0) as stream:
        _check_handle(stream, info)
        raw = stream.read(_CAP + 1)
        _require(len(raw) <= _CAP and len(raw) == info.st_size)
        return raw


def _record_result(status, message, seen, *, writable=False, checking=False):
    record = seen.record
    return NavResult(status, message, writable and (not record or record.revision < _LIMIT),
                     checking, record.expanded if record else DEFAULT_MASK,
                     record.revision if record else 0)


class NavigationPreferences:
    """Synchronous owner for one worker. All requests are serial.

    Remember the exact verified base, including file identity, so an explicit
    save can never silently rebase. Unresolved requests remain write-fenced.
    """

    def __init__(self):
        self._profile_name = os.environ.get("LOCALAPPDATA")
        self._authority_id = None
        self._children = [None, None]
        self._scope = _SCOPE
        self._base = None
        self._verified = None
        self._ready = False
        self._damaged = False
        self._pending = None
        self._overtaken = False

    def revoke(self):
        self._scope = None
        self._ready = False

    def _locate(self, *, create=False):
        _require(self._scope == _SCOPE and os.environ.get("LOCALAPPDATA") == self._profile_name)
        root = _profile(self._profile_name)
        actor = _current_sid()
        part = Path(root.anchor)
        ancestry = []
        for name in root.parts[1:]:
            part /= name
            info = _entry(part, actor if part == root else None, directory=True)
            if info is None:
                raise FileNotFoundError("Profile unavailable")
            ancestry.append(_id(info))
        _require(root.resolve(strict=True) == root)
        identity = (actor, tuple(ancestry))
        if self._authority_id is None:
            self._authority_id = identity
        _require(self._authority_id == identity)
        for i, name in enumerate(("Mairon", "presentation")):
            part /= name
            info = _entry(part, actor, directory=True)
            if self._children[i] is not None:
                _require(info and _id(info) == self._children[i])
            if not info and create:
                _require(self._scope == _SCOPE and _current_sid() == actor and
                         os.environ.get("LOCALAPPDATA") == self._profile_name)
                part.mkdir(exist_ok=True)
                info = _entry(part, actor, directory=True)
                _require(info is not None)
            if info:
                self._children[i] = _id(info)
        return part, actor

    def _snapshot(self, reservation):
        folder, actor = self._locate()
        stage = _entry(folder / _STAGE, actor)
        if reservation is None and stage:
            raise _Reserved
        if reservation is not None:
            _require(stage and _id(stage) == reservation)
        head = _entry(folder / _HEAD, actor)
        return folder, tuple(self._children), head, stage

    def _observe(self, reservation=None, expected_stage=None):
        folder, ids, head, stage = self._snapshot(reservation)
        record = _decode(_read(folder / _HEAD, head)) if head else None
        if expected_stage is not None:
            _require(stage and _read(folder / _STAGE, stage) == expected_stage)
        _, end_ids, end_head, end_stage = self._snapshot(reservation)
        _require(ids == end_ids and _stamp(head) == _stamp(end_head)
                 and _stamp(stage) == _stamp(end_stage))
        return _Observed(record, _stamp(head))

    def _block(self, *, damaged=False):
        self._ready = False
        self._damaged |= damaged
        return NavResult("recovery", "Recovery required · Writes blocked" if self._damaged
                         else "Busy or interrupted · Reload or seek recovery")

    def _adopt(self, seen, status, message):
        self._base = seen
        self._verified = seen
        self._ready = not seen.record or seen.record.revision < _LIMIT
        if not self._ready:
            message += " · Revision limit"
        return _record_result(status, message, seen, writable=self._ready)

    def _compare(self, seen):
        """Equal base, legitimate successor, or a contradictory observation."""
        if self._verified is None or self._verified == seen:
            return
        old, new = self._verified.record, seen.record
        _require(new and (not old or (new.generation == old.generation and
                                      new.revision > old.revision and
                                      new.operation != old.operation)))

    def load(self):
        self._ready = False
        if self._pending:
            return self._unknown()
        if self._damaged:
            return self._block()
        if not self._profile_name:
            return NavResult("unavailable", "Local layout unavailable")
        try:
            seen = self._observe()
            self._compare(seen)
        except _Reserved:
            return self._block()
        except OSError:
            return NavResult("unavailable", "Layout unavailable · Reload")
        except _FAILURES:
            return self._block(damaged=True)
        if not seen.record:
            return self._adopt(seen, "default", "Default · No saved layout")
        return self._adopt(seen, "loaded", f"Loaded · r{seen.record.revision}")

    def _conflict(self, seen):
        self._compare(seen)
        # The winning head is now evidence against a later disappearance or
        # fork. Only an explicit successful load may advance the admitted
        # write base. No draft or presentation state is changed here.
        self._verified = seen
        self._ready = False
        return _record_result("conflict", "Layout changed · Reload", seen)

    def _unknown(self, current=None):
        self._ready = False
        message = "Outcome unknown · Check layout"
        if current and current.record:
            message = f"Outcome unknown · Current r{current.record.revision} · Recovery required"
            return _record_result("unknown", message, current, checking=True)
        return NavResult("unknown", message, can_check=self._pending is not None)

    def _confirm(self):
        expected, reservation = self._pending
        seen = self._observe()
        if (self._overtaken or seen.record != expected or
                seen.identity[0][:2] != reservation[:2]):
            # Once a contradictory head has been verified, a later reappearance
            # cannot make the missing acknowledgement trustworthy.
            self._overtaken = True
            return self._unknown(seen)
        self._pending = None
        return self._adopt(seen, "saved", f"Saved · r{expected.revision}")

    def check(self):
        if self._pending is None:
            return NavResult("rejected", "No pending save", can_save=self._ready)
        try:
            return self._confirm()
        except (_Reserved, *_FAILURES):
            return self._unknown()

    def save(self, expanded):
        if not _mask(expanded):
            return NavResult("rejected", "Invalid layout", self._ready, bool(self._pending))
        if self._pending:
            if expanded != self._pending[0].expanded:
                return NavResult("rejected", "Prior save unresolved · Check layout", can_check=True)
            return self.check()
        if not self._ready:
            if self._damaged:
                return self._block()
            return NavResult("rejected", "Reload before saving")
        prior = self._base.record
        reservation = None
        created = False
        try:
            folder, actor = self._locate()
            old = _entry(folder / _HEAD, actor)
            if _stamp(old) != self._base.identity or (prior and expanded == prior.expanded):
                seen = self._observe()
                if seen != self._base:
                    return self._conflict(seen)
                return _record_result("unchanged", "Already saved · Unchanged", seen, writable=True)
            folder, actor = self._locate(create=True)
            stage = folder / _STAGE
            record = _Head(prior.generation if prior else os.urandom(16).hex(),
                           prior.revision + 1 if prior else 1, expanded, os.urandom(16).hex())
            _require(not prior or record.operation != prior.operation)
            data = record.encode()
            _require(len(data) <= _CAP)
            # Never truncate, borrow, replace or take over someone else's stage.
            try:
                stream = stage.open("xb", buffering=0)
            except FileExistsError:
                return self._block()
            created = True
            with stream:
                info = _entry(stage, actor)
                _require(info is not None)
                _check_handle(stream, info)
                reservation = _id(info)
                seen = self._observe(reservation)
                if seen == self._base:
                    _check_handle(stream, info)
                    if stream.write(data) != len(data):
                        raise OSError("Short layout write")
                    stream.flush()
                    os.fsync(stream.fileno())
            if seen != self._base:
                self._discard(reservation, seen)
                return self._conflict(seen)
            _require(self._observe(reservation, data) == self._base)
            self._pending = (record, reservation)
            os.replace(stage, folder / _HEAD)
            return self._confirm()
        except _Reserved:
            if self._pending:
                return self._unknown()
            return self._block()
        except _FAILURES as error:
            if created:
                if not reservation:
                    return self._block(damaged=True)
                try:
                    self._discard(reservation, self._base)
                except (_Reserved, *_FAILURES):
                    if self._pending:
                        return self._unknown()
                    return self._block(damaged=True)
                self._pending = None
            if isinstance(error, ValueError):
                return self._block(damaged=True)
            try:
                seen = self._observe()
                if seen != self._base:
                    return self._conflict(seen)
            except (_Reserved, *_FAILURES):
                return self._block()
            return NavResult("rejected", "Layout not saved", can_save=True)

    def _discard(self, reservation, expected):
        """Clean only an identified, demonstrably unpublished reservation."""
        _require(self._observe(reservation) == expected)
        folder, actor = self._locate()
        info = _entry(folder / _STAGE, actor)
        _require(info and _id(info) == reservation)
        (folder / _STAGE).unlink()


def _serve(owner, requests, replies):
    while True:
        request = requests.get()
        if request is None:
            return
        action, expanded = request
        try:
            if action == "save":
                reply = owner.save(expanded)
            elif action == "check":
                reply = owner.check()
            else:
                reply = owner.load()
        except Exception:
            # The worker cannot attest to a write after an unforeseen failure.
            owner.revoke()
            reply = NavResult("unavailable" if action == "load" else "unknown",
                              "Recovery required · Writes blocked")
        replies.put_nowait(reply)


class NavigationWorker:
    """Single outstanding command and one reserved shutdown sentinel."""

    def __init__(self):
        self._gate = Lock()
        self._busy = self._closed = False
        self._requests = Queue(maxsize=2)
        self._replies = Queue(maxsize=1)
        self._thread = Thread(target=_serve, args=(NavigationPreferences(), self._requests,
                              self._replies), name="Navigation layout", daemon=True)
        self._thread.start()

    def submit(self, action, expanded=None):
        with self._gate:
            if (self._closed or self._busy or action not in ("load", "save", "check") or
                    (not _mask(expanded) if action == "save" else expanded is not None)):
                return False
            self._busy = True
            self._requests.put_nowait((action, expanded))
            return True

    def poll(self):
        with self._gate:
            if self._closed:
                return None
            try:
                reply = self._replies.get_nowait()
            except Empty:
                return None
            self._busy = False
            return reply

    def close(self):
        with self._gate:
            if not self._closed:
                self._closed = True
                self._requests.put_nowait(None)
