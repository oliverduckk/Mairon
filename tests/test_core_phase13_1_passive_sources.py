"""CC01 / T6: repeated real projection and desktop callbacks under recording traps."""
import json
import sqlite3
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
sys.dont_write_bytecode = True

import phase13_1_fixtures as fx


class Recorder:
    """Tk calls are recorded in memory. The separate desktop test exercises actual Tk."""
    def __init__(self):
        self.pending = {}
        self.text = ""
        self.calls = self.peak = 0

    def after(self, delay, callback):
        self.calls += 1
        self.pending[self.calls] = callback
        self.peak = max(self.peak, len(self.pending))
        assert self.peak <= 1
        return self.calls

    def after_cancel(self, key):
        self.pending.pop(key, None)

    def drain(self):
        for _ in range(150):
            if not self.pending:
                return
            self.pending.pop(next(iter(self.pending)))()
        raise AssertionError("unbounded scheduled work")

    def config(self, **properties):
        if "text" in properties:
            self.text = properties["text"]

    def delete(self, start, end):
        self.text = ""

    def insert(self, index, text):
        self.text = text


def desktop(modules, bound):
    cls = modules.ui.MaironDesktopApp
    obj = cls.__new__(cls)
    obj.root = Recorder()
    obj.current_session_id = "a" * 32 if bound else None
    obj.application = None
    if bound:
        # Existing APP identity, but no constructor, .env, provider or session creation.
        app = modules.app.MaironApplication.__new__(modules.app.MaironApplication)
        app.session_id = obj.current_session_id
        app.local_state = [{"role": "user", "content": fx.CANARY}]
        app.cloud_state = None
        app.workflow_state = {"turn": 1}
        app.last_user_input = app.last_assistant_answer = fx.CANARY
        app._pending = None
        app._pending_history_records = {"receipt": {"session_id": app.session_id}}
        app._delivery_projected = {"marker"}
        app._delivery_notified = {"marker"}
        app._research_delivery_consumer_id = "fixture"
        obj.application = app
    obj.busy = obj.pending_approval = obj.voice_recording = obj.speaking = False
    obj._init_diagnostics()
    obj.diagnostics_event_text = Recorder()
    obj.timing_label = Recorder()
    if bound:
        obj._bind_diagnostics(dict(local_model="qwen3.5:9b", cloud_available=False,
                                   session_id=obj.current_session_id, pending_approval=None))
    return obj


def interaction_state(obj):
    app = obj.application
    facts = [obj.current_session_id, obj.busy, obj.pending_approval, obj.voice_recording, obj.speaking]
    if app is not None:
        facts.extend([app.session_id, app._pending, app.last_user_input, app.last_assistant_answer,
                      app.local_state, app.cloud_state, app.workflow_state, app._pending_history_records,
                      sorted(app._delivery_projected), sorted(app._delivery_notified),
                      app._research_delivery_consumer_id])
    return fx.digest(facts)


def calibrate(modules):
    app = modules.app.MaironApplication.__new__(modules.app.MaironApplication)
    with fx.armed(modules) as (attempts, bindings):
        # Every target here has already been replaced by a synthetic rejection.
        for owner, name in bindings:
            try:
                getattr(owner, name)()
            except fx.Denied:
                pass
            else:
                raise AssertionError("silent guard")
        assert sum(attempts.count.values()) == len(bindings)
        try:
            __import__("application_service")
        except fx.Denied:
            pass
        assert attempts.count["import"] == 1
        for event in ("open", "sqlite3.connect", "winreg.OpenKey", "socket.connect", "os.mkdir",
                      "os.replace", "os.remove", "subprocess.Popen", "webbrowser.open"):
            baseline = sum(attempts.count.values())
            try:
                attempts.audit(event, ())
            except fx.Denied:
                pass
            assert sum(attempts.count.values()) == baseline + 1
        app.event_sink = attempts.trap("caught_by_service")
        app._emit_event("synthetic")
        assert attempts.count["caught_by_service"] == 1
        for family in ("file", "sqlite3", "import", "credential", "environment", "client", "agent",
                       "active_ui", "application", "core", "memory", "personal", "provider", "network",
                       "tool", "history", "research", "thread", "process", "settings", "clipboard"):
            assert attempts.count[family] > 0, family
    fx.report("S06", calibration=dict(attempts.count), aliases=len(bindings))


