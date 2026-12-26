"""PC-local observations for the current desktop visit. No domain readers."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from math import isfinite
import re
import time


VERSION = 1
ROWS, TIMINGS, EVENTS = 100, 80, 10
MAX_BYTES, ROW_BYTES, HEADER_BYTES = 256 * 1024, 2048, 8192
QUERY_NS, SLICE_NS, SLICE_ROWS = 1_000_000_000, 5_000_000, 8
AGENT_NS = 60_000_000_000
DEFAULT_MODEL = "qwen3.5:9b"
LABELS = ("Core", "Core action", "configured local", "cloud-labelled", "unknown")
CHANNELS = ("text", "voice")
PENDING = ("none", "cloud", "action", "resolving", "unknown")
REASONS = (
    "no_publication", "owner_unknown", "disconnected", "ineligible",
    "source_not_admitted", "missing", "legacy", "incompatible", "corrupt",
    "unreadable", "oversize", "invalid", "busy", "changed", "timeout",
    "cancelled", "clock_unknown", "not_measured", "detail_withheld",
)
CODES = (
    "user_fact_consistency", "user_observation_support", "conditional_scope",
    "evidence_authority", "source_scope", "model_knowledge_not_proof",
    "serious_contract_tone", "uncertainty_preservation", "semantic_coverage",
    "required_claims", "origin_authority", "contract_completion",
    "public_verifier_consistency", "public_sentence_support", "public_global_support",
    "source_identity", "source_read_provenance", "official_source_support",
    "insufficient_scope_support", "insufficient_currentness_support",
)
OPERATIONS = (
    "approval_requested", "response_admitted", "delivery_unmeasured",
    "delivery_failed", "journal_write_failed", "chat_write_failed",
)
STATUSES = ("ACCEPTED", "REJECTED", "SALVAGEABLE", "REPLACEMENT_REQUIRED", "EVALUATION_ERROR")
ORIGINS = ("generated", "retry", "salvage", "deterministic_fallback",
           "extractive_fallback", "critical_core")
OUTCOMES = ("accepted", "replaced", "fail_closed")
_PATH = r"[A-Za-z0-9_.-]{1,48}"
_SHADOW = re.compile(
    r"\[Core\] Acceptance shadow: ([A-Z_]{1,24}); origin=([a-z_]{1,32}); path="
    + _PATH + r"; invariants=(?:none|[1-9][0-9]?)")
_ENFORCED = re.compile(
    r"\[Core\] Acceptance enforced: ([A-Z_]{1,24}); outcome=([a-z_]{1,16}); "
    r"replacement=(yes|no); origin=([a-z_]{1,32}); path=" + _PATH)
_CODES = re.compile(r"\[Core\] Acceptance (shadow|enforced) invariants: " + _PATH
                    + r": ([a-z_]{1,48}(?:,[a-z_]{1,48})?)")


def known(value, choices, default=None):
    if type(value) is str and len(value) <= 64 and value in choices:
        return value
    return default


def unavailable(reason):
    return {"availability": "unavailable", "freshness": "unknown",
            "reason": known(reason, REASONS, "invalid")}


def duration(value):
    return value if type(value) is float and isfinite(value) and value >= 0 else None


def seconds_text(value):
    value = duration(value)
    if value is None:
        return "not measured"
    if value == 0:
        return "0 s"
    if value < .01:
        return "<0.01 s"
    return f"{value:.2f} s" if value < 1e6 else f"{value:.4g} s"


def model_category(value):
    if type(value) is not str or not 0 < len(value) <= 64 or not value.isprintable():
        return "unknown"
    if not value.strip():
        return "unknown"
    return DEFAULT_MODEL if value == DEFAULT_MODEL else "other_configured"


@dataclass(frozen=True, slots=True)
class Instant:
    utc_ns: int
    tick: int

    def __post_init__(self):
        if (type(self.utc_ns) is not int or type(self.tick) is not int
                or not 0 <= self.utc_ns < 2**63 or not 0 <= self.tick < 2**63):
            raise ValueError("clock_unknown")

    def iso(self):
        sec, sub = divmod(self.utc_ns, 1_000_000_000)
        return (datetime.fromtimestamp(sec, timezone.utc)
                .replace(microsecond=sub // 1000).isoformat(timespec="milliseconds")
                .replace("+00:00", "Z"))


def now():
    return Instant(time.time_ns(), time.monotonic_ns())


def age_ms(source, at):
    if type(source) is not Instant or at.tick < source.tick or at.utc_ns < source.utc_ns:
        return None
    return (at.tick - source.tick) // 1_000_000


@dataclass(frozen=True, slots=True)
class Answer:
    source: Instant
    channel: str
    label: str
    seconds: float | None
    finalisation_only: bool = False
    version: int = VERSION

    def valid(self):
        return (type(self.version) is int and self.version == VERSION
                and type(self.source) is Instant and known(self.channel, CHANNELS) is not None
                and known(self.label, LABELS) is not None and type(self.finalisation_only) is bool
                and (self.seconds is None or duration(self.seconds) is not None))


@dataclass(frozen=True, slots=True)
class Event:
    category: str
    source: Instant
    status: str | None = None
    origin: str | None = None
    outcome: str | None = None
    replaced: bool | None = None
    invariants: tuple[str, ...] = ()
    version: int = VERSION

    def valid(self):
        if (type(self.version) is not int or self.version != VERSION
                or type(self.source) is not Instant or type(self.invariants) is not tuple
                or len(self.invariants) > 2):
            return False
        plain = self.outcome is None and self.replaced is None
        no_header = self.status is None and self.origin is None and plain
        if known(self.category, OPERATIONS):
            return no_header and not self.invariants
        if not known(self.category, ("shadow", "enforced")):
            return False
        if self.invariants:
            return no_header and all(known(code, CODES) for code in self.invariants)
        if not known(self.status, STATUSES) or not known(self.origin, ORIGINS):
            return False
        if self.category == "shadow":
            return plain
        return known(self.outcome, OUTCOMES) is not None and type(self.replaced) is bool

    def display(self):
        if not self.valid():
            raise ValueError("invalid")
        heading = self.category.replace("_", " ")
        if self.invariants:
            return heading + " · " + ", ".join(self.invariants)
        if self.status is None:
            return heading
        text = f"{heading} · {self.status} · {self.origin}"
        if self.outcome:
            text += f" · {self.outcome} · replacement " + ("yes" if self.replaced else "no")
        return text


def decode_core_line(line):
    """Syntax only. Called exclusively by APP's Core producer adapter."""
    if type(line) is not str or len(line) > 180:
        return None
    if match := _SHADOW.fullmatch(line):
        event = Event("shadow", now(), *match.groups())
    elif match := _ENFORCED.fullmatch(line):
        status, outcome, replacement, origin = match.groups()
        event = Event("enforced", now(), status, origin, outcome, replacement == "yes")
    elif match := _CODES.fullmatch(line):
        event = Event(match[1], now(), invariants=tuple(match[2].split(",")))
    else:
        return None
    return event if event.valid() else None


