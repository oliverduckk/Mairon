"""Phase 13.1 P01–P10. Synthetic input, genuine application and projection code."""
from __future__ import annotations

from collections import deque
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import queue
import sys
import tempfile
import tracemalloc
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
import diagnostic_projection as diag
import phase13_1_fixtures as fx


CANARY = "PRIVATE_P_ONLY"
INVARIANTS = (
    "user_fact_consistency", "user_observation_support", "conditional_scope",
    "evidence_authority", "source_scope", "model_knowledge_not_proof",
    "serious_contract_tone", "uncertainty_preservation", "semantic_coverage",
    "required_claims", "origin_authority", "contract_completion",
)


def emit(case, **facts):
    record = json.dumps(dict(case=case, **facts), sort_keys=True, allow_nan=False)
    assert CANARY not in record
    print("PHASE13_1_PROJECTION " + record)


def instant(ms=0):
    return diag.Instant(1_735_689_600_000_000_000 + ms * 1_000_000, 1_000_000_000 + ms * 1_000_000)


def complete(cursor, projected):
    for _ in range(100):
        if cursor.advance():
            break
    else:
        raise AssertionError("Exceeded 100 projection steps")
    payload, text = cursor.finish(projected)
    assert len(payload) <= 262144 and CANARY.encode() not in payload and CANARY not in text
    decoded = json.loads(payload)
    assert decoded["projection_version"] == decoded["source_version"] == 1
    assert decoded["host"] == "local_pc" and decoded["dataset"] == "operating"
    assert decoded["projected_at_utc"] == projected.iso()
    assert len(decoded["rows"]) == cursor.count <= 100
    return decoded, text, payload


def project(window, info=None, ms=2000, **options):
    return complete(diag.Projection(info or diag.Overview(), window, instant(ms), **options), instant(ms + 1))


def row(data, category):
    result, = [item for item in data["rows"] if item["category"] == category]
    return result


class Widget:
    def __init__(self):
        self.text = ""

    def config(self, **options):
        self.text = options.get("text", self.text)

    def delete(self, *_):
        self.text = ""

    def insert(self, _, text):
        self.text = text


def bound(modules):
    """Exercise real event methods without executing desktop bootstrap or binding a provider."""
    ui = modules.ui.MaironDesktopApp.__new__(modules.ui.MaironDesktopApp)
    ui._init_diagnostics()
    app = modules.app.MaironApplication.__new__(modules.app.MaironApplication)
    app.session_id = ui.current_session_id = "0123456789abcdef" * 2
    app.event_sink = ui._capture_event
    app.local_model_name = diag.DEFAULT_MODEL
    ui.application = app
    ui.events = queue.Queue()
    ui.busy = ui.speaking = ui.voice_recording = False
    ui.diagnostics_event_text = Widget()
    ui.timing_label, ui.status_label, ui.model_label = Widget(), Widget(), Widget()
    ui._bind_diagnostics()
    assert ui._eligible()
    ui._request_events.buffer = deque(maxlen=diag.EVENTS)
    return ui, app


