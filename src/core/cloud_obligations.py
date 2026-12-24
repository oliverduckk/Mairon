"""INT-02 reviewed cloud compatibility, v1. No contract prose is exported.

Process-local seals protect trusted integration seams, not hostile Python code.
Complex semantic obligations have no cloud enforcer and are refused, even if a
model promises to follow them. Lexical detectors are not proof of arbitrary
prose semantics. Both admitted plans use bounded, locally verified renderers.
"""
import hashlib
import json
from dataclasses import dataclass, fields
import re
from threading import Lock
import time
from weakref import ref

from core.answer_contract_runtime import runtime_from_answer_contract

POLICY_VERSION = "public_exact_quote_v1"
INSTRUCTION_VERSION = "instructional_answer_v1"
# Reviewed order in build_answer_contract's factual-question policy. Each
# obligation is enforced by the renderer's closed representation. Pin the
# entire ordered rule list below, so additions/removals never inherit coverage.
_FACTUAL_COVERAGE = (
    "current_question_first", "no_unrelated_callback", "no_stale_topic",
    "stop_at_task_completion", "no_joke_first", "no_unverified_personality",
    "no_unrequested_forecast", "no_prediction_filler",
)
_INSTRUCTION_POLICY = {
    True: "c4009ef8530dd4ec17e6461a0e1a7e9a281d2ba8ef5ca228c09c5fbc3edbc3c8",
    False: "a33ceb2f1335c5c6c2e88af9d54a82451031f58f696edfa8b7c58bf0981bce53",
}
_SEALS = {}
_DECISIONS = {}
_ISSUED_AT = {}
_ROUTES = {}
_CONTINUED = set()
_DISPATCH_LOCK = Lock()

def claim_provider_continuation(authority):
    """Select cloud dispatch or local continuation once for a prepared turn."""
    with _DISPATCH_LOCK:
        require_seal(authority)
        key = id(authority)
        if key in _CONTINUED:
            raise ValueError("The prepared turn already selected a provider continuation.")
        _CONTINUED.add(key)



@dataclass(frozen=True)
class CompatibilityDecision:
    profile: str
    request: object
    contract_digest: str
    issued_at: float
    allowed_tools: tuple = ("web_read",)
    factual_obligations: tuple = _FACTUAL_COVERAGE


def _forget(key):
    _SEALS.pop(key, None)
    _DECISIONS.pop(key, None)
    _ISSUED_AT.pop(key, None)
    _ROUTES.pop(key, None)
    _CONTINUED.discard(key)


def _turn_fingerprint(turn):
    # Legacy typed test adapters omit raw_text at sealing. The grant separately
    # binds it before egress; every other Core turn field stays sealed.
    values = {k: v for k, v in vars(turn).items() if k != "raw_text"}
    if "_workflow_followup" in values:
        from core.workflow_continuity import WorkflowEntry, WorkflowState
        marker = values["_workflow_followup"]
        if type(marker) is not tuple or len(marker) != 4:
            raise ValueError("Malformed workflow binding.")
        state, sequence, entry, text = marker
        if (type(state) is not WorkflowState or type(entry) is not WorkflowEntry
                or not state.valid(entry.owner) or state.sequence != sequence
                or state.text != text or turn.raw_text != text
                or state.get(entry.kind) is not entry):
            raise ValueError("Invalid local workflow continuation.")
        # This local-only marker contains process capabilities. Bind their
        # identity and sealed contents without serialising an object graph.
        values["_workflow_followup"] = (id(marker), id(state), sequence, text, entry.snapshot())
    return hashlib.sha256(json.dumps(values,
        sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


def _fingerprint(runtime):
    values = {f.name: getattr(runtime, f.name) for f in fields(runtime)
              if f.name != "original_evidence"}
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False,
                                    allow_nan=False).encode("utf-8")).hexdigest()


