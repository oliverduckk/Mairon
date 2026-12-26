"""Device-local palette catalogue and pure presentation policy."""

import re
from types import MappingProxyType
import unicodedata


MAIRON_THEME = {
    # Oliver-selected Mairon palette.
    "app_bg": "#1A1B2F",
    "surface": "#16213E",
    "surface_hover": "#552C4A",
    "accent": "#D44963",
    "border": "#343157",

    # Supporting text colours selected for readable contrast while keeping
    # the cool, muted Mairon palette.
    "text_primary": "#F4F1F6",
    "text_secondary": "#B6B3C7",
    "text_muted": "#7D7A95",

    # State colours remain deliberately restrained.
    "success": "#6CBF84",
    "warning": "#D6A85F",
    "danger": "#D96872",
}


FONT_PREFERENCES = (
    "Plus Jakarta Sans",
    "Inter",
    "Segoe UI",
)


CORNER_RADIUS = {
    "panel": 18,
    "composer": 20,
    "chip": 14,
}


DEFAULT_ID = "charcoal-pink"
MAX_CUSTOM = 8
TOKENS = tuple(MAIRON_THEME)
PRESET_NAMES = MappingProxyType({
    DEFAULT_ID: "Charcoal & Pink",
    "paper-ink": "Paper & Ink",
    "midnight-contrast": "Midnight Contrast",
})


def _preset(*values):
    return MappingProxyType(dict(zip(TOKENS, values, strict=True)))


PRESETS = MappingProxyType({
    DEFAULT_ID: MappingProxyType(MAIRON_THEME.copy()),
    "paper-ink": _preset(
        "#F3F5F8", "#FFFFFF", "#DDE9F7", "#1856A4", "#66768A",
        "#17243A", "#334763", "#475870", "#146C45", "#805000", "#AF2037",
    ),
    "midnight-contrast": _preset(
        "#070B10", "#111923", "#1D3347", "#64E6FF", "#8DAEC9",
        "#FFFFFF", "#D9EAF5", "#AEC7DA", "#77E69A", "#FFDA71", "#FF899C",
    ),
})

_HEX = re.compile(r"#?[0-9a-fA-F]{6}")
_CHANNEL = re.compile(r"[0-9]{1,3}")
_ID = re.compile(r"[0-9a-f]{32}")
_BACKGROUNDS = ("app_bg", "surface", "surface_hover")


def normalize_hex(value):
    if type(value) is not str or len(value) not in (6, 7) or not _HEX.fullmatch(value):
        raise ValueError("Enter six hexadecimal digits with an optional leading #.")
    return "#" + value[-6:].upper()


def hex_to_rgb(value):
    canonical = normalize_hex(value)
    return tuple(int(canonical[i:i + 2], 16) for i in (1, 3, 5))


def rgb_to_hex(*channels):
    if len(channels) != 3:
        raise ValueError("Supply red, green and blue.")
    result = "#"
    for value in channels:
        if type(value) is str and len(value) <= 3 and _CHANNEL.fullmatch(value):
            value = int(value, 10)
        if type(value) is not int or not 0 <= value <= 255:
            raise ValueError("Enter RGB components from 0 to 255.")
        result += f"{value:02X}"
    return result


def normalize_name(value):
    if type(value) is not str or len(value) > 80:
        raise ValueError("Choose a shorter name.")
    value = unicodedata.normalize("NFC", value.strip(" "))
    if not 1 <= len(value) <= 40 or len(value.encode("utf-8")) > 120:
        raise ValueError("Use 1–40 characters and at most 120 UTF-8 bytes.")
    if unicodedata.category(value[0])[0] not in "LN":
        raise ValueError("Begin the name with a letter or number.")
    if any(ch not in " _-" and unicodedata.category(ch)[0] not in "LMN" for ch in value):
        raise ValueError("Use letters, numbers, spaces, hyphens or underscores.")
    if value.casefold() in (name.casefold() for name in PRESET_NAMES.values()):
        raise ValueError("Choose a name distinct from a preset.")
    return value


def _luminance(colour):
    def linear(component):
        c = component / 255
        return c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4

    red, green, blue = map(linear, hex_to_rgb(colour))
    return .2126 * red + .7152 * green + .0722 * blue