def p01(modules):
    cases = (
        ("qwen3.5:9b", "qwen3.5:9b"), ("unlisted", "other_configured"),
        ("", "unknown"), ("   ", "unknown"), (CANARY, "other_configured"),
        ("\x00", "unknown"), (1234, "unknown"), (None, "unknown"),
    )
    ui, app = bound(modules)
    for label, expected in cases:
        for cloud, presence in ((True, "present"), (False, "absent"), (None, "unknown"), (1, "unknown")):
            ui._bind_diagnostics(dict(local_model=label, user_name=CANARY,
                                      cloud_available=cloud, pending_approval=None))
            data, text, _ = complete(ui._snapshot(), diag.now())
            model, client = row(data, "Local model"), row(data, "Cloud client")
            assert model["value"] == expected and model["basis"] == "configured"
            assert client["value"] == presence and client["basis"] == "object_presence"
            assert row(data, "Build")["availability"] == "unavailable"
            assert all(word not in text.lower() for word in ("cloud ready", "uptime", "healthy"))
            assert CANARY not in repr(ui._config_sample)
    for backend, label in (("ollama", "ollama"), (CANARY, "unknown"), (None, "unknown")):
        ui._bind_diagnostics(dict(local_model=diag.DEFAULT_MODEL, local_backend=backend))
        data, text, _ = complete(ui._snapshot(), diag.now())
        assert row(data, "Local model")["backend"] == label and "backend " + label in text
    for state in ("none", "cloud", "action", "resolving", "unknown"):
        for mask in range(8):
            flags = tuple(bool(mask & (1 << i)) for i in range(3))
            info = diag.Overview(approval=state, activity=flags)
            data, _, _ = project(diag.Window(), info)
            assert row(data, "Approval")["value"] == state
            expected = ", ".join(s for i, s in enumerate(("busy", "recording", "speaking")) if flags[i])
            assert row(data, "Desktop")["value"] == (expected or "idle")
    assert app._application_label(SimpleNamespace(provider_kind=CANARY), CANARY) == "unknown"
    for collision in ("Core action", "GPT-5.6 Luna"):
        app.local_model_name = collision
        assert app._application_label(SimpleNamespace(), collision) == "unknown"
    emit("P01", model_cloud_combinations=len(cases)*4, flag_approval_combinations=40,
         ambiguous_labels_withheld=2)


def p02():
    window = diag.Window()
    assert window.admit(diag.Answer(instant(), "voice", "Core", 3.0), instant(10))
    observed = []
    for ok in (True, False):
        for ms, state in ((0, "recorded"), (60000, "recorded"), (60001, "stale"), (3600000, "stale")):
            receipt = instant(min(7000, ms))
            info = diag.Overview(agent=(ok, instant(), receipt))
            data, _, _ = project(window if ms else diag.Window(), info, ms)
            agent = row(data, "Agent at startup")
            assert agent["freshness"] == state and agent["age_ms"] == ms
            assert agent["value"] == ("succeeded" if ok else "unavailable")
            assert agent["source_at_utc"] == instant().iso()
            assert agent["observed_at_utc"] == receipt.iso()
            assert data["sampled_at_utc"] == instant(ms).iso()
            assert row(data, "Desktop")["freshness"] == "current"
            if ms:
                assert row(data, "Last Response")["freshness"] == "historical"
            observed.append([ok, ms, state])
    future = instant(60000)
    for timestamp in (future, diag.Instant(future.utc_ns, instant().tick), None):
        bad, _, _ = project(window, diag.Overview(agent=(True, timestamp, instant())))
        assert row(bad, "Agent at startup")["freshness"] == "unknown"
        assert row(bad, "Agent at startup")["age_ms"] is None
    for disconnected, reason in ((None, "owner_unknown"), (diag.Window(), "no_publication")):
        data, _, _ = project(disconnected)
        assert row(data, "Last Response")["reason"] == reason
        assert not any(r["category"] == "Timing" for r in data["rows"])
    emit("P02", startup_age_ms=observed, invalid_ages=3, withheld_windows=2)