def version_reason(version):
    if type(version) is not int:
        return "invalid"
    if version == VERSION:
        return None
    return "legacy" if version == 0 else "incompatible"


class Window:
    """Only the Tk thread writes to a window. Discard the whole window on switch."""

    def __init__(self):
        self.latest = None
        self.timings = deque(maxlen=TIMINGS)
        self.events = deque(maxlen=EVENTS)
        self.overflow = self.events_dropped = self.omitted = False
        self.revision = 0
        self.reason = "no_publication"

    def admit(self, answer, observed):
        self.revision += 1
        if (type(answer) is not Answer or not answer.valid() or type(observed) is not Instant):
            self.latest = None
            self.reason = (version_reason(answer.version) if type(answer) is Answer else None) or "invalid"
            self.omitted = True
            return False
        self.latest = (answer, observed)
        self.reason = None
        if answer.seconds is None:
            self.omitted = True
        else:
            self.overflow |= len(self.timings) == TIMINGS
            self.timings.append(self.latest)
        return True

    def event(self, event, observed):
        if type(event) is not Event or not event.valid() or type(observed) is not Instant:
            return False
        self.revision += 1
        self.events_dropped |= len(self.events) == EVENTS
        self.events.append((event, observed))
        return True


@dataclass(frozen=True, slots=True)
class Overview:
    config: Instant | None = None
    model: str = "unknown"
    cloud: bool | None = None
    agent: tuple[bool, Instant, Instant] | None = None
    approval: str = "unknown"
    activity: tuple[bool, bool, bool] = (False, False, False)
    backend: str = "unknown"


class LimitError(ValueError):
    pass


class Budget:
    def __init__(self, limit=MAX_BYTES):
        self.left = min(MAX_BYTES, limit)

    def take(self, size):
        if size < 0 or size > self.left:
            raise LimitError("oversize")
        self.left -= size


def _row(domain, producer, category, basis, source, observed, at, value,
         *, visit=False, availability="available", freshness="historical", reason=None, **fields):
    age = age_ms(source, at)
    return dict(domain=domain, producer=producer, category=category,
                scope="active_visit" if visit else "process", basis=basis,
                source_at_utc=source.iso() if source else None,
                observed_at_utc=observed.iso() if observed else None, age_ms=age,
                availability=availability, freshness=freshness if age is not None else "unknown",
                reason=reason if age is not None or reason else "clock_unknown", value=value, **fields)