def exercise(obj, pure, *, bound):
    assert not obj.diagnostics_visible
    obj._set_diagnostics_visible(True)
    obj.root.drain()
    sizes = []
    for _ in range(2):
        obj._render_diagnostics_panel()
        obj.root.drain()
        view = obj.diagnostics_event_text.text
        assert all(key in view for key in ("Overview", "Last Response", "Recorded Diagnostics",
                                            "Saved research", "Saved history", "unavailable"))
        assert fx.CANARY not in view and "callback" not in view.lower()
        assert ("No measured answers this visit" if bound else "Timings unavailable") in view
        # Fixed categories only. No chat search, owner lookup or schema probe.
        query = pure.Projection(pure.Overview(), pure.Window() if bound else None, pure.now())
        for _ in range(100):
            if query.advance():
                break
        payload, _ = query.finish(pure.now())
        sizes.append(len(payload))
        result = json.loads(payload)
        assert datetime.fromisoformat(result["projected_at_utc"]).tzinfo is not None
        assert len(result["rows"]) <= 100 and len(payload) <= 262144
        assert result["coverage"]["state"] == ("empty" if bound else "unavailable")
        for name in ("Saved research", "Saved history"):
            row, = [r for r in result["rows"] if r["category"] == name]
            assert row["availability"] == "unavailable" and row["reason"] == "source_not_admitted"
    obj._set_diagnostics_visible(False)
    obj.root.drain()
    obj.root.drain()
    assert not obj.root.pending and not obj.diagnostics_visible
    return sizes


def pure_reasons(pure):
    for reason in ("missing", "legacy", "corrupt", "unreadable", "busy", "oversize", "changed", "incompatible"):
        assert pure.unavailable(reason) == dict(availability="unavailable", freshness="unknown", reason=reason)
    window = pure.Window()
    stamp = pure.now()
    assert not window.admit(pure.Answer(stamp, "text", "Core", 0., version=0), stamp)
    assert window.reason == "legacy" and not window.timings and window.latest is None
    fx.report("S03", supplied_v0=window.reason, typed_reasons=8, disk_classification=False)


def domain(paths, scratch):
    """Measure schema and rows on separate clones only after all writers have closed."""
    records = {}
    for db in (paths.chat, paths.journal, paths.memory, paths.jobs):
        if not db.exists():
            continue
        assert not db.with_name(db.name + "-wal").exists()
        copy = scratch / db.name
        copy.write_bytes(db.read_bytes())
        with fx.database(copy) as conn:
            schema = conn.execute("SELECT type,name,sql FROM sqlite_schema ORDER BY name").fetchall()
            records[db.name] = {"schema": fx.digest(schema), "indexes": sorted(
                name for kind, name, _ in schema if kind == "index")}
            for kind, name, _ in schema:
                if kind != "table":
                    continue
                assert name.isidentifier()
                rows = conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
                records[name] = {"rows": len(rows), "digest": fx.digest(rows)}
            if db == paths.jobs and "research_jobs" in records:
                conn.row_factory = sqlite3.Row
                state = {}
                for row in conn.execute("SELECT * FROM research_jobs ORDER BY id LIMIT 8"):
                    if row["id"].isdigit():
                        continue
                    state[row["id"]] = {key: row[key] for key in row.keys() if key in {
                        "status", "lease_owner", "lease_expires_at", "attempt_count", "resume_automatically",
                        "delivery_status", "delivery_claim_owner", "delivery_claim_expires_at",
                        "delivery_attempt_count", "delivered_at", "delivered_session_id"}}
                    state[row["id"]].update(checkpoint=fx.digest(row["checkpoint_json"]),
                                            result=fx.digest(row["result_json"]))
                records["job_state"] = state
    for file in (paths.social, paths.opinion):
        if file.exists():
            records[file.name] = fx.digest(json.loads(file.read_text(encoding="utf-8")))
    return records