def p03():
    data, text, _ = project(diag.Window())
    assert data["coverage"]["state"] == "empty" and "No measured answers this visit" in text
    assert row(data, "Health, GPU, tokens, cost")["availability"] == "not_instrumented"
    for item in ("Saved research", "Saved history"):
        assert row(data, item)["reason"] == "source_not_admitted"
    detached, text, _ = project(None)
    assert detached["coverage"]["state"] == "unavailable" and "Timings unavailable" in text
    # Demonstration-only record never becomes a publisher record.
    demo = dict(dataset="synthetic", producer=CANARY, seconds=123.0)
    owner = diag.Window()
    assert not owner.admit(demo, instant()) and not owner.event(demo, instant())
    assert not owner.event(diag.Event(CANARY, instant()), instant())
    assert not owner.event(diag.Event("delivery_failed", instant(), version=2), instant())
    for version, reason in ((0, "legacy"), (2, "incompatible"), (True, "invalid"), (1, "invalid")):
        invalid = diag.Answer(instant(), CANARY if version == 1 else "text", "Core", 1., version=version)
        assert not owner.admit(invalid, instant())
        data, _, _ = project(owner)
        assert data["coverage"]["state"] == "unavailable"
        assert data["coverage"]["partial"] and not data["coverage"]["sample_count"]
        assert row(data, "Last Response")["reason"] == reason
    reasons = ("missing", "legacy", "unreadable", "incompatible", "corrupt", "oversize", "busy", "changed")
    for code in reasons:
        assert diag.unavailable(code) == dict(availability="unavailable", reason=code, freshness="unknown")
    assert diag.unavailable(CANARY)["reason"] == "invalid"
    emit("P03", known_empty=True, owner_unavailable=True, reason_mapping_only=reasons,
         disk_classification=False, admitted_demo_rows=0)


def p04(modules):
    from core.response_timer import ResponseTimer
    ui, app = bound(modules)
    app._pending_history_records = {}
    app.local_state, app.instructions = [], "Fixture"
    app.core = SimpleNamespace(conversation_state=None)
    app.workflow_state = SimpleNamespace(begin=lambda *_: None)
    app._pending = None
    clock = [0.0]
    writes = []
    def record(**fields):
        writes.append(fields["response_seconds"])
        clock[0] += 17.0
    def admit(turn):
        ui._update_turn_diagnostics(turn, ui._new_ticket(), (), None)
        assert ui._eligible()

    with patch.object(modules.app, "record_conversation_turn", record), \
            patch.object(modules.app, "record_chat_turn", record), \
            patch.object(app, "_schedule_semantic_title_if_first_turn", lambda **kwargs: None):
        for duration, pauses, expected, display in ((0., 0, 0., "0 s"), (.001, 0, .001, "<0.01 s"),
                                                    (2., 1, 5., "5.00 s"), (2., 2, 8., "8.00 s")):
            clock[0] = 0.
            timer = ResponseTimer(lambda: clock[0])
            clock[0] += duration
            for wait in (30., 11.)[:pauses]:
                timer.pause()
                clock[0] += wait
                timer.resume()
                clock[0] += 3.
            turn = app._record_final_turn(user_text="Hello", answer="Hi", timer=timer,
                                          channel="text", intent=None, authority=None,
                                          status="answered", diagnostic_label="Core")
            assert turn.response_seconds == timer.stop() == expected
            assert writes[-2:] == [expected, expected]
            admit(turn)
            assert ui.timing_label.text == "Active " + display
        with patch.object(modules.app, "deterministic_critical_response", return_value="Safe response."), \
                patch.object(modules.app, "ResponseTimer", side_effect=lambda: ResponseTimer(lambda: clock[0])):
            admit(app.submit_text("Ordinary fixture text"))
        assert ui._window.latest[0].finalisation_only and ui.timing_label.text == "Finalisation 0 s"
        error = app._record_final_turn(user_text="Hello", answer="Unavailable", timer=ResponseTimer(lambda: 9.),
                                       channel="voice", intent=None, authority=None, status="error")
        assert error.response_seconds == 0. and error._observation is None
        admit(error)
        prior_writes = len(writes)
        with patch.object(app, "_application_label", side_effect=RuntimeError(CANARY)), \
                patch.object(app, "_build_turn_diagnostics", side_effect=RuntimeError(CANARY)):
            delivered = app._finalize_router_response(user_text="Hello", result=SimpleNamespace(answer="Hi"),
                                                      timer=ResponseTimer(lambda: 9.), channel="text")
            assert delivered.answer == "Hi" and delivered.diagnostics is None
            assert delivered._observation.label == "unknown" and len(writes) == prior_writes + 2
    admit(modules.app.ApplicationTurn("system", answer="Report"))
    last = ui._window.latest
    for status, channel in (("research_delivery", "research"), ("answered", "research"),
                            ("research_delivery", "text")):
        delivery = modules.app.ApplicationTurn(status, channel=channel, answer="Report", response_seconds=0.,
                                               _observation=last[0])
        ui._update_turn_diagnostics(delivery, None, (), ui._visit)
        assert ui.timing_label.text == "Delivery · not measured"
        assert ui._window.latest is last
    data, text, _ = complete(ui._snapshot(), diag.now())
    rows = [r for r in data["rows"] if r["category"] == "Timing"]
    assert [r["seconds"] for r in rows] == [0., 8., 5., .001, 0.]
    assert rows[0]["basis"] == "measured_finalisation"
    assert all(r["basis"] == "measured_active" for r in rows[1:])
    assert "finalisation only" in text and "<0.01 s" in text
    assert sum(r.get("reason") == "not_measured" for r in data["rows"]) == 3
    emit("P04", active_seconds=[0., .001, 5., 8.], finalisation_only=1, excluded_deliveries=3,
         excluded_error=1, excluded_system=1, isolated_faults=2, persistence_callbacks=len(writes))