def _overview(info, at, eligible):
    if type(info) is not Overview:
        raise ValueError("invalid")
    sample = info.config if type(info.config) is Instant else None
    configured = known(info.model, (DEFAULT_MODEL, "other_configured"), "unknown")
    cloud = ("present" if info.cloud else "absent") if type(info.cloud) is bool else "unknown"
    for category, basis, value in (
        ("Local model", "configured", configured), ("Cloud client", "object_presence", cloud)
    ):
        available = sample and value != "unknown"
        extra = {}
        if category == "Local model":
            extra["backend"] = known(info.backend, ("ollama",), "unknown") if sample else "unknown"
        yield _row("application", "app_status", category, basis, sample, sample, at, value,
                   availability="available" if available else "unavailable",
                   freshness="recorded", reason=None if available else "no_publication", **extra)
    if (type(info.agent) is tuple and len(info.agent) == 3 and type(info.agent[0]) is bool
            and all(type(t) is Instant for t in info.agent[1:])):
        ok, source, receipt = info.agent
        yield _row("agent", "startup_check", "Agent at startup", "recorded_check", source,
                   receipt, at, "succeeded" if ok else "unavailable",
                   freshness="stale" if at.tick - source.tick > AGENT_NS else "recorded")
    else:
        yield _row("agent", "startup_check", "Agent at startup", "unobserved", None, None, at,
                   "unknown", **unavailable("no_publication"))
    approval = known(info.approval, PENDING, "unknown") if eligible else "unknown"
    yield _row("desktop", "ui_flags", "Approval", "sampled_flags", at, at, at, approval,
               visit=True, freshness="current" if approval != "unknown" else "unknown",
               availability="available" if approval != "unknown" else "unavailable",
               reason=None if approval != "unknown" else "no_publication" if eligible else "owner_unknown")
    flags = info.activity
    if type(flags) is not tuple or len(flags) != 3 or any(type(v) is not bool for v in flags):
        raise ValueError("invalid")
    activity = ", ".join(k for k, v in zip(("busy", "recording", "speaking"), flags) if v)
    yield _row("desktop", "ui_flags", "Desktop", "sampled_flags", at, at, at,
               activity or "idle", freshness="current")
    yield _row("desktop", "desktop_event", "Build", "unobserved", None, None, at,
               "unknown", **unavailable("no_publication"))
    yield _row("desktop", "desktop_event", "Health, GPU, tokens, cost", "unobserved",
               None, None, at, "no producer", availability="not_instrumented",
               freshness="unknown", reason="no_publication")
    for category in ("Saved history", "Saved research"):
        yield _row("desktop", "desktop_event", category, "unobserved", None, None, at,
                   "no admitted reader", **unavailable("source_not_admitted"))


def _project(kind, item, at):
    obj, observed = item
    if kind == "Event":
        if type(obj) is not Event or not obj.valid():
            raise ValueError("invalid")
        core = obj.category in ("shadow", "enforced")
        delivery = obj.category == "delivery_unmeasured"
        return _row("acceptance" if core else "desktop",
                    "core_" + obj.category if core else "app_delivery" if delivery else "desktop_event",
                    kind, "placeholder" if delivery else "application_label",
                    obj.source, observed, at, obj.display(), visit=True,
                    reason="not_measured" if delivery else None, event=obj.category,
                    status=obj.status, origin=obj.origin, outcome=obj.outcome,
                    replaced=obj.replaced, invariants=obj.invariants)
    if type(obj) is not Answer or not obj.valid():
        raise ValueError("invalid")
    return _row("response", "app_final_timer", kind,
                "unobserved" if obj.seconds is None else
                "measured_finalisation" if obj.finalisation_only else "measured_active",
                obj.source, observed, at, obj.label, visit=True, status="answered",
                channel=obj.channel, seconds=obj.seconds,
                reason="not_measured" if obj.seconds is None else None)


def _line(row):
    name, value = row["category"], row["value"]
    if row["source_at_utc"]:
        age = row["age_ms"]
        suffix = row["source_at_utc"] + (" · age unknown" if age is None else f" · {age // 1000}s ago")
    else:
        suffix = ""
    if name in ("Timing", "Last Response") and "seconds" in row:
        timing = seconds_text(row["seconds"])
        coverage = "finalisation only" if row["basis"] == "measured_finalisation" else "active response-ready"
        text = f"{row['channel']} · {timing}"
        if row["seconds"] is not None:
            text += " · " + coverage
        if name == "Last Response":
            text = f"Answered · {value} (APP label)\n" + text
        return text + "\n" + suffix
    if name == "Event":
        return ("Delivery · not measured" if row["event"] == "delivery_unmeasured" else value) + "\n" + suffix
    if name == "Local model":
        value = value.replace("_", " ") + " · backend " + row["backend"]
    state = row["availability"].replace("_", " ")
    if state == "available":
        state = "configured" if row["basis"] == "configured" else row["freshness"]
    if name == "Last Response":
        return state.capitalize() + " · " + value
    return f"{name} · {state}\n{value}" + ("\n" + suffix if suffix else "")