def sacrificial_twin(modules, root, *, legacy):
    """Confirm the dangerous paths really can promote, resume, requeue or save."""
    with fx.redirect(modules, root) as paths:
        if legacy:
            fx.legacy_stores(paths)
        else:
            fx.current_stores(modules, paths)
        before = fx.filesystem(root)
        modules.jobs.initialise_research_job_store()
        result = {r["id"]: r for r in modules.jobs.list_research_jobs()}
        assert result["resume"]["resume_automatically"]
        assert result["cap"]["checkpoint"]["next_stage"] == "final_synthesis"
        assert result["repair"]["checkpoint"]["next_stage"] == "final_synthesis_repair"
        assert result["pending"]["delivery_status"] == "pending"
        assert result["held"]["delivery_status"] == ("pending" if legacy else "claimed")
        if legacy:
            modules.journal.initialise_journal()
            modules.chat.initialise_chat_sessions()
            assert before != fx.filesystem(root)
            fx.report("S03", twin="migration", verified_report_became_pending=True)
            return
        with patch.object(modules.pref, "set_user_preference",
                          wraps=modules.pref.set_user_preference) as setter:
            for name in ("books", "games"):
                assert modules.pref.recover_user_preference_from_journal(f"What are my top 2 {name}?")
            assert setter.call_count == 2
            assert "context" in setter.call_args.kwargs["source_kind"]
        subject = modules.opinion.classify_opinion_subject(fx.OPINION_QUERY, media_title="Silver Aster")
        assert subject and modules.opinion.get_opinion_entry(subject) is None
        entry = modules.opinion.get_or_recover_opinion_entry(fx.OPINION_QUERY, subject)
        assert entry and entry["source"] == "conversation_journal_recovery"
        assert modules.opinion.get_opinion_entry(subject) is not None
        social = modules.social
        with patch.object(social, "_save_state", wraps=social._save_state) as save, \
                patch.object(social._rng, "random", return_value=1.0) as probability:
            assert social.select_callback_candidate() is None
            assert save.call_count == probability.call_count == 1
            probability.return_value = 0.0
            selected = social.select_callback_candidate()
            assert selected and selected["event_id"] == "eligible"
            response = "Unrelated synthetic answer."
            assert selected["source_excerpt"] not in response
            social.record_accepted_relationship_response(response, {"callback_candidate": selected})
            updated = social._load_state()
            assert updated["recent_events"][0]["usage_count"] == 1
        assert before != fx.filesystem(root)
        fx.report("S04", twin="active", preference_promotions=2, opinion_promotions=1,
                  selected=True, supplied=True, counter_after_unused=1, causal_use="unknown",
                  social_saves=save.call_count, resume=True, repair=True, delivery_pending=True)


@contextmanager
def deny_access(attempts):
    """Simulate denied file and database reads without editing native ACLs."""
    def refuse(*args, **kwargs):
        attempts.count["permission_denied"] += 1
        raise PermissionError("synthetic")
    with patch.object(Path, "open", refuse), patch.object(sqlite3, "connect", refuse):
        yield


def owner_state(owner, kind):
    query = ("SELECT * FROM research_jobs ORDER BY rowid" if kind == "wal"
             else "SELECT * FROM chat_sessions ORDER BY rowid")
    schema = owner.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall()
    return fx.digest((schema, owner.execute(query).fetchall()))