def contrast(a, b):
    first, second = _luminance(a), _luminance(b)
    return (max(first, second) + .05) / (min(first, second) + .05)


def readable(fg, bg, minimum=4.5):
    """Choose a visible foreground on one particular fill."""
    if contrast(fg, bg) >= minimum:
        return fg
    return max(("#000000", "#FFFFFF"), key=lambda colour: contrast(colour, bg))


def validate_palette(colours):
    """Strict storage boundary. Editor conversion happens before this check."""
    if (type(colours) not in (dict, MappingProxyType)
            or len(colours) != len(TOKENS) or set(colours) != set(TOKENS)):
        raise ValueError("A theme needs all eleven colour fields.")
    for key in TOKENS:
        if normalize_hex(colours[key]) != colours[key]:
            raise ValueError("Store canonical uppercase #RRGGBB colours.")
    for key in _BACKGROUNDS:
        if contrast(colours["text_primary"], colours[key]) < 4.5:
            raise ValueError(f"Primary text needs 4.5:1 contrast on {key.replace('_', ' ')}.")
    return {key: colours[key] for key in TOKENS}


def validate_custom(records):
    if type(records) is not list or len(records) > MAX_CUSTOM:
        raise ValueError("Keep at most eight custom themes.")
    previous = ""
    names = set()
    result = []
    for record in records:
        if (type(record) is not dict or len(record) != 3
                or set(record) != {"id", "name", "colours"}):
            raise ValueError("Invalid custom theme fields.")
        ident = record["id"]
        if (type(ident) is not str or len(ident) != 32 or not _ID.fullmatch(ident)
                or ident <= previous):
            raise ValueError("Invalid custom theme identity or order.")
        previous = ident
        name = normalize_name(record["name"])
        if name != record["name"] or name.casefold() in names:
            raise ValueError("Choose a unique normalized name.")
        names.add(name.casefold())
        result.append(dict(id=ident, name=name, colours=validate_palette(record["colours"])))
    return result


def validate_selection(selected, custom):
    """Resolve only a closed reference to a preset or an already validated list."""
    if type(selected) is not dict or len(selected) != 2 or set(selected) != {"kind", "id"}:
        raise ValueError("Select a known theme.")
    kind, ident = selected["kind"], selected["id"]
    if (type(kind) is str and type(ident) is str and len(ident) <= 32
            and ((kind == "preset" and ident in PRESETS)
                 or (kind == "custom" and type(custom) is list and len(custom) <= MAX_CUSTOM
                     and any(record["id"] == ident for record in custom)))):
        return selected.copy()
    raise ValueError("Select a known theme.")


def resolve_palette(colours=MAIRON_THEME):
    """Return isolated raw colours plus effective roles. Never persist derived keys."""
    if type(colours) not in (dict, MappingProxyType) or not all(k in colours for k in TOKENS):
        raise ValueError("Invalid theme.")
    palette = validate_palette({k: colours[k] for k in TOKENS})
    primary, accent = palette["text_primary"], palette["accent"]

    def shared(*preferences, minimum=4.5):
        # Primary text was checked on all three backgrounds during validation.
        for role in preferences:
            candidate = palette[role]
            if all(contrast(candidate, palette[k]) >= minimum for k in _BACKGROUNDS):
                return candidate
        return primary

    selection = shared("accent", minimum=3)
    muted = shared("text_muted", "text_secondary")
    palette.update(
        on_accent=readable(primary, accent),
        on_hover=primary,
        hover_text=primary,
        muted=muted,
        secondary=shared("text_secondary"),
        disabled=muted,
        disabled_bg=palette["surface_hover"],
        disabled_marker=primary,
        selection=selection,
        selection_text=readable(primary, selection),
        focus=selection,
        caret=selection,
        edge=shared("border", "text_secondary", minimum=3),
        thumb=shared("text_muted", "text_secondary", minimum=3),
        accent_text=shared("accent"),
        caption_text=readable(accent, palette["app_bg"]),
        success_text=shared("success"),
        warning_text=shared("warning"),
        danger_text=shared("danger"),
    )
    return palette