def _policy_snapshot(authority, route):
    # Include private evidence in a process-local digest only. Unsupported
    # metadata must not become a route to local fallback after it has changed.
    from core.evidence import Evidence, EvidenceBundle
    from types import MappingProxyType

    def encode(value):
        if type(value) in (Evidence, EvidenceBundle):
            return vars(value)
        if type(value) is MappingProxyType:
            return dict(value)
        raise TypeError("Unreviewable policy data.")

    policy = [vars(authority.contract), vars(route), sorted(vars(authority.runtime))]
    return hashlib.sha256(json.dumps(policy, default=encode, sort_keys=True,
        ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


def register_seal(authority, route):
    """Called only after the application-policy seal; local opaque evidence survives."""
    try:
        mark = _fingerprint(authority.runtime)
        turn_mark = _turn_fingerprint(authority.turn)
        policy_mark = _policy_snapshot(authority, route)
    except (TypeError, ValueError, RecursionError):
        mark = None
        turn_mark = None
        policy_mark = None
    key = id(authority)
    raw = getattr(authority.turn, "raw_text", None)
    _ROUTES[key] = (route, dict(vars(route)))
    _ISSUED_AT[key] = time.monotonic()
    _SEALS[key] = (ref(authority, lambda _: _forget(key)),
                   authority.runtime, authority.contract, authority.turn,
                   mark, raw, (authority.verification_required,
                               authority.private_data_required, authority.live_data_required), turn_mark, policy_mark)


def require_seal(authority):
    saved = _SEALS.get(id(authority))
    if saved is None or saved[0]() is not authority:
        raise ValueError("Unissued cloud authority.")
    route, snapshot = _ROUTES[id(authority)]
    if vars(route) != snapshot or not 0 <= time.monotonic() - _ISSUED_AT[id(authority)] <= 600:
        raise ValueError("Changed or expired Core route.")
    _, runtime, contract, turn, mark, raw, flags, turn_mark, policy_mark = saved
    if getattr(turn, "routing_envelope", None) is not None:
        from core.routing_envelope import validated_envelope
        if validated_envelope(turn) is None:
            raise ValueError("Unissued or changed routing envelope.")
    if (runtime is not authority.runtime or contract is not authority.contract
            or turn is not authority.turn or mark is None
            or _fingerprint(runtime) != mark
            or _fingerprint(runtime_from_answer_contract(contract)) != mark
            or turn_mark != _turn_fingerprint(turn)
            or policy_mark != _policy_snapshot(authority, route)
            or runtime.original_evidence is not authority.evidence
            or getattr(contract, "evidence", None) is not authority.evidence
            or flags != (authority.verification_required, authority.private_data_required,
                         authority.live_data_required)
            or (getattr(turn, "raw_text", None) != raw)
            or getattr(turn, "intent", None) != runtime.intent):
        raise ValueError("Changed cloud authority.")


def require_compatible(authority, prompt=None):
    """Compile the reviewed proof plan without weakening the sealed contract.

    The policy-source digest pins universal language/grounding instructions as
    well as the typed fields. Changed or additional obligations require review.
    No contract prose is sent to the cloud. False permissions are enforced by
    the quotation representation, not by semantic guesses about generated prose.
    """
    from core.answer_contract import AnswerContract
    from core.epistemic_router import EpistemicRoute
    from core.cloud_public_quote import parse_request
    require_seal(authority)
    if not 0 <= time.monotonic() - _ISSUED_AT[id(authority)] <= 600:
        raise ValueError("Expired cloud authority.")
    r, c = authority.runtime, authority.contract
    route = _ROUTES[id(authority)][0]
    instructional = r.epistemic_mode == "bounded_instructional_explanation"
    if (type(route) is not EpistemicRoute or set(vars(route)) != {
            "authority", "mode", "verification_required", "allow_model_memory",
            "live_data_required", "private_data_required", "reason"}
            or route.allow_model_memory is not False
            or route.verification_required is not True
            or route.live_data_required is not False or route.private_data_required is not False):
        raise ValueError("Unreviewed Core route obligations.")
    if (type(c) is not AnswerContract or set(vars(c)) != {
            "task", "speech_act", "intent", "subject", "authority", "epistemic_mode",
            "required_claims", "forbidden_behaviours", "allow_recommendations",
            "allow_new_factual_claims", "allow_follow_up_question", "evidence",
            "resolved_referents", "metadata"}
            or set(vars(r)) != {"task", "speech_act", "intent", "subject", "authority",
                "epistemic_mode", "allow_recommendations", "allow_new_factual_claims",
                "allow_follow_up_question", "model_instruction", "required_claims",
                "verified_evidence_claims", "forbidden_behaviours", "resolved_referents",
                "metadata", "original_evidence", "source"}):
        raise ValueError("Unreviewed cloud contract type.")
    # Pin the reviewed instruction output, independently of Python's AST version.
    rendered = hashlib.sha256(r.model_instruction.encode("utf-8")).hexdigest()
    instruction_policy = _INSTRUCTION_POLICY if instructional else {
            True: "a363d130f660c06f62d44e2896acedd6ede3362132aee50a1106913290ab4fa6",
            False: "20304c1a066f34bcaed005fa01ff89f0b2fe5b4b959bedf03f05502d1542994b",
        }
    if rendered != instruction_policy.get(r.allow_follow_up_question):
        raise ValueError("Unreviewed Core instruction policy.")
    if (r.task != "factual_question" or r.intent != r.task or r.speech_act != "question"
            or r.subject is not None or r.source != "structured"
            or (r.authority, r.epistemic_mode) != (
                ("local_instructional_reference", "bounded_instructional_explanation")
                if instructional else ("public_web", "public_source_verified"))
            or authority.verification_required is not True
            or authority.private_data_required or authority.live_data_required
            or r.allow_recommendations is not False or r.allow_new_factual_claims is not False
            or type(r.allow_follow_up_question) is not bool
            or any(type(getattr(c, k)) is not bool for k in ("allow_recommendations", "allow_new_factual_claims", "allow_follow_up_question"))
            or r.required_claims or r.verified_evidence_claims or r.metadata
            or r.resolved_referents or r.original_evidence is not None or authority.evidence is not None
            or getattr(authority.turn, "requested_action", None)
            or getattr(authority.turn, "_workflow_followup", None) is not None
            or getattr(authority.turn, "_local_write_request", None) is not None
            or getattr(authority.turn, "requires_private_data", False)
            or getattr(authority.turn, "requires_live_data", False)
            or getattr(authority.turn, "resolved_referents", None)
            or getattr(authority.turn, "is_follow_up", False)):
        raise ValueError("Unsupported mandatory cloud obligation.")
    rules_digest = hashlib.sha256(json.dumps(r.forbidden_behaviours, ensure_ascii=False).encode()).hexdigest()
    if rules_digest != "765c46f94755967e2cb216e72383b5a75f8a31018dbc16d7a6cb333695cbf394":
        raise ValueError("Unreviewed mandatory cloud rule.")
    raw = getattr(authority.turn, "raw_text", None)
    if instructional:
        from core.routing_envelope import instructional_task
        from core.instructional_answer import instructional_request
        task = instructional_task(authority.turn)
        if task is None or (prompt is not None and prompt != task):
            raise ValueError("Instructional task does not match prepared authority.")
        request = instructional_request(task)
        if request is None or authority.turn.unresolved_referents or authority.turn.entities:
            raise ValueError("Instructional task has no supported independent basis.")
        decision = CompatibilityDecision(INSTRUCTION_VERSION, request, _fingerprint(r),
                                         _ISSUED_AT[id(authority)], allowed_tools=())
        return _remember_decision(authority, decision)
    from core.routing_envelope import validated_envelope
    if validated_envelope(authority.turn) is None:
        raise ValueError("Quotation lacks its original prepared routing envelope.")
    request = parse_request(raw)
    # Core records “its” in the required fixed clause “in its original language”.
    # The grammar binds it to this URL's extracted text. Other referents or an
    # additional occurrence in either variable slot have no reviewed meaning.
    unresolved = authority.turn.unresolved_referents
    if unresolved != [] and not (unresolved == ["its"] and
            not re.search(r"\bits\b", request.url + " " + request.phrase, re.I)):
        raise ValueError("Unresolved cloud reference.")
    if prompt is not None:
        clean = raw.strip()
        if clean.lower().startswith("/cloud "):
            clean = clean[7:].strip()
        if clean != prompt:
            raise ValueError("Cloud request does not match the prepared turn.")
    decision = CompatibilityDecision(POLICY_VERSION, request, _fingerprint(r), _ISSUED_AT[id(authority)])
    return _remember_decision(authority, decision)


def _remember_decision(authority, decision):
    prior = _DECISIONS.setdefault(id(authority), decision)
    if prior != decision:
        raise ValueError("Changed compatibility decision.")
    return prior