def build(modules, paths, kind, stack):
    if kind == "missing":
        assert not paths.root.exists()
    elif kind == "absent":
        paths.private.mkdir(parents=True)
    elif kind == "legacy":
        fx.legacy_stores(paths)
    elif kind == "oversized":
        fx.oversized_stores(modules, paths)
    elif kind in {"truncated", "invalid", "incompatible"}:
        paths.private.mkdir(parents=True)
        for db in (paths.chat, paths.journal, paths.jobs, paths.memory):
            if kind == "incompatible":
                with fx.database(db) as conn:
                    conn.execute("CREATE TABLE future_shape (payload BLOB)")
                    conn.execute("PRAGMA user_version=99")
            else:
                db.write_bytes(b"SQLite format 3\0" if kind == "truncated" else b"invalid synthetic schema")
        if kind == "incompatible":
            paths.opinion.write_bytes(b'{"version":99,"opinions":[]}')
            paths.social.write_bytes(b'{"version":99,"recent_events":{}}')
        else:
            paths.opinion.write_bytes(b"{")
            paths.social.write_bytes(b"[]")
    else:
        fx.current_stores(modules, paths, populated=kind != "empty")
        if kind in {"locked", "wal", "rollback"}:
            target = paths.jobs if kind == "wal" else paths.chat
            owner = stack.enter_context(fx.database(target))
            mode = owner.execute("PRAGMA journal_mode").fetchone()[0]
            assert mode == ("wal" if kind == "wal" else "delete")
            if kind == "wal":
                owner.execute("UPDATE research_jobs SET attempt_count=attempt_count+1 WHERE id='expired'")
                owner.commit()
                assert target.with_name(target.name + "-wal").stat().st_size > 0
            original = owner_state(owner, kind)
            owner.execute("BEGIN EXCLUSIVE" if kind == "locked" else "BEGIN IMMEDIATE")
            if kind == "wal":
                owner.execute("UPDATE research_jobs SET attempt_count=attempt_count+1 WHERE id='expired'")
                assert target.with_name(target.name + "-shm").exists()
                assert target.with_name(target.name + "-wal").exists()
            else:
                owner.execute("UPDATE chat_sessions SET title='writer' WHERE session_id='old'")
                assert target.with_name(target.name + "-journal").exists()
            return owner, original
    return None, None


def case(modules, pure, code, kind):
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        top = Path(tmp)
        scratch, frozen = top / "scratch", top / "specimen"
        scratch.mkdir()
        frozen.mkdir()
        (frozen / "protected.canary").write_bytes(b"untouched")
        paths = stack.enter_context(fx.redirect(modules, frozen / "owner"))
        owner, original = build(modules, paths, kind, stack)
        if kind == "inaccessible":
            probe = fx.Attempts()
            with deny_access(probe):
                for opener in (paths.social.open, lambda: sqlite3.connect(paths.chat)):
                    try:
                        opener()
                    except PermissionError:
                        pass
                    else:
                        raise AssertionError("permission control did not deny access")
            assert probe.count["permission_denied"] == 2
            fx.report(code, fixture=kind, modeled=True, calibrated_permission_denials=probe.count["permission_denied"])
        check_db = owner is None and kind not in {"truncated", "invalid"}
        initial = domain(paths, scratch) if check_db else {}
        if owner is not None:
            initial = {"held_state": owner_state(owner, kind)}
            assert initial["held_state"] != original
        if kind == "oversized":
            for table in ("conversation_turns", "chat_turns", "research_jobs", "memories"):
                assert initial[table]["rows"] == 1001
        if initial:
            fx.report(code, fixture=kind, initial_state=initial)
        if kind == "current":
            assert initial["user_preference_state"]["rows"] == 0
            assert initial["job_state"]["resume"]["resume_automatically"] == 0
            assert initial["job_state"]["pending"]["delivery_status"] == "not_ready"
        bound = kind != "missing"
        with fx.armed(modules) as (creation, _):
            obj = desktop(modules, bound)
        assert not creation.count
        for cycle in (1, 2):
            before = fx.filesystem(frozen)
            prior_domain = domain(paths, scratch) if check_db else {}
            prior_ui = interaction_state(obj)
            if owner is not None:
                assert owner.in_transaction
                owner_baseline = owner.total_changes
                prior_domain = {"held_state": owner_state(owner, kind)}
            start = time.perf_counter_ns()
            with fx.armed(modules) as (attempts, _):
                if kind == "inaccessible":
                    with deny_access(attempts):
                        sizes = exercise(obj, pure, bound=bound)
                else:
                    sizes = exercise(obj, pure, bound=bound)
            elapsed = time.perf_counter_ns() - start
            assert not attempts.count, dict(attempts.count)
            if owner is not None:
                assert owner.in_transaction and owner.total_changes == owner_baseline
            after = fx.filesystem(frozen)
            post_domain = domain(paths, scratch) if check_db else {}
            if owner is not None:
                post_domain = {"held_state": owner_state(owner, kind)}
            assert before == after
            assert prior_domain == post_domain == initial
            assert prior_ui == interaction_state(obj)
            fx.report(code, fixture=kind, cycle=cycle, before=fx.digest(before), after=fx.digest(after),
                      files=before if cycle == 1 else sorted(before), state_before=fx.digest(prior_domain),
                      state_after=fx.digest(post_domain), app_before=prior_ui, app_after=interaction_state(obj),
                      schema_compared_on_copy=check_db, guard_attempts=dict(attempts.count),
                      projected_bytes=sizes, outstanding=len(obj.root.pending), peak=obj.root.peak,
                      elapsed_ns=elapsed, scheduled_callbacks=obj.root.calls)
        if kind in {"empty", "current"}:
            before = fx.filesystem(frozen)
            with fx.armed(modules) as (attempts, _):
                obj.root.drain()
            assert before == fx.filesystem(frozen) and not attempts.count
            fx.report(code, fixture=kind, panel=False, changed=False, attempts=dict(attempts.count))
        if owner is not None:
            owner.rollback()
            assert not owner.in_transaction
            restored = owner_state(owner, kind)
            assert original == restored
            fx.report(code, fixture=kind, owner_before=original, owner_held=initial["held_state"],
                      owner_after_rollback=restored)
            # All handles close before TemporaryDirectory cleanup, including on Windows.


