"""Last visible-text check shared by application and terminal presenters."""
from core.cloud_obligations import INSTRUCTION_VERSION, require_compatible


def check_candidate_presentation(result, user_text, owner, visible_text):
    """Inspect the exact text about to enter the UI and history, after sanitisation."""
    authority = result.core_authority
    failure = "The verified answer could not be safely displayed unchanged."
    try:
        decision = require_compatible(authority)
        if authority.turn.raw_text != user_text:
            raise ValueError("Different user turn.")
        if result.provider_kind == "cloud":
            grant = result.publication_grant
            if (grant is None or grant._source_authority is not authority
                    or grant._owner_id != owner or grant._decision is not decision):
                raise ValueError("Different cloud publication.")
            from core.router import parse_cloud_command
            grant.require(parse_cloud_command(user_text)[1])
            proof = grant._fulfilment
        elif result.provider_kind == "local_instruction":
            proof = result.instruction_fulfilment
        else:
            raise ValueError("Unknown candidate origin.")
        if decision.profile == INSTRUCTION_VERSION:
            from core.instructional_answer import validate_instruction_visible
            validate_instruction_visible(proof, visible_text, authority, owner_id=owner)
        else:
            failure = "The extracted quotation could not be safely displayed unchanged. No completed quotation is available."
            from core.cloud_public_quote import validate_visible
            if proof is not result.quote_fulfilment or result.provider_kind != "cloud":
                raise ValueError("Missing quotation receipt.")
            validate_visible(proof, visible_text)
        return visible_text, None
    except Exception:
        return failure, "The final presentation did not match the current verified candidate."
