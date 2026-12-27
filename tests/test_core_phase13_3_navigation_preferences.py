"""L01-L10. Synthetic navigation layout fixtures only.

The separate Windows supervisor exercises process contention, deliberate
interruption and fresh-reader checks. These unit tests never spawn a process.
"""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import sys
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import navigation_preferences as nav
import theme_settings as theme
from test_core_phase10_6_3_1_resizable_sidebar import _load_pure_sidebar_helpers
from test_core_phase13_2_theme_settings import files, profile, seed


def canonical(doc):
    return json.dumps(doc, separators=(",", ":"), sort_keys=True).encode("ascii")


def sign(data):
    body = {key: value for key, value in data.items() if key != "checksum"}
    return canonical(dict(body, checksum=sha256(canonical(body)).hexdigest()))


def evidence(case, variant, **fields):
    print("NAVIGATION", json.dumps(dict(case=case, variant=variant, pid=os.getpid(),
                                        tick=time.monotonic_ns(), **fields), sort_keys=True))


def paths(root):
    folder = root / "Mairon/presentation"
    return folder, folder / "navigation.json", folder / "navigation.tmp"


def opened(existing):
    owner = nav.NavigationPreferences()
    assert owner.load().status == "default"
    if existing:
        assert owner.save(16).status == "saved"
    return owner


def after_conflict(root, existing, variant):
    """Hold the verified conflicting head apart from the user's admitted base."""
    owner = opened(existing)
    other = nav.NavigationPreferences()
    assert other.load().can_save
    base = owner._base
    _, head, stage = paths(root)
    winner = other.save(7)
    assert winner.status == "saved"
    initial = files(root)
    conflict = owner.save(3)
    assert conflict.status == "conflict" and not conflict.can_save
    assert conflict.revision == winner.revision and conflict.expanded == 7
    assert owner._base == base and not owner.save(3).can_save
    assert files(root) == initial and not stage.exists()
    doc = json.loads(head.read_bytes())
    if variant == "missing":
        head.unlink()
    elif variant == "generation":
        doc["generation"] = ("1" if doc["generation"][0] == "0" else "0") + doc["generation"][1:]
        head.write_bytes(sign(doc))
    elif variant == "fork":
        head.write_bytes(sign(dict(doc, expanded=21)))
    elif variant == "replacement":
        head.rename(head.with_name("retained-winner"))
        head.write_bytes(sign(doc))
    elif variant == "successor":
        winner = other.save(19)
        assert winner.status == "saved"
    else:
        assert variant == "reload"
    before = files(root)
    seen = owner.load()
    assert files(root) == before
    healthy = variant in ("reload", "successor")
    if healthy:
        assert seen.status == "loaded" and seen.can_save
        assert (seen.revision, seen.expanded) == (winner.revision, winner.expanded)
        saved = owner.save(3)
        assert saved.status == "saved" and saved.revision == winner.revision + 1
        assert saved.expanded == 3
        assert json.loads(head.read_bytes())["generation"] == doc["generation"]
    elif not seen.can_save:
        assert seen.status == "recovery" and owner._base == base
        assert not owner.save(3).can_save and not owner.load().can_save
        assert files(root) == before
    evidence("L06", ["after conflict", existing, variant],
             conflict_revision=conflict.revision, conflict_writable=conflict.can_save,
             status=seen.status, revision=seen.revision, writable=seen.can_save,
             expected_writable=healthy, prior=initial, external=before, final=files(root))
    return seen.can_save == healthy


@contextmanager
def fault_at(point):
    real_open, real_sync, real_replace = Path.open, os.fsync, os.replace
    calls = []
    committed = False

    def fail(name):
        if point == name and not calls:
            calls.append(name)
            raise OSError(28 if point == "full" else 13, "synthetic denied publication")

    class Stage:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.handle.close()
            fail("close")

        def fileno(self):
            return self.handle.fileno()

        def write(self, data):
            fail("full")
            if point == "short":
                calls.append("short")
                return self.handle.write(data[:-1])
            return self.handle.write(data)

        def flush(self):
            self.handle.flush()
            fail("flush")

    def opener(path, mode="r", *args, **kwargs):
        if path.name == "navigation.tmp" and mode == "xb":
            fail("open")
            return Stage(real_open(path, mode, *args, **kwargs))
        if committed and path.name == "navigation.json" and mode == "rb":
            fail("verification")
        return real_open(path, mode, *args, **kwargs)

    def sync(fd):
        fail("sync")
        return real_sync(fd)

    def replace(src, dst):
        nonlocal committed
        assert dst.name == "navigation.json"
        fail("rename")
        real_replace(src, dst)
        committed = True
        fail("lost")

    with patch.object(Path, "open", opener), patch.object(os, "fsync", sync), \
            patch.object(os, "replace", replace):
        yield calls