def p05(modules):
    # These are independent fixture facts, not activity inferred from a counter.
    fixtures = (None, {"selected": True}, {"supplied": True, "used": False, "usage_count": 1},
                {"usage_count": 19, "excerpt": CANARY}, {"version": 0, "topic": CANARY})
    before = fx.digest(fixtures)
    ui, app = bound(modules)
    baseline = project(ui._window)[2]
    with fx.armed(modules) as (attempts, _):
        for fact in fixtures:
            ui._capture_event(fact)
            app._emit_event(fact)
            assert not ui._request_events.buffer
            data, text, payload = project(ui._window)
            assert payload == baseline and "callback" not in text.lower()
            assert all("usage_count" not in r and "used" not in r for r in data["rows"])
    assert fx.digest(fixtures) == before and not attempts.count
    emit("P05", evidence_scope="independent synthetic facts only", selected=1, supplied=1,
         supplied_unused=1, usage_only_or_legacy=2, missing=1, attributed_to_response=0,
         callback_producer="deferred", prohibited_attempts=dict(attempts.count))


def producer_records():
    from core.acceptance_shadow import AcceptanceShadowRecord
    from core.acceptance_publication import AcceptancePublicationRecord
    from core.answer_candidate import CandidateOrigin, AcceptanceDecision, AcceptanceStatus
    decision = AcceptanceDecision(AcceptanceStatus.REJECTED, CANARY, reasons=(CANARY,),
                                  violated_invariants=INVARIANTS)
    args = (CANARY, CandidateOrigin.DETERMINISTIC_FALLBACK, decision)
    return (AcceptanceShadowRecord(*args),
            AcceptancePublicationRecord(*args, outcome="replaced", replacement_used=True))


def p06(modules):
    ui, app = bound(modules)
    prefixes = ("[Core]", "[Context]", "[Grounding]", "[Research]", "[AI]",
                "[Desktop Agent]", "[Tool]", "[Session]", "[Timing]")
    values = ("Semantic title: " + CANARY, "Delivered verified report: " + CANARY,
              "prompt " + CANARY, "answer " + CANARY, "https://example.invalid/" + CANARY,
              "token=" + CANARY, "X:/synthetic/" + CANARY, "RuntimeError: " + CANARY,
              "source " + CANARY, "handle " + CANARY, app.session_id, app.session_id[:8])
    exact = tuple(value for record in producer_records() for value in record.events)
    assert all(diag.decode_core_line(value) is not None for value in exact)
    extra = ("[Core] \n" + CANARY, "[Session] Semantic title: applied.",
             "[Research] \x00" + CANARY, "[Context] \u202e" + CANARY)
    output = io.StringIO()
    baseline = project(ui._window)[2]
    with redirect_stdout(output), redirect_stderr(output), fx.armed(modules) as (attempts, _):
        for visible in (False, True):
            ui.diagnostics_visible = visible
            for line in tuple(p + " " + v for p in prefixes for v in values) + extra + exact:
                app._emit_event(line)
                ui._capture_event(line)
                ui._handle_event(("debug", line))
                ui._record_diagnostic_event(line, ui._visit)
                assert ui._eligible() and not ui._request_events.buffer
                assert not ui._window.events and ui._window.latest is None
                assert ui.events.empty() and not ui._scheduled
                assert ui.timing_label.text == ui.model_label.text == ui.status_label.text == ""
                assert ui.diagnostics_event_text.text == ""
            assert project(ui._window)[2] == baseline
            assert CANARY not in repr(vars(ui._window))
    assert not attempts.count and not output.getvalue()
    emit("P06", prefixes=len(prefixes), field_classes=11, suffix_variants=len(values),
         prefix_pairs=len(prefixes)*len(values), other_attacks=len(extra),
         authentic_looking_text_denied=len(exact), visibility_states=2,
         sinks_per_vector=4, prohibited_attempts=dict(attempts.count), escaped_values=0)