def concurrent_trace(modules, pure, panel):
    """Commit an independent owner's revision during a queued refresh, in both arms."""
    with tempfile.TemporaryDirectory() as tmp, fx.redirect(modules, Path(tmp) / "owner") as paths:
        fx.current_stores(modules, paths)
        obj = desktop(modules, True)
        trace = []
        with fx.database(paths.jobs) as writer:
            for _ in range(2):
                with fx.armed(modules) as (attempts, _):
                    if panel:
                        obj._set_diagnostics_visible(True)
                        assert obj.root.pending
                assert not attempts.count
                writer.execute("UPDATE research_jobs SET attempt_count=attempt_count+1 WHERE id='expired'")
                writer.commit()
                with fx.armed(modules) as (attempts, _):
                    obj.root.drain()
                    if panel:
                        assert "Saved research" in obj.diagnostics_event_text.text
                        obj._set_diagnostics_visible(False)
                        obj.root.drain()
                assert not attempts.count
                trace.append((writer.total_changes, writer.execute(
                    "SELECT attempt_count FROM research_jobs WHERE id='expired'").fetchone()[0]))
        scratch = Path(tmp) / "copy"
        scratch.mkdir()
        return trace, fx.digest(domain(paths, scratch))


def run():
    pure = fx.isolated_import()
    pure_reasons(pure)
    modules = fx.offline_modules()
    calibrate(modules)
    for _ in range(2):
        with fx.armed(modules) as (attempts, _):
            exercise(desktop(modules, False), pure, bound=False)
        assert not attempts.count
    fx.report("S01", desktop_cycles=2, attempts=dict(attempts.count))
    for code, layouts in (
        ("S02", ("missing", "absent")),
        ("S03", ("legacy",)),
        ("S04", ("empty", "current")),
        ("S05", ("truncated", "invalid", "incompatible", "inaccessible", "locked", "oversized", "wal", "rollback")),
    ):
        for kind in layouts:
            case(modules, pure, code, kind)
    with tempfile.TemporaryDirectory() as tmp:
        for legacy in (True, False):
            sacrificial_twin(modules, Path(tmp) / str(legacy), legacy=legacy)
    control = concurrent_trace(modules, pure, False)
    observed = concurrent_trace(modules, pure, True)
    assert control == observed and control[0] == [(1, 4), (2, 5)]
    fx.report("S05", fixture="writer_commit", control=control, with_panel=observed)
    print("PASS: S01-S06 passive desktop visits, migration twins and scoped T6 noninterference")


if __name__ == "__main__":
    run()
