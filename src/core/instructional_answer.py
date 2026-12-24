"""Core publication of closed, reference-backed definition and worked-example units.

Both models can propose the same wire representation. Only local reference
records define the subject, supported relation and calculations. The common
generated-public semantic acceptance observer retains its shadow-only role.
"""
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
from itertools import accumulate
import json
from operator import mul
import re
from threading import Lock
from types import MappingProxyType
from weakref import WeakKeyDictionary, WeakValueDictionary

from core.answer_candidate import AnswerCandidate, CandidateOrigin
from core.evidence import Evidence, EvidenceBundle, EvidenceKind, EvidenceStatus
from core.instructional_references import INSTRUCTIONS


PROFILE = "instructional_answer_v1"
_REFERENCES = MappingProxyType({record.concept: record for record in INSTRUCTIONS})
_QUESTION = re.compile(
    r"(?:please )?(?:explain|what is|define) (?:the )?([a-z]+(?: [a-z]+){0,3})[.?!]?",
    re.IGNORECASE | re.ASCII,
)


@dataclass(frozen=True)
class InstructionalRequest:
    concept: str


def instructional_request(text):
    """Select a reviewed public subject only when it is the entire task."""
    if type(text) is not str or len(text) > 128:
        return None
    match = _QUESTION.fullmatch(text)
    if match:
        concept = match[1].lower()
        if concept in _REFERENCES:
            return InstructionalRequest(concept)
    return None


def _record(request):
    if type(request) is not InstructionalRequest or request.concept not in _REFERENCES:
        raise ValueError("Unknown instructional subject.")
    return _REFERENCES[request.concept]


def _numbers(values):
    return ", ".join(str(value) for value in values)


def _predecessors(values):
    return list(range(values[0], -1, -1))


def _products_on_return(calls):
    # The last call is the base case at 0. On return each calling input is
    # multiplied by the previous result, starting with the base value of 1.
    return list(accumulate(reversed(calls[:-1]), mul, initial=1))


@dataclass(frozen=True)
class Operation:
    instruction: str
    evaluate: Callable[[list[int]], list[int]]
    sentence: str


# The executable vocabulary is bounded. Subject content cannot supply code,
# free prose, formats, arbitrary dependencies or tool names to the evaluator.
_OPERATIONS = MappingProxyType({
    "recursive_predecessors": Operation(
        "list successive recursive call inputs, from the chosen number down to 0 inclusive",
        _predecessors,
        "To find {name} of {first}, the function calls itself with an input one smaller each time. "
        "The call inputs are {values}.",
    ),
    "return_products": Operation(
        "list results in return order, starting with 1 at 0, then multiplying by each returning input",
        _products_on_return,
        "The base case at 0 returns 1 without another call. On return, each caller multiplies "
        "its input by the previous result. The successive results are {values}.",
    ),
    "total": Operation(
        "give a one-element list containing the sum of the input values",
        lambda values: [sum(values)],
        "For {name} {inputs}, the total is {last}.",
    ),
    "count": Operation(
        "give a one-element list containing the number of input values",
        lambda values: [len(values)],
        "There are {last} {name}.",
    ),
})


def public_instructions(request):
    """Render a public protocol exclusively from independently registered fields."""
    record = _record(request)
    rows = " ".join(
        f"Work row {index}: {_OPERATIONS[name].instruction}."
        for index, (name, _) in enumerate(record.work, start=1)
    )
    return (
        "Construct one integer worked example. Return only a JSON object with exactly "
        "definition, relation, inputs, work, result. "
        f"Use definition ID {record.definition_id!r} and relation ID {record.relation_id!r} "
        "(JSON strings). Choose an inputs array of "
        f"{record.minimum_inputs} to {record.maximum_inputs} integers, each between "
        f"{record.minimum_value} and {record.maximum_value} inclusive. "
        f"Supply work as an array of arrays in this order. {rows} "
        "Give the final value as result [numerator, denominator] in lowest terms, "
        "with a positive denominator. Do not include prose or other keys."
    )


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Repeated instructional field.")
    return result