class NavigationCases(unittest.TestCase):
    def test_L01_absent_existing_independent(self):
        for kind in ("missing", "empty", "legacy", "theme"):
            with profile() as root:
                folder, _, _ = paths(root)
                if kind != "missing":
                    folder.mkdir(parents=True)
                if kind in ("legacy", "theme"):
                    (root / "Mairon/desktop_ui_state.json").write_bytes(b'{"sidebar_width":312}')
                if kind == "theme":
                    seed(theme.ThemeSettings())
                before = files(root)
                owner = nav.NavigationPreferences()
                self.assertEqual(owner.save(2).status, "rejected")
                for _ in range(2):
                    result = owner.load()
                    self.assertEqual((result.status, result.expanded, result.revision),
                                     ("default", 4, 0))
                    self.assertTrue(result.can_save)
                    self.assertEqual(before, files(root))
                    self.assertEqual(folder.exists(), kind != "missing")
                evidence("L01", kind, before=before, after=files(root))
        with profile() as root:
            os.environ["LOCALAPPDATA"] = str(root / "missing")
            self.assertEqual(nav.NavigationPreferences().load().status, "unavailable")
            self.assertFalse((root / "missing").exists())
            del os.environ["LOCALAPPDATA"]
            self.assertEqual(nav.NavigationPreferences().load().status, "unavailable")
            evidence("L01", "authority missing")

    def test_L02_every_mask(self):
        with profile() as root:
            owner = opened(False)
            _, head, stage = paths(root)
            generation, tokens = None, set()
            for mask in range(32):
                result = owner.save(mask)
                self.assertEqual((result.status, result.expanded, result.revision),
                                 ("saved", mask, mask + 1))
                raw = head.read_bytes()
                doc = json.loads(raw)
                self.assertEqual(set(doc), {"schema", "revision", "generation", "checksum",
                                            "expanded", "operation"})
                self.assertEqual((doc["schema"], doc["expanded"], doc["revision"]),
                                 (1, mask, mask + 1))
                self.assertEqual(sign(doc), raw)
                self.assertLessEqual(len(raw), 512)
                self.assertFalse(stage.exists())
                generation = generation or doc["generation"]
                self.assertEqual(generation, doc["generation"])
                self.assertRegex(generation, "^[0-9a-f]{32}$")
                self.assertRegex(doc["operation"], "^[0-9a-f]{32}$")
                self.assertNotIn(doc["operation"], tokens)
                tokens.add(doc["operation"])
                before = files(root)
                reader = nav.NavigationPreferences()
                current = reader.load()
                self.assertEqual((current.status, current.expanded, current.revision),
                                 ("loaded", mask, mask + 1))
                self.assertEqual(reader.save(mask).status, "unchanged")
                self.assertEqual(before, files(root))
                evidence("L02", mask, head=doc, no_op=True, length=len(raw))
            for invalid in (False, True, -1, 32, None, 1.0, "0", {}, []):
                self.assertEqual(owner.save(invalid).status, "rejected")
                self.assertEqual(before, files(root))

    def test_L03_format_and_size_fences(self):
        with profile() as root:
            opened(True)
            _, head, _ = paths(root)
            raw = head.read_bytes()
            data = json.loads(raw)
            bad = {f"field_{name}": sign(dict(data, **{name: value})) for name, value in (
                ("schema", 2), ("revision", 2 ** 63), ("expanded", 32), ("nested", [[1]]),
                ("generation", "B"*32), ("operation", "0"*33), ("unknown", "value"))}
            bad.update(empty=b"", bool_revision=sign(dict(data, revision=True)),
                       bool_schema=sign(dict(data, schema=True)),
                       zero=sign(dict(data, revision=0)), minus=sign(dict(data, expanded=-1)),
                       missing=sign({k: v for k, v in data.items() if k != "expanded"}),
                       string=sign(dict(data, expanded="1")), boolean=sign(dict(data, expanded=True)),
                       fraction=sign(dict(data, revision=1.0)),
                       checksum=canonical(dict(data, checksum="0"*64)),
                       duplicate=b'{"expanded":16,' + raw[1:], truncated=raw[:-1], utf8=b"{\xff}",
                       bom=b"\xef\xbb\xbf" + raw, trailing=raw + b"{}", spaces=raw + b"\r\n",
                       huge=b'{"revision":'+b"0"*490+b"}", depth=b"["*230+b"]"*230)
            for size in (511, 512, 513, 65536):
                bad[str(size)] = raw.ljust(size)
            real = Path.open
            for label, broken in bad.items():
                head.write_bytes(broken)
                before = files(root)
                owner = nav.NavigationPreferences()
                lengths = []

                class Reader:
                    def __enter__(self):
                        return self

                    def __exit__(self, *exc):
                        self.f.close()

                    def fileno(self):
                        return self.f.fileno()

                    def read(self, length=-1):
                        lengths.append(length)
                        return self.f.read(length)

                def observe(path, mode="r", *args, **kwargs):
                    stream = real(path, mode, *args, **kwargs)
                    if path == head and mode == "rb":
                        wrapped = Reader()
                        wrapped.f = stream
                        return wrapped
                    return stream
                with patch.object(Path, "open", observe):
                    self.assertEqual(owner.load().status, "recovery", label)
                    self.assertFalse(owner.save(1).can_save)
                self.assertEqual(lengths, [513])
                self.assertEqual(before, files(root))
                evidence("L03", label, length=len(broken), requests=lengths, intact=True)
            head.write_bytes(sign(dict(data, revision=2**63-1)))
            fresh = nav.NavigationPreferences()
            self.assertFalse(fresh.load().can_save)
            before = files(root)
            self.assertEqual(fresh.save(1).status, "rejected")
            self.assertEqual(files(root), before)
            evidence("L03", "revision exhausted")

    def test_L04_authority_and_identity(self):
        for bad in ("", "relative", "C:alias", r"\\host\share", r"\\?\C:\device",
                    r"C:\foo.\alias", r"C:\folder\..\target", r"C:\NUL", r"C:\ads:foo"):
            with self.assertRaises(ValueError):
                nav._profile(bad)
        evidence("L04", "lexical aliases", count=9)
        with profile() as root:
            owner = opened(True)
            folder, head, stage = paths(root)
            original = head.read_bytes()
            before = files(root)
            original_lstat = os.lstat
            mode = head.stat().st_mode
            for variant in ("link", "reparse"):
                def invalid(path, *args, **kwargs):
                    if Path(path) == head:
                        return SimpleNamespace(st_file_attributes=(stat.FILE_ATTRIBUTE_REPARSE_POINT
                            if variant == "reparse" else 0), st_nlink=2, st_mode=mode)
                    return original_lstat(path, *args, **kwargs)
                with patch.object(os, "lstat", invalid):
                    self.assertEqual(nav.NavigationPreferences().load().status, "recovery")
                self.assertEqual(before, files(root))
                evidence("L04", variant, unchanged=True)
            with patch.object(theme, "_acl", side_effect=ValueError("unexpected grant")) as acl:
                self.assertEqual(nav.NavigationPreferences().load().status, "recovery")
                self.assertTrue(acl.called)
            self.assertEqual(before, files(root))
            with patch.object(nav, "_current_sid", return_value=b"unexpected"), \
                    patch.object(theme, "_acl", return_value=None):
                self.assertEqual(owner.save(3).status, "recovery")
            self.assertEqual(before, files(root))
            evidence("L04", "grant and changed actor")
            opened_reader = nav.NavigationPreferences()
            self.assertEqual(opened_reader.load().status, "loaded")
            with profile():
                self.assertEqual(opened_reader.save(9).status, "recovery")
            self.assertEqual(files(root), before)
            side = folder / "fixture-handle"
            side.write_bytes(b"foreign")
            real_open = Path.open

            def swap(path, mode="r", *args, **kwargs):
                return real_open(side if path == head else path, mode, *args, **kwargs)
            with patch.object(Path, "open", swap):
                self.assertEqual(nav.NavigationPreferences().load().status, "recovery")
            self.assertEqual(head.read_bytes(), original)
            self.assertEqual(side.read_bytes(), b"foreign")
            evidence("L04", "changed root and mismatched native handle")
            guard = nav.NavigationPreferences()
            self.assertEqual(guard.load().status, "loaded")
            folder.rename(folder.with_name("moved"))
            folder.mkdir()
            self.assertEqual(guard.save(8).status, "recovery")
            self.assertFalse(head.exists() or stage.exists())
            evidence("L04", "directory replacement")

    def test_L04_prepublication_change(self):
        for scenario in ("revocation", "swap", "head-change"):
            with profile() as root:
                owner = opened(True)
                folder, head, stage = paths(root)
                original = head.read_bytes()
                observe = owner._observe
                changed = []

                def inject(reservation=None, expected_stage=None):
                    if expected_stage is not None:
                        changed.append(scenario)
                        if scenario == "revocation":
                            owner.revoke()
                        elif scenario == "swap":
                            stage.rename(folder / "saved-original")
                            stage.write_bytes(b"foreign")
                        else:
                            head.write_bytes(b"competing value")
                    return observe(reservation, expected_stage)

                with patch.object(owner, "_observe", inject):
                    self.assertEqual(owner.save(8).status, "recovery")
                self.assertEqual(changed, [scenario])
                self.assertEqual(head.read_bytes(), b"competing value" if scenario == "head-change"
                                 else original)
                self.assertTrue(stage.is_file())
                if scenario == "swap":
                    self.assertEqual(stage.read_bytes(), b"foreign")
                before = files(root)
                self.assertEqual(nav.NavigationPreferences().load().status, "recovery")
                self.assertEqual(before, files(root))
                evidence("L04", scenario, files=before)


    def test_L05_failures_and_known_abort(self):
        with profile() as root:
            owner = opened(False)
            with patch.object(Path, "mkdir", side_effect=PermissionError) as denied:
                self.assertEqual(owner.save(1).status, "rejected")
                self.assertTrue(denied.called)
            self.assertFalse((root / "Mairon").exists())
            evidence("L05", "directory denied")
        for existing in (False, True):
            for point in ("open", "full", "short", "flush", "sync", "close", "rename",
                          "verification", "lost"):
                with profile() as root:
                    owner = opened(existing)
                    _, head, stage = paths(root)
                    before = files(root)
                    with fault_at(point) as calls:
                        result = owner.save(31)
                    self.assertEqual(calls, [point])
                    self.assertFalse(stage.exists())
                    after = files(root)
                    if point in ("verification", "lost"):
                        self.assertEqual(result.status, "unknown")
                        self.assertTrue(result.can_check and not result.can_save)
                        self.assertEqual(json.loads(head.read_bytes())["expanded"], 31)
                        verified = owner.check()
                        self.assertEqual((verified.status, verified.revision),
                                         ("saved", int(existing) + 1))
                        self.assertEqual(files(root), after)
                    else:
                        self.assertEqual(result.status, "rejected", (point, result))
                        self.assertTrue(result.can_save)
                        self.assertEqual(before, after)
                        self.assertEqual(owner.save(30).status, "saved")
                    evidence("L05", [existing, point], before=before, after=after,
                             status=result.status)
        with profile() as root:
            owner = opened(True)
            _, head, _ = paths(root)
            before = files(root)
            with head.open("rb"):
                self.assertEqual(owner.save(8).status, "rejected")
            self.assertEqual(before, files(root))
            evidence("L05", "native reader sharing violation", unchanged=True)

    def test_L06_conflict_and_fork(self):
        for existing in (False, True):
            for first, second in ((1, 2), (2, 1), (1, 1)):
                with profile() as root:
                    a, b = opened(existing), nav.NavigationPreferences()
                    self.assertTrue(b.load().can_save)
                    self.assertEqual(a.save(first).status, "saved")
                    before = files(root)
                    self.assertEqual(b.save(second).status, "conflict")
                    self.assertFalse(b.save(second).can_save)
                    self.assertEqual(before, files(root))
                    self.assertEqual(b.load().expanded, first)
                    self.assertEqual(b.save(second).status,
                                     "unchanged" if first == second else "saved")
                    evidence("L06", [existing, first, second], outcomes=["saved", "conflict"])
        for variant in ("missing", "fork", "generation", "identity"):
            with profile() as root:
                owner = opened(True)
                _, head, _ = paths(root)
                data = json.loads(head.read_bytes())
                if variant == "missing":
                    head.unlink()
                elif variant == "identity":
                    head.rename(head.with_name("retired"))
                    head.write_bytes(sign(data))
                else:
                    if variant == "fork":
                        data["expanded"] = 15
                    else:
                        data["generation"] = "7"*32
                        data["operation"] = "c"*32
                        data["revision"] += 1
                    head.write_bytes(sign(data))
                before = files(root)
                self.assertEqual(owner.save(2).status, "recovery")
                self.assertFalse(owner.load().can_save)
                self.assertEqual(before, files(root))
                evidence("L06", variant, files=before)

    def test_L06_verified_conflict_before_reload(self):
        for existing in (False, True):
            for variant in ("missing", "generation", "fork", "replacement", "reload", "successor"):
                with self.subTest(existing=existing, variant=variant), profile() as root:
                    self.assertTrue(after_conflict(root, existing, variant))

    def test_L07_abandoned_stages(self):
        for existing in (False, True):
            with profile() as root:
                owner = opened(existing)
                folder, _, stage = paths(root)
                folder.mkdir(exist_ok=True, parents=True)
                stage.write_bytes(b"interrupted")
                before = files(root)
                self.assertEqual(owner.save(1).status, "recovery")
                for reader in (owner, nav.NavigationPreferences()):
                    self.assertEqual(reader.load().status, "recovery")
                    self.assertFalse(reader.save(3).can_save)
                    self.assertEqual(before, files(root))
                evidence("L07", ["abandoned", existing], files=before)

    def test_L08_latest_head_and_replays(self):
        for variant in ("same", "check", "other-token", "overtaken", "missing", "unreadable"):
            with profile() as root:
                owner = opened(True)
                _, head, _ = paths(root)
                with fault_at("lost") as attempts:
                    result = owner.save(11)
                self.assertEqual(attempts, ["lost"])
                self.assertEqual(result.status, "unknown")
                prior = files(root)
                self.assertEqual(owner.save(12).status, "rejected")
                self.assertEqual(owner.load().status, "unknown")
                self.assertEqual(prior, files(root))
                saved = head.read_bytes()
                if variant == "other-token":
                    head.write_bytes(sign(dict(json.loads(saved), operation="1"*32)))
                if variant == "overtaken":
                    other = nav.NavigationPreferences()
                    self.assertEqual(other.load().status, "loaded")
                    self.assertEqual(other.save(9).status, "saved")
                    self.assertEqual(other.save(11).status, "saved")
                if variant == "missing":
                    head.unlink()
                current = files(root)
                with patch.object(os, "replace", side_effect=AssertionError("unwanted repeat")):
                    if variant == "unreadable":
                        with patch.object(nav, "_read", side_effect=PermissionError):
                            after = owner.check()
                    elif variant == "check":
                        after = owner.check()
                    else:
                        after = owner.save(11)
                self.assertEqual(current, files(root))
                if variant in ("same", "check"):
                    self.assertEqual((after.status, after.expanded, after.revision),
                                     ("saved", 11, 2))
                    self.assertTrue(after.can_save and not after.can_check)
                else:
                    self.assertEqual(after.status, "unknown")
                    self.assertFalse(after.can_save)
                    self.assertTrue(after.can_check)
                    if variant == "overtaken":
                        self.assertEqual(after.revision, 4)
                    if variant == "unreadable":
                        self.assertEqual(owner.check().status, "saved")
                    if variant == "other-token":
                        head.write_bytes(saved)
                        self.assertEqual(owner.check().status, "unknown")
                evidence("L08", variant, after=after.status, current=current,
                         expanded=after.expanded, revision=after.revision)

    def test_L09_worker_admission_and_close(self):
        def reply(worker):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                item = worker.poll()
                if item is not None:
                    return item
                time.sleep(.005)
            self.fail("no layout worker result")

        with profile() as root:
            worker = nav.NavigationWorker()
            try:
                self.assertFalse(worker.submit("unsupported"))
                self.assertFalse(worker.submit("save", True))
                self.assertFalse(worker.submit("load", 4))
                self.assertTrue(worker.submit("load"))
                self.assertFalse(worker.submit("load"))
                self.assertEqual(reply(worker).status, "default")
                self.assertEqual(files(root), {})
                self.assertTrue(worker.submit("save", 7))
                self.assertFalse(worker.submit("save", 7))
                self.assertFalse(worker.submit("save", 8))
                self.assertEqual(reply(worker).status, "saved")
                self.assertIsNone(worker.poll())
            finally:
                worker.close()
                worker._thread.join(10)
            self.assertFalse(worker._thread.is_alive())
            self.assertFalse(worker.submit("save", 2))
            self.assertEqual(nav.NavigationPreferences().load().revision, 1)
            evidence("L09", "one admission", files=files(root))

        for delayed in ("load", "save"):
            with profile() as root:
                started, go = Event(), Event()
                original = getattr(nav.NavigationPreferences, delayed)

                def hold(*args):
                    started.set()
                    assert go.wait(10)
                    return original(*args)
                with patch.object(nav.NavigationPreferences, delayed, hold):
                    worker = nav.NavigationWorker()
                    try:
                        self.assertTrue(worker.submit("load"))
                        if delayed == "save":
                            self.assertEqual(reply(worker).status, "default")
                            self.assertTrue(worker.submit("save", 23))
                        self.assertTrue(started.wait(10))
                        self.assertIsNone(worker.poll())
                        worker.close()
                        worker.close()
                        self.assertFalse(worker.submit("save", 14))
                    finally:
                        worker.close()
                        go.set()
                        worker._thread.join(10)
                self.assertFalse(worker._thread.is_alive())
                self.assertIsNone(worker.poll())
                result = nav.NavigationPreferences().load()
                self.assertEqual((result.expanded, result.revision),
                                 (23, 1) if delayed == "save" else (4, 0))
                evidence("L09", ["closed before reply", delayed], files=files(root))

    def test_L10_independent_publications(self):
        desktop = Path(__file__).resolve().parents[1] / "src/desktop_app.py"
        helpers = _load_pure_sidebar_helpers(desktop.read_text(encoding="utf8"), str(desktop))
        with profile() as root:
            owner = opened(False)
            folder, head, stage = paths(root)
            sidebar = root / "Mairon/desktop_ui_state.json"
            sidebar.parent.mkdir()
            sidebar.write_bytes(b'{"sidebar_width":230,"fixture":"preserve"}')
            theme_owner = theme.ThemeSettings()
            saved = []
            observe = owner._observe

            def interleave(reservation=None, expected_stage=None):
                if expected_stage is not None:
                    before_stage = stage.read_bytes()
                    saved.append(seed(theme_owner))
                    helpers["_save_sidebar_width"](320, sidebar)
                    self.assertEqual(before_stage, stage.read_bytes())
                return observe(reservation, expected_stage)

            with patch.object(owner, "_observe", interleave):
                self.assertEqual(owner.save(27).status, "saved")
            self.assertEqual(len(saved), 1)
            self.assertEqual(theme.ThemeSettings().load().state, saved[0])
            self.assertEqual(nav.NavigationPreferences().load().expanded, 27)
            self.assertEqual(json.loads(sidebar.read_bytes()),
                             dict(sidebar_width=320, fixture="preserve"))
            before = files(folder)
            helpers["_save_sidebar_width"](220, sidebar)
            self.assertEqual(before, files(folder))
            self.assertEqual(helpers["_load_sidebar_width"](sidebar), 220)
            old_head = head.read_bytes()
            stage.write_bytes(b"uncertain")
            whole = files(root)
            self.assertEqual(theme.ThemeSettings().load().state, saved[0])
            self.assertEqual(nav.NavigationPreferences().load().status, "recovery")
            self.assertEqual(head.read_bytes(), old_head)
            self.assertEqual(whole, files(root))
            evidence("L10", "interleaved first theme and width", before=whole, after=files(root))


if __name__ == "__main__":
    unittest.main(verbosity=2)
