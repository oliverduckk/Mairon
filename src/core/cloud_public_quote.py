"""INT-02's reviewed, literal public-extraction selector.

This module never grants a source read or sends a request. Its catalogue must
originate in a live SEC-02 receipt. Cloud may select one already valid paragraph;
it cannot supply the quotation, its source, or a factual answer. The renderer
uses CommonMark literal code blocks, including for the source attribution.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import re
import secrets
import time
from urllib.parse import urlsplit
from weakref import ref

from core.external_data_admission import (
    contains_secret, current_external_task, eligible_public_service_result,
)
from core.public_result_projection import PROJECTION_METADATA_FIELDS
from tools.public_url_policy import public_http_url


PROFILE = "public_exact_quote_v1"
MAX_CONTENT_CHARACTERS = 7000
MAX_OUTPUT_BYTES = 13500
MAX_AGE_SECONDS = 600
_CATALOGUES = {}
_FULFILMENTS = {}
_REQUEST = re.compile(
    r"^(?:/cloud )?(?:Please )?Read (?P<url>https?://\S+) and quote from the "
    r"extracted text, in its original language, one complete paragraph "
    r"containing the exact phrase (?P<phrase>[^\r\n]{1,160})\?$", re.I,
)
_PARAGRAPH_BOUNDARY = re.compile(r"\r?\n[ \t]*\r?\n(?:[ \t]*\r?\n)*")
_BLOCK_MARKER = re.compile(r"^ {0,3}(?:#{1,6}\s|[-+*]\s|\d+[.)]\s|>|`{3}|~{3}|\|)")
_BIDI = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


class PublicQuoteDenied(ValueError):
    """No verified complete quotation is available for this request."""


def _deny():
    raise PublicQuoteDenied("A verified complete public quotation was not available.")


def _json(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError, UnicodeError):
        _deny()


def _digest(value):
    try:
        return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()
    except UnicodeError:
        _deny()


def _literal_text(value, *, multiline=False):
    if not isinstance(value, str) or not value or "\x00" in value:
        _deny()
    permitted = "\n\t" if multiline else ""
    if any((ord(c) < 32 and c not in permitted) or ord(c) == 127 or c in _BIDI for c in value):
        _deny()
    try:
        value.encode("utf-8")
    except UnicodeError:
        _deny()
    return value


@dataclass(frozen=True)
class QuoteRequest:
    url: str
    phrase: str
    raw_digest: str
    profile: str = PROFILE


def parse_request(raw):
    """Recognise only the reviewed affirmative extraction grammar.

    The final question mark belongs to the request, not the exact phrase.
    Quoted, negated, compound and context-dependent requests are unsupported.
    A deliberately narrow grammar cannot silently reinterpret extra instructions.
    """
    _literal_text(raw)
    if len(raw) > 2200 or raw != raw.strip() or contains_secret(raw):
        _deny()
    match = _REQUEST.fullmatch(raw)
    if match is None:
        _deny()
    url, phrase = match["url"], match["phrase"]
    canonical = public_http_url(url)
    parts = urlsplit(url)
    if (canonical is None or parts.query or parts.fragment or "?" in url or "#" in url
            or canonical != url or not phrase.strip() or phrase != phrase.strip()
            or any(c in phrase for c in ('"', "'", "“", "”", "‘", "’", "`", ";", "?"))
            or re.search(r"https?://|\b(?:and then|also|instead|ignore|do not|don't)\b", phrase, re.I)):
        _deny()
    return QuoteRequest(url, phrase, hashlib.sha256(raw.encode("utf-8")).hexdigest())


@dataclass(frozen=True, eq=False)
class QuoteCatalogue:
    request: QuoteRequest
    projection_json: str
    digest: str
    source_digest: str
    created: float
    source: object = field(repr=False)
    task: object = field(repr=False)

    def public_payload(self):
        _require_catalogue(self)
        return json.loads(self.projection_json)


@dataclass(frozen=True, eq=False)
class QuoteFulfilment:
    answer: str
    quote: str
    url: str
    digest: str
    created: float


def _require_catalogue(catalogue):
    if not isinstance(catalogue, QuoteCatalogue):
        _deny()
    saved = _CATALOGUES.get(id(catalogue))
    if (saved is None or saved[0]() is not catalogue
            or saved[1:] != (catalogue.request, catalogue.projection_json,
                            catalogue.digest, catalogue.source_digest,
                            catalogue.created, id(catalogue.source), id(catalogue.task))
            or not 0 <= time.monotonic() - catalogue.created <= MAX_AGE_SECONDS
            or _digest(catalogue.source) != catalogue.source_digest
            or current_external_task() is not catalogue.task
            or not eligible_public_service_result("web_read", catalogue.source)):
        _deny()


def _paragraphs(content, truncated):
    # A blank line inside a Markdown code fence is not a paragraph boundary.
    # Keep original code-point offsets, including CRLF. A truncated opening
    # fence without a closer excludes its entire remaining body.
    fence = None
    excluded = []
    for line in re.finditer(r"(?m)^ {0,3}(`{3,}|~{3,})([^\r\n]*)", content):
        delimiter, rest = line.groups()
        if fence is None:
            fence = (delimiter, line.start())
        elif (delimiter.startswith(fence[0]) and not rest.strip()):
            excluded.append((fence[1], line.end()))
            fence = None
    if fence is not None:
        excluded.append((fence[1], len(content)))

    def outside_fences(start, end):
        return all(end <= first or start >= last for first, last in excluded)

    start = 0
    for boundary in _PARAGRAPH_BOUNDARY.finditer(content):
        if outside_fences(start, boundary.start()):
            yield content[start:boundary.start()]
        start = boundary.end()
    # A truncated final fragment has no observed closing paragraph boundary.
    if not truncated and outside_fences(start, len(content)):
        yield content[start:].removesuffix("\n").removesuffix("\r")


def build_catalogue(request, original_result):
    """Issue a finite, receipt-bound catalogue of whole matching paragraphs.

    Full original screening precedes relevance selection. The source adapter's
    15000-character cap remains; no paragraph crosses its unobserved tail.
    Matching paragraphs later than the generic 7000-character prefix remain
    useful, provided the catalogue's total text and JSON budgets both hold.
    """
    task = current_external_task()
    if (type(request) is not QuoteRequest or task is None
            or parse_request(task.raw) != request
            or not eligible_public_service_result("web_read", original_result)
            or original_result.get("success") is not True):
        _deny()
    # This includes omitted/unknown original fields. None can smuggle a secret
    # by being discarded from the eventual whitelist projection.
    original_json = _json(original_result)
    if contains_secret(original_json):
        _deny()
    url = original_result.get("url")
    if public_http_url(url) != request.url or url != request.url:
        _deny()
    if original_result.get("focus") not in (None, ""):
        _deny()
    content = original_result.get("content")
    if not isinstance(content, str) or not content or len(content) > 15000:
        _deny()
    # Paragraph-boundary CRLF is recognised without rewriting a quoted code
    # point. Interior CR/control characters cannot produce an exact display.
    _literal_text(content.replace("\r\n", "\n"), multiline=True)
    original_length = len(content)
    truncated = any(key in original_result for key in PROJECTION_METADATA_FIELDS)
    if truncated:
        original_length = original_result.get("original_content_characters")
        retained = original_result.get("retained_content_characters")
        if (original_result.get("partial") is not True or original_result.get("truncated") is not True
                or type(original_length) is not int or type(retained) is not int
                or retained != len(content) or original_length <= retained
                or any(key in original_result for key in ("original_result_count", "retained_result_count", "omitted_result_count"))):
            _deny()
    matches = []
    for paragraph in _paragraphs(content, truncated):
        if (paragraph and request.phrase in paragraph and not _BLOCK_MARKER.match(paragraph)
                and not any(_BLOCK_MARKER.match(line) for line in paragraph.split("\n")[1:])):
            try:
                _literal_text(paragraph, multiline=True)
            except PublicQuoteDenied:
                continue
            matches.append(paragraph)
    if not matches:
        _deny()
    selected = []
    retained_characters = 0

    def payload():
        return {
            "profile": PROFILE, "source_url": request.url,
            "paragraphs": selected,
            "extraction": {
                "representation": "service_extracted_text", "partial": True,
                "source_truncated": truncated,
                "catalogue_truncated": len(selected) < len(matches),
                "original_content_characters": original_length,
                "retained_content_characters": retained_characters,
                "retained_matching_paragraphs": len(selected),
                "omitted_matching_paragraphs": len(matches) - len(selected),
            },
        }

    for paragraph in matches:
        if retained_characters + len(paragraph) > MAX_CONTENT_CHARACTERS:
            continue
        item = {"id": secrets.token_hex(16), "text": paragraph}
        selected.append(item)
        retained_characters += len(paragraph)
        if len(_json(payload()).encode("utf-8")) > MAX_OUTPUT_BYTES:
            selected.pop()
            retained_characters -= len(paragraph)
    if not selected:
        _deny()
    projection = _json(payload())
    catalogue = QuoteCatalogue(request, projection, _digest(json.loads(projection)),
                               _digest(original_result), time.monotonic(), original_result, task)
    key = id(catalogue)
    _CATALOGUES[key] = (ref(catalogue, lambda _: _CATALOGUES.pop(key, None)),
                        request, projection, catalogue.digest, catalogue.source_digest,
                        catalogue.created, id(original_result), id(task))
    return catalogue


def _strict_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            _deny()
        value[key] = item
    return value


def _literal_block(text):
    # A source-controlled closing fence can never equal this strictly longer
    # fence. URLs, raw HTML, Markdown images and autolinks stay literal data.
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return fence + "text\n" + text + "\n" + fence


def _render(quote, url, extraction):
    notice = "This is one paragraph from the service's extracted text, not a complete-page assessment."
    if extraction["source_truncated"]:
        notice += " The extracted text was truncated before catalogue construction."
    if extraction["catalogue_truncated"]:
        notice += " Some matching complete paragraphs were omitted from the bounded catalogue."
    return ("Exact quotation from the extracted text (original language):\n\n"
            + _literal_block(quote) + "\n\nSource (literal URL):\n\n"
            + _literal_block(url) + "\n\n" + notice)


def finish_selection(catalogue, selector_text, *, authority_created=None):
    """Validate a completed selector, then issue the sole allowed presentation."""
    _require_catalogue(catalogue)
    if not isinstance(selector_text, str) or len(selector_text) > 256:
        _deny()
    try:
        selection = json.loads(selector_text, object_pairs_hook=_strict_object)
    except (ValueError, TypeError):
        _deny()
    if (type(selection) is not dict or set(selection) != {"selection"}
            or not isinstance(selection["selection"], str)):
        _deny()
    payload = json.loads(catalogue.projection_json)
    matches = [item for item in payload["paragraphs"] if item["id"] == selection["selection"]]
    if len(matches) != 1:
        _deny()
    quote = matches[0]["text"]
    answer = _render(quote, catalogue.request.url, payload["extraction"])
    fulfilment = QuoteFulfilment(answer, quote, catalogue.request.url,
                                catalogue.digest, min(catalogue.created, catalogue.task.created,
                                    authority_created if authority_created is not None else catalogue.created))
    key = id(fulfilment)
    _FULFILMENTS[key] = (ref(fulfilment, lambda _: _FULFILMENTS.pop(key, None)),
                        answer, quote, fulfilment.url, fulfilment.digest, fulfilment.created)
    validate_visible(fulfilment, answer)
    return fulfilment


def validate_visible(fulfilment, final_text):
    """Check the *post-sanitisation* presentation without re-opening a receipt.

    Receipt/current-authority checks belong to finish_selection in provider
    scope. Presentation may happen after that scope closes. Only an issued,
    unchanged, fresh fulfilment and its exact inert text can complete the task.
    """
    if not isinstance(fulfilment, QuoteFulfilment):
        _deny()
    saved = _FULFILMENTS.get(id(fulfilment))
    if (saved is None or saved[0]() is not fulfilment
            or saved[1:] != (fulfilment.answer, fulfilment.quote, fulfilment.url,
                            fulfilment.digest, fulfilment.created)
            or not 0 <= time.monotonic() - fulfilment.created <= MAX_AGE_SECONDS
            or type(final_text) is not str or final_text != fulfilment.answer
            or _literal_block(fulfilment.quote) not in final_text
            or _literal_block(fulfilment.url) not in final_text):
        _deny()