class Projection:
    """At most one immutable visit snapshot. No general-purpose object serializer."""

    def __init__(self, info, window, at, *, budget=MAX_BYTES):
        self.at = at
        self.activity = info.activity if type(info) is Overview else None
        self.budget = Budget(budget)
        self.parts = []
        self.lines = []
        self.count = 0
        if window is not None:
            if type(window) is not Window:
                raise ValueError("invalid")
            for buffer, cap in ((window.timings, TIMINGS), (window.events, EVENTS)):
                if type(buffer) is not deque or buffer.maxlen != cap or len(buffer) > cap:
                    raise LimitError("oversize")
            if type(window.revision) is not int or not 0 <= window.revision < 2**63:
                raise ValueError("invalid")
        self.revision = window.revision if window is not None else None
        samples = tuple(reversed(window.timings)) if window is not None else ()
        events = tuple(reversed(window.events)) if window is not None else ()
        last = window.latest if window is not None else None
        last_reason = window.reason if window is not None else "owner_unknown"
        omitted = window is not None and window.omitted
        truncated = window is not None and window.overflow
        incomplete = window is not None and window.events_dropped
        state = ("available" if samples else "unavailable" if window is None or omitted else "empty")
        self.coverage = dict(window="active_visit", sample_count=len(samples), timing_cap=TIMINGS,
                             event_count=len(events), event_cap=EVENTS, row_cap=ROWS,
                             state=state, truncated=truncated, partial=omitted,
                             events_truncated=incomplete, excludes=["prior_visits", "stored_history",
                                                                     "unmeasured", "research_delivery"],
                             oldest=samples[-1][0].source.iso() if samples else None,
                             newest=samples[0][0].source.iso() if samples else None)
        self.has_answer = last is not None
        self.items = [(None, row) for row in _overview(info, at, window is not None)]
        if last:
            self.items.append(("Last Response", last))
        else:
            self.items.append((None, _row("response", "app_final_timer", "Last Response",
                "unobserved", None, None, at, "No eligible answer this visit", visit=True,
                **unavailable(last_reason))))
        self.items.extend(("Timing", sample) for sample in samples)
        self.items.extend(("Event", event) for event in events)
        if len(self.items) > ROWS:
            raise LimitError("oversize")

    def advance(self):
        """Do one bounded unit. The caller checks its deadline on both sides."""
        kind, item = self.items[self.count]
        row = _project(kind, item, self.at) if kind else item
        data = json.dumps(row, allow_nan=False, separators=(",", ":")).encode()
        if len(data) > ROW_BYTES:
            raise LimitError("oversize")
        self.budget.take(len(data) + int(self.count > 0))
        self.parts.append(data)
        self.lines.append(_line(row))
        self.count += 1
        return self.count == len(self.items)

    def finish(self, projected):
        if self.count != len(self.items):
            raise ValueError("incomplete")
        header = dict(projection_version=VERSION, source_version=VERSION, host="local_pc",
                      dataset="operating", revision=self.revision, coverage=self.coverage,
                      sampled_at_utc=self.at.iso(), projected_at_utc=projected.iso())
        start = json.dumps(header, separators=(",", ":")).encode()[:-1] + b',"rows":['
        if len(start) + 2 + max(0, self.count - 1) > HEADER_BYTES:
            raise LimitError("oversize")
        self.budget.take(len(start) + 2)
        payload = start + b",".join(self.parts) + b"]}"
        cov = self.coverage
        n = cov["sample_count"]
        summary = (f"{n}/{TIMINGS} timings" if n else
                   "No measured answers this visit" if cov["state"] == "empty" else "Timings unavailable")
        if cov["truncated"]:
            summary += " · earlier omitted"
        if cov["partial"]:
            summary += " · incomplete"
        events = "Operational events · " + str(cov["event_count"])
        if cov["events_truncated"]:
            events += " · earlier omitted"
        text = "\n\n".join((
            "Overview · PC local\nAs of " + self.at.iso() + "\nRefreshed " + projected.iso(),
            *self.lines[:9], "Last Response · historical" if self.has_answer else "Last Response",
            self.lines[9], "Recorded Diagnostics\nThis visit only · newest first\n" + summary,
            "APP timer · historical\nExcludes approval waits, display, speech and delivery.",
            *self.lines[10:10+n], events, *self.lines[10+n:],
        ))
        return payload, text

