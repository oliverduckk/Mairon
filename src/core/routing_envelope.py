"""Keep the transport instruction and the semantic task bound to one Core turn."""
from typing import NamedTuple
from weakref import ref
from contextvars import ContextVar


# Set only during Core preparation. This selects the native local policy before
# a contract is issued. It cannot upgrade a prepared contract for cloud use.
optional_cloud_available = ContextVar("optional_cloud_available", default=True)


class RoutingEnvelope(NamedTuple):
    original_text: str
    task_text: str
    purpose: str


def routing_envelope(text: str) -> RoutingEnvelope:
    if not isinstance(text, str):
        raise TypeError("A routed turn requires text.")
    if text.lower() == "/cloud" or text.lower().startswith("/cloud "):
        return RoutingEnvelope(text, text[6:].strip(), "explicit_cloud_request")
    return RoutingEnvelope(text, text, "local_request")


# Only the Core preparation path binds an envelope. A restored turn, an
# equal-looking tuple, or a copy of a prepared turn cannot transfer it.
_BINDINGS = {}


def bind_prepared_task(turn, envelope):
    if turn.raw_text != envelope.task_text or envelope != routing_envelope(envelope.original_text):
        raise ValueError("Routing envelope does not describe the classified text.")
    turn.raw_text = envelope.original_text
    turn.routing_envelope = envelope
    key = id(turn)
    _BINDINGS[key] = (ref(turn, lambda _: _BINDINGS.pop(key, None)), envelope)


def instructional_task(turn):
    """Recover the exact standalone instructional task from its issued turn."""
    from core.instructional_answer import instructional_request
    envelope = validated_envelope(turn)
    if envelope is None or instructional_request(envelope.task_text) is None:
        return None
    return envelope.task_text


def validated_envelope(turn):
    """Return only the active turn's issued envelope with its original text."""
    bound = _BINDINGS.get(id(turn))
    if bound is None or bound[0]() is not turn or turn.routing_envelope is not bound[1]:
        return None
    envelope = bound[1]
    if turn.raw_text != envelope.original_text:
        return None
    return envelope
