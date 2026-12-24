"""Genuine post-policy Core authority for approved quotation boundary tests.

This fixture does not grant permissions or bypass admission. General cloud
capability assertions retain their original inputs in the incumbent tests.
"""
from core.orchestrator import MaironCore
from core.authority_handoff import seal_prepared_turn
from core.conversation_claim_boundary import apply_conversational_claim_boundary

QUOTE_URL = "https://example.com/penguins"
QUOTE_PROMPT = (
    "Read https://example.com/penguins and quote from the extracted text, "
    "in its original language, one complete paragraph containing the exact phrase penguin habitat?"
)


def prepared_authority(text):
    decision = MaironCore().prepare_turn(text)
    apply_conversational_claim_boundary(
        turn=decision.turn, route=decision.epistemic_route, contract=decision.answer_contract,
    )
    return seal_prepared_turn(decision)


def quote_authority():
    return prepared_authority("/cloud " + QUOTE_PROMPT)
