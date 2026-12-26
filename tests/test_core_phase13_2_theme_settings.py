"""S/C isolated Windows presentation cases. True process barriers live outside the runner."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import sys
import shutil
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import theme_settings as store
from mairon_theme import MAIRON_THEME
from test_core_phase10_6_3_1_resizable_sidebar import _load_pure_sidebar_helpers


A = {"kind": "preset", "id": "paper-ink"}
B = {"kind": "preset", "id": "midnight-contrast"}


def customs(n=2):
    return [dict(id=f"{i:032x}", name=f"Sample {i}",
                 colours=dict(MAIRON_THEME, border=f"#{0x343157+i:06X}"))
            for i in range(1, n + 1)]


def encoded(data):
    return json.dumps(data, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode()


def digest(data):
    return sha256(encoded(data)).hexdigest()


def sign(document):
    data = {k: v for k, v in document.items() if k != "checksum"}
    return encoded(dict(data, checksum=digest(data)))


def files(root):
    snapshot = {}
    for entry in sorted(root.rglob("*")):
        if entry.is_file():
            info = entry.stat()
            snapshot[entry.relative_to(root).as_posix()] = [
                info.st_ino, info.st_size, info.st_mtime_ns, sha256(entry.read_bytes()).hexdigest()]
    return snapshot


def record(case, variant, **evidence):
    print("SETTINGS", json.dumps(dict(case=case, variant=variant, pid=os.getpid(),
          tick=time.monotonic_ns(), **evidence), sort_keys=True))


@contextmanager
def profile():
    original = os.environ.get("LOCALAPPDATA")
    temp = Path(os.environ["TEMP"]) / ("profile-" + os.urandom(6).hex())
    temp.mkdir()
    os.environ["LOCALAPPDATA"] = str(temp)
    try:
        yield temp
    finally:
        if original is None:
            del os.environ["LOCALAPPDATA"]
        else:
            os.environ["LOCALAPPDATA"] = original
        shutil.rmtree(temp)


def paths(root):
    folder = root / "Mairon" / "presentation"
    return folder, folder / "themes.json", folder / "request.json", folder / "themes.lock"


def seed(owner, records=None):
    custom = records or customs()
    state = owner.load().state
    result = owner.save(state, dict(kind="custom", id=custom[0]["id"]), custom)
    assert result.status == "committed", result
    return result.state


def change(owner, state, selection=A):
    return owner.save(state, selection, state["custom"])


class Cases(unittest.TestCase):
    def test_S01_absent_legacy_current(self):
        for width in (165, 220, 320):
            for mode in ("absent", "empty", "legacy", "valid"):
                with profile() as root:
                    folder, head, _, _ = paths(root)
                    if mode == "empty":
                        folder.mkdir(parents=True)
                    if mode in ("valid", "legacy"):
                        (root / "desktop_ui_state.json").write_bytes(
                            encoded(dict(sidebar_width=width, sentinel="retain")))
                    if mode == "valid":
                        expected = seed(store.ThemeSettings())
                    before = files(root)
                    for _ in range(3):
                        owner = store.ThemeSettings()
                        result = owner.load()
                        if mode == "valid":
                            self.assertEqual(result.state, expected)
                            self.assertEqual(result.status, "ready")
                        else:
                            self.assertEqual(result.status, "pristine")
                            self.assertEqual(result.state["revision"], 0)
                        self.assertEqual(owner.load(), result)
                        self.assertEqual(files(root), before)
                    self.assertEqual(folder.exists(), mode in ("valid", "empty"))
                    record("S01", [mode, width], before=before, after=files(root))

    def test_S02_invalid_head(self):
        with profile() as root:
            owner = store.ThemeSettings()
            state = seed(owner)
            _, head, marker, _ = paths(root)
            raw = head.read_bytes()
            data = json.loads(raw)
            faults = {
                "empty": b"", "truncated": raw[:-1], "utf8": b"\xff", "BOM": b"\xef\xbb\xbf"+raw,
                "trailing": raw + b"{}", "duplicate": b'{"schema":1,' + raw[1:],
                "integer": b'{"schema":' + b'1'*200 + b'}', "float": b'{"schema":1.0}',
                "NaN": b'{"schema":NaN}', "bool": sign(dict(data, revision=True)),
                "eight": b"["*8 + b"]"*8, "nine": b"["*9 + b"]"*9,
                "version0": sign(dict(data, schema=0)), "version2": sign(dict(data, schema=2)),
                "catalogue": sign(dict(data, catalogue=2)),
                "reference": sign(dict(data, selected={"kind":"preset", "id":"ghost"})),
                "checksum": encoded(dict(data, checksum="a"*64)),
                "gap": sign(dict(data, receipts=[dict(data["receipts"][0], revision=2)])),
                "digest": sign(dict(data, receipts=[dict(data["receipts"][0], digest="1"*64)])),
                "generation": sign(dict(data, generation="not-a-generation")),
                "unknown": sign(dict(data, unknown="field")),
                "fields": sign(dict(data, custom=[dict(data["custom"][0], colours={"text": "#000000"})])),
                "nested": sign(dict(data, selected=dict(id=["nested"], kind="custom"))),
                "escaped": b'{"bad":"\\ud800"}',
            }
            for label, blob in faults.items():
                with self.subTest(label=label):
                    head.write_bytes(blob)
                    before = files(root)
                    result = owner.load()
                    self.assertEqual(result.status, "recovery")
                    default = dict(kind="preset", id="charcoal-pink")
                    self.assertNotEqual(owner.save(state, default, state["custom"], "reset").status, "committed")
                    self.assertNotEqual(change(owner, state).status, "committed")
                    self.assertEqual(files(root), before)
                    record("S02", label, status=result.status, reason=result.reason,
                           before=digest(before), after=digest(files(root)))
            head.write_bytes(raw)
            self.assertEqual(owner.load().state, state)

    def test_S03_bounds(self):
        with profile() as root:
            owner = store.ThemeSettings()
            records = customs(8)
            for n, item in enumerate(records):
                item["name"] = "界"*39 + chr(0x4e01+n)
            state = seed(owner, records)
            for n in range(15):
                state = change(owner, state, A if n%2 == 0 else B).state
            _, head, marker, _ = paths(root)
            doc = json.loads(head.read_bytes())
            self.assertEqual((len(doc["receipts"]), len(doc["custom"])), (16, 8))
            record("S03", "largest collection", head=head.stat().st_size, marker=marker.stat().st_size)
            for path, cap in ((head, 65536), (marker, 2048)):
                old = path.read_bytes()
                for n in (cap - 1, cap, cap + 1):
                    path.write_bytes(old.ljust(n))
                    result = owner.load()
                    self.assertEqual(result.status, "ready" if n <= cap else "recovery")
                    record("S03", [path.name,n], status=result.status)
                path.write_bytes(old)
            self.assertEqual(store._decode(encoded({"field": "[\"{"*300})), {"field":"[\"{"*300})
            for label, value in (
                ("nine customs", dict(doc, custom=customs(9))),
                ("17 receipts", dict(doc, receipts=doc["receipts"]+[doc["receipts"][-1]])),
                ("large scalar", dict(doc, selected=dict(kind="preset", id="a"*30000))),
                ("overflow", dict(doc, revision=2**63)),
            ):
                head.write_bytes(sign(value))
                self.assertEqual(owner.load().status, "recovery")
                record("S03", label, status="recovery")
            # A syntactically and semantically valid retained suffix ending at MAX.
            limit = 2**63 - 1
            doc["revision"] = limit
            for n, receipt in enumerate(doc["receipts"], limit - 15):
                receipt.update(expected=n-1, revision=n)
            tail = doc["receipts"][-1]
            marker_data = json.loads(marker.read_bytes())
            payload = digest(["presentation.theme.write/v1", "theme-collection", "edit",
                              doc["generation"], limit-1, marker_data["base"],
                              doc["selected"], doc["custom"]])
            tail.update(operation_id="a"*32+payload, payload=payload,
                        digest=digest({k:v for k,v in doc.items() if k not in ("checksum","receipts")}))
            marker_data.update(operation_id=tail["operation_id"], payload=payload, expected=limit-1)
            head.write_bytes(sign(doc))
            marker.write_bytes(encoded(marker_data))
            maximum = owner.load()
            self.assertEqual(maximum.status, "ready")
            self.assertEqual(change(owner, maximum.state, B).status, "rejected")
            self.assertEqual(owner.load().state["revision"], limit)
            record("S03", "revision limit", head=head.stat().st_size, marker=marker.stat().st_size)

    def test_S04_namespace(self):
        for bad in ("", "relative", "C:alias", r"\\host\share", r"\\?\C:\device",
                    r"C:\foo.\alias", r"C:\folder\..\target", r"C:\NUL", r"C:\ads:foo"):
            with self.assertRaises(ValueError):
                store._profile(bad)
        with profile() as root:
            owner = store.ThemeSettings()
            state = seed(owner)
            folder, head, _, _ = paths(root)
            st = head.stat()
            before = files(root)
            real = os.lstat
            for which in ("link", "reparse"):
                def unsafe(path, *args, **kw):
                    if Path(path) == head:
                        return SimpleNamespace(st_file_attributes=(stat.FILE_ATTRIBUTE_REPARSE_POINT
                            if which=="reparse" else 0), st_nlink=2, st_mode=st.st_mode)
                    return real(path, *args, **kw)
                with patch.object(os, "lstat", unsafe):
                    self.assertEqual(owner.load().status, "recovery")
                    self.assertNotEqual(change(owner, state).status, "committed")
            with patch.object(store, "_acl", side_effect=PermissionError):
                self.assertEqual(owner.load().status, "unavailable")
                self.assertNotEqual(change(owner, state).status, "committed")
            self.assertEqual(before, files(root))
            folder.rename(root / "Mairon/other")
            folder.mkdir()
            self.assertEqual(owner.load().status, "recovery")
            head.mkdir()
            self.assertEqual(store.ThemeSettings().load().status, "recovery")
            record("S04", "namespace, forbidden grants, aliases, swapped directory", before=digest(before))

    def test_S04_substitution_and_lock_identity(self):
        for variant in ("request.tmp", "themes.tmp", "themes.lock"):
            with profile() as root:
                owner = store.ThemeSettings()
                state = seed(owner)
                folder, head, marker, lock = paths(root)
                old_head = head.read_bytes()
                forged = folder / variant
                def substitute():
                    forged.rename(folder / "preserved-original")
                    forged.write_bytes(b"1" if variant == "themes.lock" else b"untrusted")
                if variant == "themes.lock":
                    substitute()
                    result = change(owner, state)
                else:
                    stage = store._stage
                    def swap(path, *args):
                        stage(path, *args)
                        if path == forged:
                            substitute()
                    with patch.object(store, "_stage", swap):
                        result = change(owner, state)
                self.assertEqual(result.status, "recovery")
                self.assertEqual(head.read_bytes(), old_head)
                self.assertEqual(forged.read_bytes(), b"1" if variant == "themes.lock" else b"untrusted")
                record("S04", ["substitution", variant], status=result.status, after=digest(files(root)))

    def test_S05_faults(self):
        for existing in (False, True):
            for target in ("request", "themes"):
                for fault in ("open", "write", "short", "flush", "sync", "close", "replace"):
                    with self.subTest(target=target, fault=fault, existing=existing), profile() as root:
                        owner = store.ThemeSettings()
                        state = seed(owner) if existing else owner.load().state
                        folder, head, marker, lock = paths(root)
                        prior = head.read_bytes() if existing else None
                        old_marker = marker.read_bytes() if existing else None
                        before = files(root)
                        with inject_fault(target, fault) as attempts:
                            result = change(owner, state)
                        self.assertEqual(attempts, [fault])
                        self.assertEqual(result.status, "rejected")
                        self.assertEqual(head.read_bytes() if head.exists() else None, prior)
                        self.assertEqual(marker.read_bytes() if marker.exists() else None, old_marker)
                        self.assertFalse((folder / "request.tmp").exists() or (folder / "themes.tmp").exists())
                        lock_id = lock.stat().st_ino
                        self.assertEqual(store.ThemeSettings().load().status,
                                         "ready" if existing else "recovery")
                        self.assertEqual(owner.load().state, state)
                        after = files(root)
                        retry = change(owner, state)
                        self.assertEqual(retry.status, "committed")
                        self.assertEqual(lock.stat().st_ino, lock_id)
                        record("S05", [existing, target, fault], before=digest(before),
                               after=digest(after), status=result.status, explicit_retry=retry.status)
            for target in ("directory", "lock"):
                with profile() as root:
                    owner = store.ThemeSettings()
                    state = seed(owner) if existing else owner.load().state
                    before = files(root)
                    with patch.object(owner if target == "directory" else store,
                                      "_authority" if target == "directory" else "_lock",
                                      side_effect=PermissionError):
                        result = change(owner, state)
                        self.assertNotEqual(result.status, "committed")
                    self.assertEqual(files(root), before)
                    record("S05", [existing, target], status=result.status)
            with profile() as root:
                owner = store.ThemeSettings()
                state = seed(owner) if existing else owner.load().state
                actual = store._read
                def fail_after_publish(path, actor):
                    if path.name == "themes.json" and path.exists():
                        if json.loads(path.read_bytes())["revision"] > state["revision"]:
                            raise OSError("readback")
                    return actual(path, actor)
                with patch.object(store, "_read", fail_after_publish):
                    result = change(owner, state)
                self.assertEqual(result.status, "unknown")
                self.assertEqual(owner.lookup(result.operation_id).status, "committed")
                record("S05", [existing, "readback"], status=result.status)
            with profile() as root:
                owner = store.ThemeSettings()
                state = seed(owner) if existing else owner.load().state
                with inject_fault("themes", "write"), patch.object(Path, "unlink", side_effect=PermissionError):
                    result = change(owner, state)
                self.assertEqual(result.status, "recovery")
                self.assertEqual(store.ThemeSettings().load().status, "recovery")
                record("S05", [existing, "cleanup"], status=result.status)

    def test_S06_S07_unavailable(self):
        for existing in (True, False):
            for key in ("lock", "marker", "request.tmp", "themes.tmp", "empty lock", "missing"):
                with profile() as root:
                    folder, head, marker, lock = paths(root)
                    owner = store.ThemeSettings()
                    if existing:
                        state = seed(owner)
                    else:
                        state = owner.load().state
                        folder.mkdir(parents=True)
                    if key == "lock":
                        lock.write_bytes(b"0")
                    if key == "marker":
                        marker.write_bytes(b"{}")
                    if key in ("request.tmp", "themes.tmp"):
                        (folder / key).write_bytes(b"abandoned")
                    if key == "empty lock":
                        lock.write_bytes(b"")
                    if key == "missing":
                        if existing:
                            lock.unlink()
                        else:
                            lock.write_bytes(b"1")
                    before = files(root)
                    self.assertEqual(owner.load().status, "recovery")
                    self.assertEqual(store.ThemeSettings().load().status, "recovery")
                    self.assertNotEqual(change(owner, state).status, "committed")
                    self.assertNotEqual(owner.save(state, {"kind":"preset", "id":"charcoal-pink"},
                                                   state["custom"], "reset").status, "committed")
                    self.assertNotEqual(owner.lookup().status, "committed")
                    self.assertEqual(before, files(root))
                    record("S07", [existing,key], before=digest(before), after=digest(files(root)))
        with profile() as root:
            owner = store.ThemeSettings()
            state = seed(owner)
            folder, _, marker, _ = paths(root)
            marker.unlink()
            self.assertEqual(owner.load().status, "recovery")
            folder.rename(root / "absent")
            self.assertEqual(owner.load().status, "recovery")
            self.assertNotEqual(change(owner, state).status, "committed")
            self.assertFalse(folder.exists())
            with patch.object(store, "_read", side_effect=PermissionError):
                self.assertEqual(store.ThemeSettings().load().status, "unavailable")
            record("S07", "missing marker, disappearance and outage")

    def test_S08_concurrent_readers(self):
        with profile() as root:
            owner = store.ThemeSettings()
            state = seed(owner)
            _, head, _, _ = paths(root)
            original = head.read_bytes()
            with head.open("rb"):
                result = change(owner, state)
            self.assertEqual(result.status, "rejected")
            self.assertEqual(original, head.read_bytes())
            reader = store.ThemeSettings()
            real = store._read
            for count in (1, 2):
                attempts = []
                def churn(path, who):
                    nonlocal state
                    raw = real(path, who)
                    if path == head:
                        attempts.append(len(raw))
                        if len(attempts) <= count:
                            with patch.object(store, "_read", real):
                                state = change(owner, state, A if state["selected"] != A else B).state
                    return raw
                with patch.object(store, "_read", churn):
                    seen = reader.load()
                self.assertEqual(len(attempts), 2)
                if count == 1:
                    self.assertEqual(seen.state, state)
                else:
                    self.assertEqual(seen.status, "unavailable")
                record("S08", count, status=seen.status, bytes_per_head=attempts)
            for n in range(10):
                state = change(owner, state, B if state["selected"] == A else A).state
                self.assertEqual(store.ThemeSettings().load().state, state)

    def test_S09_width(self):
        desktop = Path(__file__).resolve().parents[1] / "src/desktop_app.py"
        helpers = _load_pure_sidebar_helpers(desktop.read_text(encoding="utf8"), str(desktop))
        with profile() as root:
            owner = store.ThemeSettings()
            state = seed(owner)
            folder, _, _, _ = paths(root)
            sidebar = root / "desktop_ui_state.json"
            for mode in ("valid", "malformed"):
                sidebar.write_bytes(b'{"sidebar_width":165,"other_setting":"keep"}'
                                    if mode == "valid" else b"malformed")
                prior = sidebar.read_bytes()
                known_width = helpers["_load_sidebar_width"](sidebar)
                state = change(owner, state, A if mode == "valid" else B).state
                self.assertEqual(sidebar.read_bytes(), prior)
                saved = files(folder)
                helpers["_save_sidebar_width"](known_width + 10, sidebar)
                self.assertEqual(files(folder), saved)
                actual = json.loads(sidebar.read_bytes())
                self.assertEqual(actual["sidebar_width"], known_width + 10)
                if mode == "valid":
                    self.assertEqual(actual["other_setting"], "keep")
                record("S09", mode, width=known_width, before=digest(saved), after=digest(files(folder)))

    def test_S10_authority(self):
        with profile() as root:
            owner = store.ThemeSettings()
            state = seed(owner)
            before = files(root)
            self.assertEqual(change(store.ThemeSettings(), state).status, "rejected")
            for purpose in ("unknown", "send", "reset"):
                self.assertEqual(owner.save(state, A, state["custom"], purpose).status, "rejected")
            for bad in (dict(A, path="escape"), dict(kind="device", id="calendar")):
                self.assertEqual(owner.save(state, bad, state["custom"]).status, "rejected")
            for k, v in (("revision", False), ("generation", "b"*32), ("scope", "anything")):
                self.assertEqual(change(owner, dict(state, **{k:v})).status, "rejected")
            self.assertEqual(owner.save(state, A, []).status, "rejected")
            for bad in ("abc", "0", "ffffff", "#FFFFFFF", 123, False, "0"*65537):
                custom = deepcopy(state["custom"])
                custom[0]["colours"]["app_bg"] = bad
                self.assertEqual(owner.save(state, A, custom).status, "rejected")
            owner.revoke()
            self.assertEqual(change(owner, state).status, "rejected")
            self.assertIsNone(owner.lookup().state)
            self.assertEqual(before, files(root))
            fresh = store.ThemeSettings()
            self.assertEqual(change(fresh, fresh.load().state).status, "committed")
            record("S10", "rejection and positive control", before=digest(before), after=digest(files(root)))

    def test_C01_competing_bases(self):
        for existing in (False, True):
            for first, second in ((A, B), (B, A), (A, A)):
                with profile() as root:
                    if existing:
                        seed(store.ThemeSettings())
                    a, b = store.ThemeSettings(), store.ThemeSettings()
                    base_a, base_b = a.load().state, b.load().state
                    self.assertEqual(base_a, base_b)
                    winner = change(a, base_a, first)
                    self.assertEqual(winner.status, "committed")
                    saved = files(root)
                    loser = change(b, base_b, second)
                    self.assertEqual(loser.status, "conflict")
                    self.assertEqual(loser.state, winner.state)
                    self.assertEqual(loser.expected_revision, base_b["revision"])
                    self.assertEqual(saved, files(root))
                    record("C01", [existing, first["id"], second["id"]],
                           outcomes=[winner.status, loser.status], revision=winner.state["revision"])

    def test_C01_same_authority(self):
        with profile() as root:
            owner = store.ThemeSettings()
            state = seed(owner)
            first = change(owner, state)
            before = files(root)
            stale = change(owner, state, B)
            self.assertEqual(stale.status, "conflict")
            self.assertEqual(stale.state, first.state)
            self.assertEqual(files(root), before)
            record("C01", "stale second edit on same owner", status=stale.status)

    def test_C02_mutex(self):
        for existing in (False, True):
            with profile() as root:
                a, b = store.ThemeSettings(), store.ThemeSettings()
                base = seed(a) if existing else a.load().state
                other = b.load().state
                entered, release = threading.Event(), threading.Event()
                result = []
                stage = store._stage
                def overlap(*args):
                    entered.set()
                    self.assertTrue(release.wait(4))
                    return stage(*args)
                with patch.object(store, "_stage", overlap):
                    writer = threading.Thread(target=lambda: result.append(change(a, base)))
                    writer.start()
                    try:
                        self.assertTrue(entered.wait(4))
                        start = time.monotonic()
                        busy = change(b, other, B)
                        elapsed = time.monotonic()-start
                    finally:
                        release.set()
                        writer.join(5)
                self.assertEqual((busy.status, busy.reason), ("rejected", "Settings busy"))
                self.assertLess(elapsed, 1)
                self.assertFalse(writer.is_alive())
                self.assertEqual(result[0].status, "committed")
                self.assertEqual(change(b, other, B).status, "conflict")
                self.assertEqual(change(b, b.load().state, B).status, "committed")
                record("C02", ["same process",existing], busy_ms=elapsed*1000)

    def test_C03_to_C06_receipt_suffix(self):
        with profile() as root:
            owner = store.ThemeSettings()
            base = seed(owner)
            real = os.replace
            heads = []
            def lose_reply(src, dst):
                real(src, dst)
                if dst.name == "themes.json":
                    heads.append(dst)
                    raise OSError("Simulated acknowledgement loss")
            with patch.object(os, "replace", lose_reply):
                failed = change(owner, base)
            self.assertEqual(failed.status, "unknown")
            self.assertEqual(len(heads), 1)
            self.assertEqual(change(owner, base).status, "unknown")
            before = files(root)
            op = failed.operation_id
            original = owner.lookup(op)
            self.assertEqual(original.status, "committed")
            self.assertEqual(original, owner.retry(op, base, A, base["custom"]))
            self.assertEqual(original, owner.lookup(op))
            self.assertEqual(original, store.ThemeSettings().lookup())
            self.assertEqual(files(root), before)
            record("C03", "lost ack", replacements=len(heads), before=digest(before),
                   after=digest(files(root)), receipt=original.receipt)

            def changed(evicted):
                for variant in ("selection", "name", "colour", "purpose", "base", "scope"):
                    records = deepcopy(base["custom"])
                    if variant == "name":
                        records[0]["name"] = "Other"
                    if variant == "colour":
                        records[0]["colours"]["accent"] = "#D44962"
                    prior = dict(base, revision=4) if variant == "base" else base
                    if variant == "scope":
                        prior = dict(base, scope="calendar")
                    result = owner.retry(op, prior, B if variant == "selection" else A,
                                         records, "selection" if variant == "purpose" else "edit")
                    self.assertEqual(result.status, "conflict")
                    record("C04", [variant, evicted], status=result.status)
                self.assertEqual(owner.lookup("not an ID").status, "unknown")
                self.assertEqual(owner.retry("1"*96, base, A, base["custom"]).status, "conflict")
                self.assertEqual(owner.lookup("b"*96).status, "unknown")

            changed(False)
            self.assertEqual(before, files(root))
            writer = store.ThemeSettings()
            state = writer.load().state
            for n in range(1, 17):
                state = change(writer, state, A if n % 2 == 0 else B).state
                if n in (1, 15, 16):
                    current = owner.lookup(op)
                    if n <= 15:
                        self.assertEqual(current.receipt, original.receipt)
                        self.assertEqual(current.state, state)
                    else:
                        self.assertEqual(current.status, "unknown")
                    record("C05" if n == 1 else "C06", n, old_receipt=current.receipt,
                           current=state["revision"], status=current.status)
            after = files(root)
            changed(True)
            self.assertEqual(owner.retry(op, base, A, base["custom"]).status, "unknown")
            self.assertEqual(after, files(root))
            last = writer.lookup()
            _, head, _, _ = paths(root)
            with patch.object(store, "_read", side_effect=PermissionError):
                self.assertEqual(writer.lookup(last.operation_id).status, "unknown")
            head.write_bytes(b"{}")
            self.assertEqual(writer.lookup(last.operation_id).status, "unknown")
            head.unlink()
            self.assertEqual(writer.lookup(last.operation_id).status, "unknown")

    def test_C07_final_authority(self):
        for existing in (False, True):
            with profile() as root:
                owner = store.ThemeSettings()
                base = seed(owner) if existing else owner.load().state
                _, head, _, _ = paths(root)
                prior = head.read_bytes() if existing else None
                real_stage = store._stage
                def revoke_before_publish(path, *args):
                    real_stage(path, *args)
                    if path.name == "themes.tmp":
                        owner.revoke()
                with patch.object(store, "_stage", revoke_before_publish):
                    result = change(owner, base)
                self.assertEqual(result.status, "recovery")
                self.assertEqual(head.read_bytes() if head.exists() else None, prior)
                self.assertEqual(store.ThemeSettings().load().status, "recovery")
                record("C07", [existing, "revoked after candidate head stage"], status=result.status)

    def test_C07_to_C09_fences(self):
        for existing in (True, False):
            with profile() as root:
                a = store.ThemeSettings()
                base = seed(a) if existing else a.load().state
                folder, head, marker, lock = paths(root)
                before = head.read_bytes() if existing else None
                old_replace = os.replace
                def revoke(src, dst):
                    old_replace(src, dst)
                    if dst == marker:
                        a.revoke()
                with patch.object(os, "replace", revoke):
                    failure = change(a, base)
                self.assertEqual(failure.status, "recovery")
                self.assertEqual(head.read_bytes() if existing else None, before)
                self.assertIsNone(a.lookup(failure.operation_id).state)
                new = store.ThemeSettings()
                fenced = files(root)
                self.assertEqual(new.load().status, "recovery")
                self.assertNotEqual(change(new, base, B).status, "committed")
                self.assertEqual(new.lookup(failure.operation_id).status, "unknown")
                self.assertEqual(files(root), fenced)
                record("C07", [existing,"revoked after intent"], before=digest(fenced),
                       after=digest(files(root)), result=failure.status)
        with profile() as root:
            a, b = store.ThemeSettings(), store.ThemeSettings()
            old = seed(a)
            committed = change(a, old)
            a.revoke()
            self.assertIsNone(a.lookup(committed.operation_id).state)
            self.assertEqual(b.lookup().receipt, committed.receipt)
            self.assertEqual(a.retry(committed.operation_id, old, A, old["custom"]).status, "conflict")
            self.assertEqual(a.retry(committed.operation_id, old, B, old["custom"]).status, "conflict")
            record("C07", "revoked after commit")
        for variant in ("fork", "generation", "scope", "profile"):
            with profile() as root:
                owner = store.ThemeSettings()
                verified = seed(owner)
                folder, head, marker, _ = paths(root)
                before = files(root)
                if variant == "profile":
                    with profile():
                        self.assertNotEqual(change(owner, verified).status, "committed")
                    self.assertEqual(files(root), before)
                elif variant == "scope":
                    with patch.object(owner, "_scope", "revoked"):
                        self.assertNotEqual(change(owner, verified).status, "committed")
                    self.assertEqual(files(root), before)
                else:
                    data, request = json.loads(head.read_bytes()), json.loads(marker.read_bytes())
                    item = data["receipts"][0]
                    if variant == "generation":
                        data["generation"] = item["generation"] = request["generation"] = "f"*32
                    else:
                        data["selected"] = B
                        payload = digest(["presentation.theme.write/v1", "theme-collection", "edit",
                                          None, 0, request["base"], B, data["custom"]])
                        item["payload"] = request["payload"] = payload
                        item["operation_id"] = request["operation_id"] = "a"*32+payload
                    item["digest"] = digest({k:v for k,v in data.items() if k not in ("checksum","receipts")})
                    head.write_bytes(sign(data))
                    marker.write_bytes(encoded(request))
                    self.assertEqual(store.ThemeSettings().load().status, "ready")
                    altered = files(root)
                    self.assertEqual(change(owner, verified).status, "conflict")
                    self.assertEqual(files(root), altered)
                record("C08", variant)
        for variant in ("clean", "interruption", "lock changed", "namespace changed", "orphan"):
            with profile() as root:
                a = store.ThemeSettings()
                state = a.load().state
                folder, head, marker, lock = paths(root)
                with inject_fault("themes", "open"):
                    result = change(a, state)
                self.assertEqual(result.status, "rejected")
                self.assertTrue(lock.exists() and not head.exists() and not marker.exists())
                lock_id = lock.stat().st_ino
                if variant == "interruption":
                    a = store.ThemeSettings()
                if variant == "lock changed":
                    lock.write_bytes(b"0")
                if variant == "namespace changed":
                    folder.rename(root / "Mairon/original")
                    folder.mkdir()
                    lock.write_bytes(b"1")
                if variant == "orphan":
                    marker.write_bytes(b"{}")
                before = files(root)
                attempt = change(a, state)
                if variant == "clean":
                    self.assertEqual(attempt.status, "committed")
                    self.assertEqual(lock.stat().st_ino, lock_id)
                    self.assertEqual(store.ThemeSettings().lookup().receipt, attempt.receipt)
                else:
                    self.assertEqual(a.load().status, "recovery")
                    self.assertNotEqual(attempt.status, "committed")
                    self.assertEqual(files(root), before)
                record("C09", variant, status=attempt.status, before=digest(before),
                       after=digest(files(root)))


@contextmanager
def inject_fault(target, fault):
    """Inject exactly once. Permit the owner's bounded abort cleanup to run."""
    attempts = []
    real_open, real_replace, real_fsync = Path.open, os.replace, os.fsync
    stage_fd = None

    def fail(which):
        if not attempts and fault == which:
            attempts.append(which)
            raise OSError(28 if which == "write" else 13, "synthetic I/O boundary")

    class Wrapper:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()

        def fileno(self):
            return self.stream.fileno()

        def write(self, data):
            fail("write")
            if fault == "short" and not attempts:
                attempts.append(fault)
                return self.stream.write(data[:-1])
            return self.stream.write(data)

        def flush(self):
            self.stream.flush()
            fail("flush")

        def close(self):
            self.stream.close()
            fail("close")

    def opened(path, mode="r", *args, **kwargs):
        nonlocal stage_fd
        if path.name == target+".tmp" and mode == "xb":
            fail("open")
            handle = Wrapper(real_open(path, mode, *args, **kwargs))
            stage_fd = handle.fileno()
            return handle
        return real_open(path, mode, *args, **kwargs)

    def replaced(src, dst):
        if dst.name == target+".json":
            fail("replace")
        return real_replace(src, dst)

    def synced(fd):
        if fd == stage_fd:
            fail("sync")
        return real_fsync(fd)

    with patch.object(Path, "open", opened), patch.object(os, "replace", replaced), \
            patch.object(os, "fsync", synced):
        yield attempts


if __name__ == "__main__":
    unittest.main(verbosity=2)
