# SPDX-License-Identifier: AGPL-3.0-or-later
"""flowyard.text_keys: the characters that never belong in an address or a name."""
from flowyard.text_keys import LINE_BREAKS, has_control_characters


def test_c0_c1_and_del_are_control_characters():
    """Left from the overview review: C1 (U+0080-U+009F) slipped through."""
    for character in ("\x00", "\t", "\x1f", "\x7f", "\x80", "\x85", "\x9f"):
        assert has_control_characters(f"a{character}b"), repr(character)
    for text in ("Účtenky", "naïve café", "€ 5", "\xa0"):
        assert not has_control_characters(text), text
    assert not has_control_characters("a\nb", allowed=LINE_BREAKS)
