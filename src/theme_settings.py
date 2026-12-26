"""Device-local Windows presentation owner. No settings access on import.

Only Save mutates files. The head and its receipt share one publication.
The marker correlates an interrupted request and never establishes success.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import struct
import threading
import time

from mairon_theme import DEFAULT_ID, validate_custom, validate_selection


_SCOPE = "presentation.theme.write/v1"
_LIMIT = (1 << 63) - 1
_HEAD = "themes.json"
_REQUEST = "request.json"
_LOCK = "themes.lock"
_STAGE = {_HEAD: "themes.tmp", _REQUEST: "request.tmp"}
_CAP = {_HEAD: 65536, _REQUEST: 2048, _LOCK: 1}
_MUTEX = threading.Lock()
_FIELDS = ("schema", "catalogue", "generation", "revision", "selected", "custom")


@dataclass(frozen=True)
class Result:
    status: str
    reason: str = ""
    state: dict | None = None
    operation_id: str = ""
    receipt: dict | None = None
    expected_revision: int | None = None


class _Invalid(ValueError):
    """Safe category, never exception prose or untrusted values."""


def _require(ok, reason="Invalid settings structure"):
    if not ok:
        raise _Invalid(reason)


def _keys(value, *names):
    _require(type(value) is dict and len(value) == len(names) and all(k in value for k in names))


def _hex(value, length):
    _require(type(value) is str and len(value) == length and re.fullmatch("[0-9a-f]+", value))


def _number(value, lower=0):
    _require(type(value) is int and lower <= value <= _LIMIT)


def _version(data):
    _number(data["schema"])
    _require(data["schema"] == 1, "Unsupported settings version")


def _encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
                      allow_nan=False).encode("utf8")


def _digest(data):
    return sha256(_encode(data)).hexdigest()


def _reject(_):
    raise _Invalid("Invalid numeric value")


def _object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), "Duplicate settings key")
    return result


def _decode(data):
    depth = 0
    quoted = escaped = False
    for b in data:
        if escaped:
            escaped = False
        elif quoted and b == 92:
            escaped = True
        elif b == 34:
            quoted = not quoted
        elif not quoted:
            if b in (91, 123):
                depth += 1
                _require(depth <= 8, "Settings nested too deeply")
            elif b in (93, 125):
                depth -= 1
                _require(depth >= 0, "Malformed settings")
    try:
        return json.loads(data.decode("utf8"), object_pairs_hook=_object,
                          parse_int=lambda s: int(s) if len(s) <= 19 else _reject(s),
                          parse_float=_reject, parse_constant=_reject)
    except (UnicodeError, json.JSONDecodeError):
        raise _Invalid("Malformed settings") from None


def _default():
    return dict(schema=1, catalogue=1, generation=None, revision=0,
                selected=dict(kind="preset", id=DEFAULT_ID), custom=[])


def _validate_state(state):
    _keys(state, *_FIELDS)
    _version(state)
    _number(state["catalogue"])
    _require(state["catalogue"] == 1, "Unsupported catalogue")
    _number(state["revision"])
    if state["revision"] == 0:
        _require(state == _default())
    else:
        _hex(state["generation"], 32)
    custom = validate_custom(state["custom"])
    _require(custom == state["custom"])
    validate_selection(state["selected"], custom)


def _read_head(data):
    doc = _decode(data)
    _keys(doc, *_FIELDS, "receipts", "checksum")
    checksum = doc.pop("checksum")
    _hex(checksum, 64)
    _require(checksum == _digest(doc), "Settings checksum mismatch")
    receipts = doc.pop("receipts")
    _validate_state(doc)
    rev = doc["revision"]
    _number(rev, 1)
    _require(type(receipts) is list and len(receipts) == min(16, rev))
    seen = set()
    for n, item in enumerate(receipts, rev - len(receipts) + 1):
        _keys(item, "operation_id", "payload", "generation", "expected", "revision",
              "scope", "digest", "status")
        _hex(item["operation_id"], 96)
        _hex(item["payload"], 64)
        _hex(item["digest"], 64)
        _number(item["expected"])
        _number(item["revision"], 1)
        _require(item["operation_id"][32:] == item["payload"]
                 and item["operation_id"] not in seen
                 and item["generation"] == doc["generation"]
                 and item["scope"] == _SCOPE and item["status"] == "committed"
                 and item["expected"] == n - 1 and item["revision"] == n,
                 "Invalid receipt sequence")
        seen.add(item["operation_id"])
    _require(receipts[-1]["digest"] == _digest(doc), "Receipt mismatch")
    return doc, receipts


def _fingerprint(generation, expected, base, selected, custom, reason):
    _require(type(reason) is str and reason in ("selection", "edit", "reset"), "Invalid purpose")
    return _digest([_SCOPE, "theme-collection", reason, generation,
                    expected, base, selected, custom])


def _marker(data, state, receipts):
    receipt = receipts[-1]
    marker = _decode(data)
    _keys(marker, "schema", "operation_id", "generation", "expected", "base", "payload")
    _version(marker)
    _number(marker["expected"])
    _hex(marker["base"], 64)
    prior = receipts[-2]["digest"] if len(receipts) >= 2 else _digest(_default())
    _require(marker["base"] == prior, "Request base mismatch")
    _require(all(marker[k] == receipt[k] for k in ("operation_id", "generation", "expected", "payload")))
    _require(any(marker["payload"] == _fingerprint(
        state["generation"] if marker["expected"] else None, marker["expected"],
        marker["base"], state["selected"], state["custom"], reason)
        for reason in ("selection", "edit", "reset")))


def _sid(data, offset):
    _require(0 < offset < len(data) - 7 and data[offset] == 1, "Cannot verify owner")
    end = offset + 8 + 4 * data[offset + 1]
    _require(end <= len(data), "Cannot verify owner")
    return data[offset:end]


def _current_sid():
    # TOKEN_USER contains a pointer into the returned buffer. Never dereference
    # an unchecked pointer. No account names, secrets or identity logs.
    import ctypes as ct
    buf, used = ct.create_string_buffer(1024), ct.c_ulong()
    ok = ct.windll.advapi32.GetTokenInformation(
        ct.c_void_p(-4), 1, buf, len(buf), ct.byref(used))
    _require(ok and 8 <= used.value <= len(buf), "Cannot verify local owner")
    data = buf.raw[:used.value]
    return _sid(data, struct.unpack_from("P", data)[0] - ct.addressof(buf))


def _acl(path, owner):
    """Require a trusted owner and refuse grants of mutation to other SIDs."""
    import ctypes as ct
    buf, used = ct.create_string_buffer(65536), ct.c_ulong()
    ok = ct.windll.advapi32.GetFileSecurityW(str(path), 5, buf, len(buf), ct.byref(used))
    error = "Unsafe presentation permissions"
    _require(ok and 20 <= used.value <= len(buf), error)
    data = buf.raw[:used.value]
    control, user, _, _, acl = struct.unpack_from("<HIIII", data, 2)
    trusted = (owner, bytes.fromhex("010100000000000512000000"),
               bytes.fromhex("01020000000000052000000020020000"))  # SYSTEM, administrators
    _require(control & 0x8004 == 0x8004 and _sid(data, user) in trusted
             and 0 < acl <= len(data) - 8, error)
    size, count = struct.unpack_from("<HH", data, acl + 2)
    _require(8 <= size <= len(data) - acl, error)
    pos = acl + 8
    for _ in range(count):
        _require(pos <= acl + size - 8, error)
        kind, flags, length, mask = struct.unpack_from("<BBHI", data, pos)
        _require(8 <= length <= acl + size - pos and kind in (0, 1), error)
        if kind == 0 and not flags & 8 and mask & 0x500D0156:
            _require(_sid(data[:pos+length], pos + 8) in trusted, error)
        pos += length


def _id(info):
    return (info.st_dev, info.st_ino, info.st_birthtime_ns)


def _check_handle(handle, info):
    actual = os.fstat(handle.fileno())
    _require(actual.st_nlink == 1 and actual.st_ino == info.st_ino and
             actual.st_dev == info.st_dev, "Presentation handle changed")


def _entry(path, owner, *, directory=False):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    _require(not st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT and
             (stat.S_ISDIR(st.st_mode) if directory else
              stat.S_ISREG(st.st_mode) and st.st_nlink == 1), "Unsafe presentation path")
    if owner:
        _acl(path, owner)
    return st


def _profile(value):
    import ctypes as ct
    _require(os.name == "nt" and value and len(value) <= 200 and
             re.fullmatch(r"[A-Za-z]:\\[^\\/:*?\"<>|\x00-\x1f]+(?:\\[^\\/:*?\"<>|\x00-\x1f]+)*", value),
             "Local profile unavailable")
    root = Path(value)
    _require(str(root) == value and not any(s.endswith((" ", ".")) or Path(s).is_reserved()
                     for s in root.parts[1:]), "Unsafe local profile")
    _require(ct.windll.kernel32.GetDriveTypeW(root.anchor) == 3, "Local volume required")
    return root


class _Busy(Exception):
    pass


@contextmanager
def _lock(path, owner, allow_create):
    """Do not unlink, replace, truncate or reclaim an existing lock."""
    import msvcrt
    deadline = time.monotonic() + 0.25
    if not _MUTEX.acquire(timeout=0.25):
        raise _Busy
    try:
        created = False
        info = _entry(path, owner)
        if info is None:
            _require(allow_create, "Recovery required")
            try:
                handle = path.open("x+b", buffering=0)
                created = True
            except FileExistsError:
                handle = path.open("r+b", buffering=0)
        else:
            handle = path.open("r+b", buffering=0)
        with handle:
            if info is None:
                info = _entry(path, owner)
            _require(info is not None)
            _check_handle(handle, info)
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise _Busy
                    time.sleep(0.005)
            try:
                if created:
                    _require(handle.write(b"1") == 1, "Recovery required")
                    os.fsync(handle.fileno())
                else:
                    _require(handle.read(2) == b"1", "Recovery required")
                yield created, handle
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        _MUTEX.release()


def _read(path, owner):
    cap = _CAP[path.name.replace(".tmp", ".json")]
    info = _entry(path, owner)
    if info is None:
        return None
    with path.open("rb", buffering=0) as handle:
        _check_handle(handle, info)
        value = handle.read(cap + 1)
    _require(len(value) <= cap, "Settings size limit exceeded")
    return value


def _stage(path, owner, data, stages):
    _require(len(data) <= _CAP[path.name.replace(".tmp", ".json")])
    with path.open("xb") as handle:
        info = _entry(path, owner)
        _require(info is not None)
        _check_handle(handle, info)
        stages[path] = _id(info)
        try:
            if handle.write(data) != len(data):
                raise OSError("Short write")
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            handle.close()


def _snapshot(folder, owner):
    result = {}
    for name in (*_CAP, *_STAGE.values()):
        info = _entry(folder / name, owner)
        if info:
            result[name] = (_id(info), info.st_mtime_ns, info.st_size)
    return result


class ThemeSettings:
    """One desktop authority. The caller supplies presentation data only."""

    def __init__(self):
        self._local = os.environ.get("LOCALAPPDATA")
        self._identity = None
        self._scope = _SCOPE
        self._basis = None
        self._revision = 0
        self._lock_id = None
        self._bound = None
        self._proof = None
        self._open_request = ""

    def revoke(self):
        self._scope = None
        self._proof = None

    def _authority(self, create=False):
        _require(self._scope == _SCOPE and os.environ.get("LOCALAPPDATA") == self._local,
                 "Presentation authority changed")
        root = _profile(self._local)
        owner = _current_sid()
        parent = Path(root.anchor)
        for part in root.parts[1:]:
            parent /= part
            _require(_entry(parent, None, directory=True), "Local profile unavailable")
        _require(root.resolve(strict=True) == root, "Unsafe profile alias")
        profile = _entry(root, owner, directory=True)
        _require(profile is not None, "Local profile unavailable")
        identity = (owner, _id(profile))
        if self._identity is None:
            self._identity = identity
        _require(self._identity == identity, "Local owner changed")
        ids = []
        for child in ("Mairon", "presentation"):
            parent /= child
            info = _entry(parent, owner, directory=True)
            if self._bound and self._bound[len(ids)] is not None:
                _require(info and _id(info) == self._bound[len(ids)], "Presentation namespace changed")
            if info is None and create:
                parent.mkdir(exist_ok=True)
                info = _entry(parent, owner, directory=True)
                _require(info is not None)
            ids.append(_id(info) if info else None)
        return parent, owner, tuple(ids)

    def _observe(self, *, held=False):
        folder, owner, ids = self._authority()
        prior = _snapshot(folder, owner)
        for attempt in range(2):
            head = _read(folder / _HEAD, owner)
            marker = _read(folder / _REQUEST, owner)
            lock = b"1" if held else _read(folder / _LOCK, owner)
            after = _snapshot(folder, owner)
            if prior == after and ids == self._authority()[2]:
                break
            prior = after
        else:
            raise _Busy
        return ids, after, head, marker, lock

    def _view(self, obs, created=False):
        ids, files, head, marker, lock = obs
        recovery = "Recovery required"
        if head is None:
            proof = (ids, files[_LOCK][0]) if _LOCK in files else None
            if not files and self._proof is None and self._basis in (None, _digest(_default())):
                return Result("pristine", state=_default()), []
            if set(files) == {_LOCK} and lock == b"1" and (created or self._proof == proof):
                return Result("pristine", state=_default()), []
            return Result("recovery", recovery), []
        state, receipts = _read_head(head)
        if (marker is None or set(files) != {_HEAD, _REQUEST, _LOCK} or lock != b"1"
                or self._lock_id not in (None, files[_LOCK][0])):
            return Result("recovery", recovery, state), receipts
        try:
            _marker(marker, state, receipts)
        except (ValueError, TypeError):
            return Result("recovery", recovery, state), receipts
        return Result("ready", state=state, operation_id=receipts[-1]["operation_id"],
                      receipt=receipts[-1]), receipts

    def _adopt(self, state, observation):
        self._basis = _digest(state)
        self._revision = state["revision"]
        self._bound = observation[0]
        if _LOCK in observation[1]:
            self._lock_id = observation[1][_LOCK][0]
        if state["revision"]:
            self._proof = None

    def load(self):
        try:
            obs = self._observe()
            current, receipts = self._view(obs)
            if current.status == "recovery":
                self._proof = None
                return current
            if self._open_request:
                if not any(r["operation_id"] == self._open_request for r in receipts):
                    return Result("unknown", "Check outcome", current.state, self._open_request)
                self._open_request = ""
            if current.status in ("ready", "pristine"):
                self._adopt(current.state, obs)
            return current
        except _Busy:
            return Result("unavailable", "Settings busy")
        except _Invalid as ex:
            self._proof = None
            return Result("recovery", f"Recovery required. {ex}")
        except (ValueError, TypeError):
            self._proof = None
            return Result("recovery", "Recovery required. Invalid settings")
        except (OSError, AttributeError, struct.error):
            return Result("unavailable", "Store unavailable")

    def lookup(self, operation_id=None):
        """Read only, even when the evidence has expired or was never published."""
        op = operation_id if operation_id is not None else self._open_request
        try:
            if op or operation_id is not None:
                _hex(op, 96)
            obs = self._observe()
            current, receipts = self._view(obs)
            if not op and current.status == "ready":
                op = current.operation_id
            for item in receipts:
                if item["operation_id"] == op:
                    if current.status == "recovery":
                        return Result("recovery", "Commit verified. Recovery required",
                                      current.state, op, item)
                    if op == self._open_request:
                        self._open_request = ""
                    self._adopt(current.state, obs)
                    return Result("committed", state=current.state, operation_id=op,
                                  receipt=item, expected_revision=item["expected"])
        except (ValueError, TypeError, OSError, AttributeError, struct.error, _Busy):
            pass
        return Result("unknown", "Check outcome", operation_id=op if type(op) is str and len(op) == 96 else "")

    def retry(self, operation_id, base, selected, custom, reason="edit"):
        """A repeat is never a new submission, including after receipt eviction."""
        try:
            self._authority()
            _hex(operation_id, 96)
            _, _, payload = self._proposal(base, selected, custom, reason)
            _require(payload == operation_id[32:])
        except (TypeError, ValueError, AttributeError, OSError, struct.error):
            return Result("conflict", "Request mismatch")
        return self.lookup(operation_id)

    @staticmethod
    def _proposal(base, selected, custom, reason):
        _validate_state(base)
        custom = validate_custom(custom)
        selected = validate_selection(selected, custom)
        _require({item["id"] for item in base["custom"]} <= {item["id"] for item in custom})
        if reason == "reset":
            _require(selected == _default()["selected"])
        if reason == "selection":
            _require(custom == base["custom"])
        payload = _fingerprint(base["generation"], base["revision"], _digest(base),
                               selected, custom, reason)
        return selected, custom, payload

    def save(self, base, selected, custom, reason="edit"):
        if self._open_request:
            return Result("unknown", "Check outcome", operation_id=self._open_request)
        if self._scope != _SCOPE or os.environ.get("LOCALAPPDATA") != self._local:
            return Result("rejected", "Presentation authority changed")
        try:
            selected, custom, payload = self._proposal(base, selected, custom, reason)
            if base["revision"] < self._revision:
                current = self.load()
                if current.status != "ready":
                    return current
                return Result("conflict", "Revision conflict", current.state,
                              expected_revision=base["revision"])
            _require(_digest(base) == self._basis, "Reload verified settings")
            _require(base["revision"] < _LIMIT, "Revision limit reached")
            _require(selected != base["selected"] or custom != base["custom"], "No changes")
            base, selected, custom = _decode(_encode([base, selected, custom]))
        except (ValueError, TypeError, KeyError, AttributeError):
            return Result("rejected", "Invalid or unchanged request")
        op = os.urandom(16).hex() + payload
        expected = base["revision"]
        outcome = None
        try:
            folder, owner, ids = self._authority(create=True)
            initial = _snapshot(folder, owner)
            create = not initial and not expected and self._proof is None
            with _lock(folder / _LOCK, owner, create) as (created, handle):
                obs = self._observe(held=True)
                current, receipts = self._view(obs, created)
                if current.status == "recovery":
                    self._proof = None
                    return current
                if base != current.state:
                    return Result("conflict", "Revision conflict", current.state, op,
                                  expected_revision=expected)
                _require(obs[0] == ids)
                self._bound = ids
                self._proof = None
                outcome = self._commit(folder, owner, handle, obs, receipts,
                                       op, base, selected, custom)
            return outcome
        except _Busy:
            return Result("rejected", "Settings busy")
        except (OSError, TypeError, ValueError, AttributeError, struct.error):
            if outcome and outcome.status == "committed":
                self._open_request = op
            if self._open_request:
                return Result("unknown", "Check outcome", operation_id=op)
            current = self.load()
            if current.status == "recovery":
                return current
            return Result("rejected", "Store unavailable")

    def _commit(self, folder, owner, handle, obs, receipts, op, base, selected, custom):
        ids, prior, old_head, old_marker, _ = obs
        expected = base["revision"]
        generation = base["generation"] or os.urandom(16).hex()
        state = dict(base, generation=generation, revision=expected + 1,
                     selected=selected, custom=custom)
        common = dict(operation_id=op, payload=op[32:], generation=generation, expected=expected)
        receipt = dict(common, scope=_SCOPE, digest=_digest(state), revision=expected + 1,
                       status="committed")
        document = dict(state, receipts=receipts[-15:] + [receipt])
        marker = _encode(dict(common, schema=1, base=_digest(base)))
        head = _encode(dict(document, checksum=_digest(document)))
        stages = {}

        def guard():
            _require(self._authority()[2] == ids)
            info = _entry(folder / _LOCK, owner)
            _require(info and _id(info) == prior[_LOCK][0])
            _check_handle(handle, info)

        def publish(target, data):
            guard()
            stage = folder / _STAGE[target]
            _stage(stage, owner, data, stages)
            guard()
            snap = _snapshot(folder, owner)
            _require(snap[stage.name][0] == stages[stage] and _read(stage, owner) == data)
            _require(snap.get(_HEAD) == prior.get(_HEAD) and
                     _read(folder / _HEAD, owner) == old_head)
            if target == _REQUEST:
                _require(snap.get(target) == prior.get(target) and
                         _read(folder / _REQUEST, owner) == old_marker)
            else:
                _require(_read(folder / _REQUEST, owner) == marker)
            guard()
            os.replace(stage, folder / target)
            del stages[stage]

        try:
            self._open_request = op
            publish(_REQUEST, marker)
            publish(_HEAD, head)
            guard()
            after = self._observe(held=True)
            _require(after[2:4] == (head, marker))
            current, verified = self._view(after)
            _require(current.status == "ready" and verified[-1] == receipt)
        except (ValueError, TypeError, OSError, KeyError, AttributeError, struct.error, _Busy):
            try:
                guard()
                # Never touch a possibly committed head. Under the same lock,
                # only an unchanged prior identity can prove a clean abort.
                snap = _snapshot(folder, owner)
                if snap.get(_HEAD) != prior.get(_HEAD) or _read(folder / _HEAD, owner) != old_head:
                    return Result("unknown", "Check outcome", operation_id=op)
                for path, identity in list(stages.items()):
                    if path.name in snap:
                        _require(snap[path.name][0] == identity)
                        path.unlink()
                actual = _read(folder / _REQUEST, owner)
                if actual == marker:
                    guard()
                    if old_marker is None:
                        (folder / _REQUEST).unlink()
                    else:
                        path = folder / _STAGE[_REQUEST]
                        _stage(path, owner, old_marker, stages)
                        guard()
                        _require(_id(_entry(path, owner)) == stages[path] and
                                 _read(path, owner) == old_marker)
                        os.replace(path, folder / _REQUEST)
                check = self._observe(held=True)
                _require(check[0] == ids and check[2:4] == (old_head, old_marker)
                         and set(check[1]) == set(prior)
                         and check[1][_LOCK] == prior[_LOCK])
                if expected == 0:
                    self._proof = (ids, check[1][_LOCK][0])
            except (OSError, ValueError, TypeError, KeyError, AttributeError, struct.error, _Busy):
                return Result("recovery", "Recovery required. Check outcome", operation_id=op)
            self._open_request = ""
            return Result("rejected", "Write failed", base, op, expected_revision=expected)
        self._open_request = ""
        self._adopt(state, after)
        return Result("committed", state=state, operation_id=op, receipt=receipt,
                      expected_revision=expected)