def p07(modules):
    from core import acceptance_shadow, acceptance_publication
    records = producer_records()
    outcomes = []
    for scoped in (False, True):
        for source, record, direct, original in (
            ("shadow", records[0], modules.app.emit_shadow_record, acceptance_shadow.emit_shadow_record),
            ("enforced", records[1], modules.app.emit_publication_record, acceptance_publication.emit_publication_record),
        ):
            ui, app = bound(modules)
            events = ui._request_events.buffer
            wire = []
            original(record, wire.append)
            assert wire == list(record.events) and len(wire) == 7
            for line in wire:
                app._emit_event(line)
            assert not events
            direct(SimpleNamespace(events=record.events), app._emit_event)
            assert not events
            before = record.events
            if scoped:
                with modules.app.acceptance_shadow_events(app._emit_event):
                    original(record)
            else:
                direct(record, app._emit_event)
            assert len(events) == 7 and before == record.events
            header = events[0]
            assert (header.category, header.status, header.origin) == (
                source, "REJECTED", "deterministic_fallback")
            if source == "enforced":
                assert header.outcome == "replaced" and header.replaced is True
            else:
                assert header.outcome is None and header.replaced is None
            for event in events:
                assert event.category == source and event.valid() and len(event.display()) <= 180
                assert CANARY not in repr(event)
                ui._record_diagnostic_event(event, ui._visit)
            data, text, _ = complete(ui._snapshot(), diag.now())
            rows = [r for r in data["rows"] if r["category"] == "Event"]
            assert all(r["producer"] == "core_" + source for r in rows)
            assert sorted(name for r in rows for name in r["invariants"]) == sorted(INVARIANTS)
            assert all(name in text for name in INVARIANTS)
            assert all(len(line) <= 180 for line in text.splitlines())
            outcomes.append((source, "context" if scoped else "direct", len(rows)))

    ui, app = bound(modules)
    for outcome, replaced in (("replaced", True), ("accepted", False), ("fail_closed", False)):
        rec = replace(records[1], outcome=outcome, replacement_used=replaced)
        modules.app.emit_publication_record(rec, app._emit_event)
        head = ui._request_events.buffer[0]
        assert (head.outcome, head.replaced) == (outcome, replaced)
        ui._request_events.buffer.clear()
    line = records[0].event
    malformed = (line + " suffix", line.replace(CANARY, "x; origin=generated"),
                 line.replace(CANARY, "../private"), line[:20], line.replace("shadow:", "shadow-v2:"),
                 line.replace("REJECTED", "INVALID"), line.replace("deterministic_fallback", "other"),
                 records[0].events[1].replace(INVARIANTS[0], "unknown_invariant"))
    for attack in malformed:
        assert diag.decode_core_line(attack) is None
    assert not diag.Event("shadow", instant(), status="ACCEPTED", origin="generated", version=2).valid()
    # A broken decoder in the presentation callback may not change the existing publication.
    original_text = records[1].events
    with patch.object(diag, "decode_core_line", side_effect=ValueError("synthetic")):
        modules.app.emit_publication_record(records[1], app._emit_event)
    assert records[1].events == original_text and not ui._request_events.buffer
    emit("P07", typed_routes=outcomes, identifiers=len(INVARIANTS), outcome_variants=3,
         malformed_dropped=len(malformed), decoder_failure_isolated=True)


