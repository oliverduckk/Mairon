"""Independent catalogue, conversion, validator and contrast checks."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import mairon_theme as theme


KEYS = tuple("app_bg surface surface_hover accent border text_primary text_secondary "
             "text_muted success warning danger".split())

ORACLE = {
    "charcoal-pink": ("Charcoal & Pink", "1A1B2F 16213E 552C4A D44963 343157 F4F1F6 "
                      "B6B3C7 7D7A95 6CBF84 D6A85F D96872"),
    "paper-ink": ("Paper & Ink", "F3F5F8 FFFFFF DDE9F7 1856A4 66768A 17243A 334763 "
                  "475870 146C45 805000 AF2037"),
    "midnight-contrast": ("Midnight Contrast", "070B10 111923 1D3347 64E6FF 8DAEC9 "
                          "FFFFFF D9EAF5 AEC7DA 77E69A FFDA71 FF899C"),
}


def invalid(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError(f"{fn.__name__} accepted invalid input")


def stored(index=0, name=None):
    return dict(id=f"{index:032x}", name=name or f"Sample {index + 1}",
                colours=theme.MAIRON_THEME.copy())


def ratio(a, b):
    def light(colour):
        rgb = bytes.fromhex(colour[1:])
        components = [(v / 255 + .055) ** 2.4 / 1.055 ** 2.4 if v > 10
                      else v / 3294.6 for v in rgb]
        return .05 + sum(v * weight for v, weight in zip(components, (.2126, .7152, .0722)))

    one, two = light(a), light(b)
    return max(one / two, two / one)


def catalogue():
    assert set(ORACLE) == set(theme.PRESETS) == set(theme.PRESET_NAMES)
    assert theme.TOKENS == KEYS
    for key, (name, values) in ORACLE.items():
        expected = dict(zip(KEYS, ["#" + v for v in values.split()], strict=True))
        assert theme.PRESET_NAMES[key] == name and theme.PRESETS[key] == expected
        if key == "charcoal-pink":
            assert theme.MAIRON_THEME == expected
        a, b = (theme.resolve_palette(theme.PRESETS[key]) for _ in range(2))
        a["surface"] = "#000000"
        b["surface"] = "#333333"
        assert theme.PRESETS[key] == expected
        try:
            theme.PRESETS[key]["surface"] = "bad"
        except TypeError:
            pass
        else:
            raise AssertionError("Mutable preset")
    assert theme.FONT_PREFERENCES == ("Plus Jakarta Sans", "Inter", "Segoe UI")
    assert theme.CORNER_RADIUS == dict(panel=18, composer=20, chip=14)
    print("P01 exact catalogue 33/33, isolated copies and immutable originals")


def conversions():
    vectors = [(a, b, c) for a in (0, 127, 255) for b in (0, 127, 255) for c in (0, 127, 255)]
    for i in range(256):
        vectors.extend([(i, 0, 255), (255, i, 0), (0, 255, i)])
    for _, values in ORACLE.values():
        vectors.extend(tuple(bytes.fromhex(v)) for v in values.split())
    for vector in vectors:
        expected = "#" + bytes(vector).hex().upper()
        assert theme.rgb_to_hex(*vector) == expected
        assert theme.hex_to_rgb(expected) == vector
        assert theme.normalize_hex(expected[1:].lower()) == expected
        assert theme.rgb_to_hex(*theme.hex_to_rgb(expected)) == expected
    assert theme.rgb_to_hex("212", "073", "099") == theme.normalize_hex("d44963") == "#D44963"
    assert theme.hex_to_rgb("#D44963") == (212, 73, 99)
    print("P02 exact round trips", len(vectors))
    giant = "1" * 65537
    for value in ("", "#", "#abc", "##123456", "12345", "1234567", "12345678", "#abcdef11",
                  " #123456", "#112233 ", "00\x00122", "123456\n", "#00G567", "１２３４５６",
                  123456, False, None, giant):
        invalid(theme.hex_to_rgb, value)
    for value in ("", " ", "0 ", "１２", "01\n", "\x00", -1, 256, "256", True, 2., "-1",
                  "+1", "2.0", "1e2", None, "0000", giant):
        invalid(theme.rgb_to_hex, "0", value, "255")
    for v in [(), (1,), (1, 2), (1, 2, 3, 4)]:
        invalid(theme.rgb_to_hex, *v)
    print("P03 invalid lengths, encodings, types, bounds and oversized input rejected")


def names():
    for val in ("A", "B" * 40, "字" * 40, "x" + " " * 79, "City 2_3-B"):
        assert theme.normalize_name(val) == val.strip()
    assert theme.normalize_name("  E\u0301te\u0301 ") == "Été"
    for val in ("", " ", "a" * 41, "字" * 39 + "\U00010400", "a" + " " * 80, "\u0301test",
                "a\tb", "CON:", "..", "../x", "x\\y", "a\u202eb", "x😀", "a\x00b", None,
                "midnight CONTRAST", "Paper & Ink", "Charcoal & Pink", "A" * 65537):
        invalid(theme.normalize_name, val)
    invalid(theme.validate_custom, [stored(0, "Été"), stored(1, "ÉTÉ")])
    invalid(theme.validate_custom, [stored(), stored(0, "Unique")])
    invalid(theme.validate_custom, [stored(1), stored(0)])
    records = [stored(n) for n in range(8)]
    last = records[-1]["id"]
    records[-1]["name"] = "New name"
    assert theme.validate_custom(records)[-1]["id"] == last
    invalid(theme.validate_custom, records + [stored(8)])
    print("P04 normalized names, size, unique identity, eight editable slots")


def readability():
    checked = 0
    for raw in theme.PRESETS.values():
        roles = theme.resolve_palette(raw)
        assert {k: roles[k] for k in KEYS} == raw
        for field in KEYS[:3]:
            for role in ("text_primary", "muted", "secondary", "disabled", "success_text",
                         "warning_text", "danger_text", "accent_text", "on_hover"):
                assert ratio(roles[role], roles[field]) >= 4.5
                checked += 1
            for role in ("focus", "selection", "caret", "edge", "thumb"):
                assert ratio(roles[role], roles[field]) >= 3
                checked += 1
        for fg, bg in (("caption_text", "app_bg"), ("on_accent", "accent"),
                       ("selection_text", "selection"), ("disabled", "disabled_bg")):
            assert ratio(roles[fg], roles[bg]) >= 4.5
            checked += 1
    # Adjacent 8-bit greys straddle each threshold on white.
    for threshold, dark, light in ((4.5, "#767676", "#777777"), (3, "#949494", "#959595")):
        assert ratio(dark, "#FFFFFF") >= threshold > ratio(light, "#FFFFFF")
        assert theme.readable(dark, "#FFFFFF", threshold) == dark
        assert theme.readable(light, "#FFFFFF", threshold) == "#000000"
    assert theme.readable("#000000", "#000000") == "#FFFFFF"
    for bg in KEYS[:3]:
        bad = theme.MAIRON_THEME.copy()
        bad[bg] = bad["text_primary"]
        invalid(theme.resolve_palette, bad)
    print("P05 independent contrast pairs", checked, "and unrounded threshold tests")


def structural():
    copy = theme.MAIRON_THEME.copy()
    for field in KEYS:
        missing = copy.copy()
        missing.pop(field)
        invalid(theme.validate_palette, missing)
    invalid(theme.validate_palette, {**copy, "other": "#000000"})
    for v in ("#abcdef", "ABCDEF", "[exit]", {}, (0, 1, 2), 1, False):
        invalid(theme.validate_palette, {**copy, "border": v})
    invalid(theme.validate_selection, dict(kind="preset", id="fake"), [])
    invalid(theme.validate_selection, dict(kind="custom", id=stored()["id"]), [])
    for key in ("kind", "id"):
        invalid(theme.validate_selection, {"kind": "preset", "id": "paper-ink", key: []}, [])
    original = [stored()]
    isolated = theme.validate_custom(original)
    original[0]["colours"]["accent"] = "#000000"
    assert isolated[0]["colours"] == theme.MAIRON_THEME
    assert theme.normalize_hex("#d44963") == "#D44963"
    print("P06 typed palette and selection, no mutable alias")


if __name__ == "__main__":
    catalogue()
    conversions()
    names()
    readability()
    structural()
