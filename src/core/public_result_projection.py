"""INT-02 bounded excerpts of already admitted public evidence.

These pure projections do not issue provenance. The caller must first verify
the original SEC-02 receipt and must finally admit the exact SDK payload.
Lengths are Python Unicode code points; the total is JSON UTF-8 bytes using
the same serialization settings as the cloud-export boundary.
"""
import json
import math

from core.external_data_admission import contains_secret


PROJECTION_METADATA_FIELDS = (
    "partial", "truncated", "original_content_characters",
    "retained_content_characters", "original_result_count",
    "retained_result_count", "omitted_result_count",
)


class PublicProjectionDenied(ValueError):
    """The original evidence cannot produce a safe useful public excerpt."""


def _deny():
    raise PublicProjectionDenied("Public evidence projection was not eligible.")


def _text(value):
    # Inspect the entire original field, including the portion to be omitted.
    if not isinstance(value, str) or not value.strip() or "\x00" in value or contains_secret(value):
        _deny()
    try:
        value.encode("utf-8")
    except UnicodeError:
        _deny()
    return value


def _url(value, public_url):
    value = _text(value)
    if len(value) > 1800:
        _deny()
    try:
        checked = public_url(value)
    except ValueError:
        _deny()
    if not isinstance(checked, str) or not checked:
        _deny()
    return checked


def _size(value):
    try:
        return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError, UnicodeError):
        _deny()


def _budget(value):
    if type(value) is not int or not 1 <= value <= 13500:
        _deny()


def _shrink_text(output, field_owner, field, max_bytes, update):
    """Keep the largest fitting prefix; never manufacture source punctuation."""
    original = field_owner[field]
    low, high = 1, len(original)
    best = None
    while low <= high:
        mid = (low + high) // 2
        field_owner[field] = original[:mid]
        update()
        if _size(output) <= max_bytes:
            best = mid
            low = mid + 1
        else:
            high = mid - 1
    if best is None:
        _deny()
    field_owner[field] = original[:best]
    update()
    if not field_owner[field].strip() or _size(output) > max_bytes:
        _deny()


def project_web_read(result, *, public_url, max_bytes=13500):
    """Project a genuine public read while preserving pre-adapter partiality."""
    _budget(max_bytes)
    if not isinstance(result, dict) or result.get("success") is not True:
        _deny()
    content = _text(result.get("content"))
    output = {"success": True, "url": _url(result.get("url"), public_url)}
    partial = False
    if result.get("focus") is not None:
        focus = _text(result["focus"])
        output["focus"] = focus[:500]
        partial = len(focus) > 500
    original_length = len(content)
    # Adapter markers are authoritative only as part of the verified original
    # receipt. Do not accept arbitrary strings or inconsistent numeric claims.
    if any(key in result for key in PROJECTION_METADATA_FIELDS):
        original_length = result.get("original_content_characters")
        retained = result.get("retained_content_characters")
        if (result.get("partial") is not True or result.get("truncated") is not True
                or type(original_length) is not int or type(retained) is not int
                or retained != len(content) or original_length <= retained):
            _deny()
        partial = True
    output["content"] = content[:7000]

    def update():
        if partial or len(output["content"]) < original_length:
            output.update(partial=True, truncated=True,
                          original_content_characters=original_length,
                          retained_content_characters=len(output["content"]))

    update()
    if _size(output) > max_bytes:
        partial = True
        _shrink_text(output, output, "content", max_bytes, update)
    return output


def project_web_search(result, *, public_url, max_bytes=13500):
    """Preserve source order, first five sources, and explicit omissions.

    Under aggregate pressure discard trailing sources first, then shorten the
    first remaining snippet. All original admitted fields are screened before
    either operation, including entries that will not be exported.
    """
    _budget(max_bytes)
    if not isinstance(result, dict) or result.get("success") is not True:
        _deny()
    entries = result.get("results")
    if not isinstance(entries, list) or not entries:
        _deny()
    output = {"success": True}
    partial = False
    for key in ("query", "topic", "time_range"):
        if result.get(key) is not None:
            value = _text(result[key])
            output[key] = value[:500]
            partial |= len(value) > 500
    projected = []
    for entry in entries:
        if not isinstance(entry, dict):
            _deny()
        clean = {}
        for key, limit in (("title", 280), ("content", 1600), ("published_date", 280)):
            if key == "published_date" and entry.get(key) is None:
                continue
            value = _text(entry.get(key))
            clean[key] = value[:limit]
            partial |= len(value) > limit
        clean["url"] = _url(entry.get("url"), public_url)
        if "score" in entry:
            score = entry["score"]
            if type(score) not in (int, float):
                _deny()
            try:
                if not math.isfinite(score):
                    _deny()
            except OverflowError:
                _deny()
            clean["score"] = score
        projected.append(clean)
    output["results"] = projected[:5]
    partial |= len(entries) > 5

    def update():
        if partial:
            output.update(partial=True, truncated=True,
                          original_result_count=len(entries),
                          retained_result_count=len(output["results"]),
                          omitted_result_count=len(entries) - len(output["results"]))

    update()
    while _size(output) > max_bytes and len(output["results"]) > 1:
        partial = True
        output["results"].pop()
        update()
    if _size(output) > max_bytes:
        partial = True
        update()
        _shrink_text(output, output["results"][0], "content", max_bytes, update)
    return output