def _decode(text):
    if type(text) is not str or len(text) > 1024 or not text.isascii():
        raise ValueError("Invalid instructional candidate.")
    try:
        data = json.loads(text, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise ValueError("Invalid instructional candidate.") from None
    if type(data) is not dict or set(data) != {"definition", "relation", "inputs", "work", "result"}:
        raise ValueError("Incomplete instructional candidate.")
    return data


def _integer_row(values):
    return type(values) is list and all(type(value) is int for value in values)


def local_reference_example(request):
    """Build a local worked example without using any candidate-provided facts."""
    record = _record(request)
    inputs = [min(record.maximum_value, record.minimum_value + i)
              for i in range(record.minimum_inputs)]
    rows = [inputs]
    for operation, dependency in record.work:
        rows.append(_OPERATIONS[operation].evaluate(rows[dependency]))
    denominator = rows[record.denominator_row][-1] if record.denominator_row is not None else 1
    result = Fraction(rows[record.numerator_row][-1], denominator)
    return json.dumps({"definition": record.definition_id, "relation": record.relation_id,
                       "inputs": inputs, "work": rows[1:],
                       "result": [result.numerator, result.denominator]})


def _checked_candidate(request, text, contract):
    """Validate every derived operand and unit before constructing canonical evidence."""
    record = _record(request)
    data = _decode(text)
    if data["definition"] != record.definition_id or data["relation"] != record.relation_id:
        raise ValueError("Candidate relation does not explain the requested concept.")
    inputs = data["inputs"]
    if (not _integer_row(inputs) or not record.minimum_inputs <= len(inputs) <= record.maximum_inputs
            or not all(record.minimum_value <= value <= record.maximum_value for value in inputs)):
        raise ValueError("Invalid example operands.")
    proposed_work = data["work"]
    if type(proposed_work) is not list or len(proposed_work) != len(record.work):
        raise ValueError("Missing explanation units.")

    rows = [inputs]
    sentences = []
    for (operation, dependency), supplied in zip(record.work, proposed_work):
        primitive = _OPERATIONS[operation]
        calculated = primitive.evaluate(rows[dependency])
        if not _integer_row(supplied) or supplied != calculated:
            raise ValueError("Incorrect explanation unit.")
        rows.append(calculated)
        sentences.append(primitive.sentence.format(
            name=record.example_name, first=inputs[0], inputs=_numbers(inputs),
            values=_numbers(calculated), last=calculated[-1],
        ))
    numerator = rows[record.numerator_row][-1]
    denominator = rows[record.denominator_row][-1] if record.denominator_row is not None else 1
    result = Fraction(numerator, denominator)
    if not _integer_row(data["result"]) or data["result"] != [result.numerator, result.denominator]:
        raise ValueError("Incorrect example result.")
    if record.denominator_row is not None:
        sentences.append(f"Dividing {numerator} by {denominator} gives {result}.")
    else:
        sentences.append(f"The result is {result}.")

    definition = Evidence(
        claim=record.definition, evidence_id=record.definition_id,
        kind=EvidenceKind.PUBLIC_SOURCE, status=EvidenceStatus.ADMISSIBLE,
        provenance="local_reviewed_instructional_reference", confidence="reviewed",
        authority_scope="instructional_definition", source_name="Python 3.12.10 documentation",
        source_url=record.definition_source.url,
        data={"source_file_sha256": record.definition_source.file_sha256, "concept": record.concept},
    )
    example = Evidence(
        claim=" ".join(sentences), evidence_id=record.relation_id,
        kind=EvidenceKind.CORE_RESULT, status=EvidenceStatus.ADMISSIBLE,
        provenance="local_checked_instructional_derivation", confidence="calculated",
        authority_scope="worked_example_only", source_name="Python 3.12.10 documentation",
        source_url=record.relation_source.url,
        data={"source_file_sha256": record.relation_source.file_sha256, "definition": record.definition_id,
              "recipe": record.work, "inputs": inputs, "rows": rows[1:],
              "result": [result.numerator, result.denominator], "version": PROFILE},
    )
    evidence = EvidenceBundle(
        authority=contract.authority, evidence=[definition, example], success=True, canonical=True,
    )
    return AnswerCandidate(
        text=definition.claim + "\n\n" + example.claim,
        origin=CandidateOrigin.GENERATED, contract=contract, evidence=evidence,
    )


def _evidence_digest(candidate):
    encoded = json.dumps(candidate.evidence.to_dict(), ensure_ascii=True, allow_nan=False,
                         sort_keys=True, separators=(",", ":"))
    return sha256(encoded.encode("ascii")).digest()


@dataclass(frozen=True, eq=False)
class InstructionFulfilment:
    candidate: AnswerCandidate

    @property
    def answer(self):
        return self.candidate.text


_FULFILMENTS = WeakKeyDictionary()
_ISSUED_TURNS = WeakValueDictionary()
_ISSUANCE_LOCK = Lock()
_OWNER_UNSPECIFIED = object()


def finish_instruction(request, text, authority):
    """Mint a presentation receipt only inside the exact current Core turn."""
    from core.cloud_obligations import require_compatible
    from tools.tool_admission import current_turn_authority, current_turn_owner
    if authority is None or current_turn_authority() is not authority:
        raise ValueError("Missing active instructional authority.")
    decision = require_compatible(authority)
    if decision.profile != PROFILE or decision.request is not request:
        raise ValueError("Instructional candidate has no matching plan.")
    candidate = _checked_candidate(request, text, authority.runtime)
    fulfilment = InstructionFulfilment(candidate)
    # One accepted candidate per prepared turn even if two provider callers
    # race. The entry lasts for the lifetime of the authority, independently
    # of whether a particular consumer retains its publication receipt.
    with _ISSUANCE_LOCK:
        if id(authority) in _ISSUED_TURNS or require_compatible(authority) is not decision:
            raise ValueError("Instructional turn is unavailable for publication.")
        _ISSUED_TURNS[id(authority)] = authority
        _FULFILMENTS[fulfilment] = (authority, decision, candidate, candidate.text,
                                   current_turn_owner(), _evidence_digest(candidate))
    return fulfilment


def validate_instruction_visible(fulfilment, text, authority, *, owner_id=_OWNER_UNSPECIFIED):
    """Validate the issued, unexpired plan and complete post-sanitisation text."""
    from core.cloud_obligations import require_compatible
    if type(fulfilment) is not InstructionFulfilment:
        raise ValueError("Missing instructional publication receipt.")
    saved = _FULFILMENTS.get(fulfilment)
    if (saved is None or saved[0] is not authority or saved[2] is not fulfilment.candidate
            or (owner_id is not _OWNER_UNSPECIFIED and owner_id != saved[4])
            or type(text) is not str or text != saved[3] or fulfilment.answer != text
            or fulfilment.candidate.origin is not CandidateOrigin.GENERATED
            or fulfilment.candidate.contract != authority.runtime
            or _evidence_digest(fulfilment.candidate) != saved[5]
            or require_compatible(authority) is not saved[1]):
        raise ValueError("Instructional presentation no longer matches the accepted answer.")