def add(window, index):
    when = instant(index)
    assert window.admit(diag.Answer(when, "text", "Core", float(index)), when)
    assert window.event(diag.Event("response_admitted", when), when)


def p08(modules):
    steps = []
    with tempfile.TemporaryDirectory() as tmp, fx.redirect(modules, Path(tmp)) as paths:
        fx.oversized_stores(modules, paths)
        before = fx.filesystem(paths.root)
        with fx.armed(modules) as (attempts, _):
            window = diag.Window()
            assert window.timings.maxlen == 80 and window.events.maxlen == 10
            def count_reads(buffer):
                assert buffer is window.timings or buffer is window.events
                for item in reversed(buffer):
                    visits[id(buffer)] += 1
                    yield item

            for index in range(1002):
                if index:
                    add(window, index)
                assert len(window.timings) == min(80, index) and len(window.events) == min(10, index)
                if index not in (0, 1, 79, 80, 81, 1001):
                    continue
                visits = {id(window.timings): 0, id(window.events): 0}
                with patch.object(diag, "reversed", count_reads, create=True):
                    data, _, payload = project(window)
                coverage = data["coverage"]
                timings = [r["seconds"] for r in data["rows"] if r["category"] == "Timing"]
                event_times = [r["source_at_utc"] for r in data["rows"] if r["category"] == "Event"]
                assert timings == list(range(index, max(0, index - 80), -1))
                assert event_times == [instant(i).iso() for i in range(index, max(0, index - 10), -1)]
                assert coverage["sample_count"] == visits[id(window.timings)] == len(timings)
                assert coverage["event_count"] == visits[id(window.events)] == len(event_times)
                assert coverage["truncated"] == (index > 80)
                assert coverage["events_truncated"] == (index > 10)
                assert coverage["window"] == "active_visit" and "lifetime" not in coverage
                assert len(data["rows"]) == 10 + len(timings) + len(event_times)
                steps.append(dict(offered=index, timings_read=visits[id(window.timings)],
                                  events_read=visits[id(window.events)], bytes=len(payload), rows=len(data["rows"])))
            assert timings[0] == 1001 and timings[-1] == 922 and event_times[-1] == instant(992).iso()
        after = fx.filesystem(paths.root)
        assert before == after and not attempts.count
    emit("P08", windows=steps, fixture_before=fx.digest(before), fixture_after=fx.digest(after),
         prohibited_attempts=dict(attempts.count), events_and_timers_offered_each=1001)


class Poison:
    calls = 0

    def fail(self, *args, **kwargs):
        type(self).calls += 1
        raise AssertionError("Unexpected conversion or traversal")

    __str__ = __repr__ = __bool__ = __len__ = __iter__ = __eq__ = __float__ = fail
    __getitem__ = get = items = fail


