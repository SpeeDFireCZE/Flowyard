# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where a form or a sign-in sends the browser on: only a path of this site (web/base.safe_next). CodeQL review of
7./8. 12.: a tab or a line break inside it is dropped by a browser ("/\t/evil.example" reads "//evil.example"), so
nothing but a plain path goes."""
from __future__ import annotations

import pytest

from flowyard.web.base import safe_next


@pytest.mark.parametrize("target", ["/\t/evil.example", "/\n/evil.example", "/\r/evil.example", "/ /evil.example",
                                    "//evil.example", "/\\evil.example", "https://evil.example", "", None, "/x\x00y"])
def test_anything_but_a_plain_path_of_this_site_goes_home(target):
    assert safe_next(target) == "/"


@pytest.mark.parametrize("target", ["/", "/workflows/7?saved=1#versions", "/settings?section=sign-in"])
def test_a_path_of_this_site_stays(target):
    assert safe_next(target) == target