def p09(modules):
    ui, app = bound(modules)
    assert diag.model_category("a" * 64) == "other_configured"
    assert diag.model_category("a" * 65) == "unknown"
    for size in (180, 181):
        line = "[Core]".ljust(size, "x")
        assert diag.decode_core_line(line) is None
        ui._capture_event(line)
    assert not ui._request_events.buffer
    large = CANARY.ljust(1024 * 1024)
    giant = dict.fromkeys(range(100000), large)
    trap = Poison()
    invalid = (None, True, -1.0, 2**100000, float("nan"), float("inf"), -float("inf"),
               large, giant, {CANARY: trap}, trap)
    window = diag.Window()
    tracemalloc.start()
    try:
        for value in invalid:
            assert diag.duration(value) is None and diag.seconds_text(value) == "not measured"
            assert diag.model_category(value) == "unknown"
            assert diag.decode_core_line(value) is None
            app._emit_event(value)
            ui._capture_event(value)
            assert not window.event(value, instant())
            assert not window.admit(value, instant())
            assert not window.admit(diag.Answer(instant(), "text", value, 1.), instant())
            if value is not None:
                assert not window.admit(diag.Answer(instant(), "text", "Core", value), instant())
            safe = app._build_turn_diagnostics(intent=value, authority=value, route_mode=value,
                                               workflow=value, model_used=value, status="answered",
                                               channel="text", agent_action=value, response_seconds=value)
            assert safe["response_seconds"] is None and safe["model"] == "unknown" and len(safe) <= 10
            assert CANARY not in json.dumps(safe)
        data, _, _ = project(window)
        assert data["coverage"]["state"] == "unavailable" and data["coverage"]["partial"]
        assert not data["coverage"]["sample_count"] and not ui._request_events.buffer
        assert window.admit(diag.Answer(instant(), "text", "Core", None), instant())
        incomplete, text, _ = project(window)
        assert row(incomplete, "Last Response")["reason"] == "not_measured"
        assert row(incomplete, "Last Response")["basis"] == "unobserved"
        assert "not measured" in text and not window.timings
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert Poison.calls == 0 and peak < len(large)
    emit("P09", malformed_inputs=len(invalid), rejected_object_operations=Poison.calls,
         largest_string_chars=len(large), mapping_keys=len(giant), peak_python_bytes_excluding_inputs=peak)


def expect_limit(operation):
    try:
        operation()
    except diag.LimitError as exc:
        assert exc.args == ("oversize",)
    else:
        raise AssertionError("Boundary accepted an oversize result")


def p10():
    window = diag.Window()
    for index in range(1, 82):
        add(window, index)
    info = diag.Overview(config=instant(), model=diag.DEFAULT_MODEL, cloud=True, approval="action")
    data, text, encoded = project(window, info)
    assert len(data["rows"]) == 100 and data["coverage"]["truncated"]
    assert data["coverage"]["events_truncated"] and len(encoded) <= 212992
    assert json.dumps(data, separators=(",", ":"), allow_nan=False).encode() == encoded
    assert project(window, info, budget=len(encoded))[2] == encoded
    expect_limit(lambda: project(window, info, budget=len(encoded) - 1))
    for n in (262143, 262144, 262145):
        budget = diag.Budget()
        budget.take(262140)
        if n > 262144:
            expect_limit(lambda: budget.take(n - 262140))
        else:
            budget.take(n - 262140)
            assert budget.left == 262144 - n

    # Inject controlled encoder expansion at the row boundary. No synthetic
    # padding field is ever admitted by the production input schema.
    real = json.dumps
    for size in (2048, 2049):
        cursor = diag.Projection(info, window, instant(2000))
        def expanded(value, **kwargs):
            raw = real(value, **kwargs)
            prefix = raw[:-1] + ',"padding":"\\u2603'
            return prefix + "x" * (size - len(prefix.encode()) - 2) + '"}'
        with patch.object(diag.json, "dumps", expanded):
            if size == 2049:
                expect_limit(cursor.advance)
                assert not cursor.parts and cursor.count == 0
            else:
                assert not cursor.advance() and len(cursor.parts[0]) == size
                assert json.loads(cursor.parts[0])["padding"].startswith("\u2603")
    emit("P10", rows=len(data["rows"]), projection_bytes=len(encoded), widget_utf8_bytes=len(text.encode()),
         exact_row_limit=2048, row_limit_plus_one_denied=True, exact_budget=262144,
         upper_bound=100 * diag.ROW_BYTES + diag.HEADER_BYTES, budget_plus_one_denied=True)


def run():
    modules = fx.offline_modules()
    p01(modules)
    p02()
    p03()
    p04(modules)
    p05(modules)
    p06(modules)
    p07(modules)
    p08(modules)
    p09(modules)
    p10()
    assert not modules.guard.count
    print("PASS: Phase 13.1 diagnostic projection P01-P10")


if __name__ == "__main__":
    run()

