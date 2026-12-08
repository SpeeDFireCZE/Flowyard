# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 63 (the owner, 8. 12.): under the cron, one sentence that says the rule, in the reader's language. Flowyard's
own wording, made from the reading the scheduler uses."""
from __future__ import annotations

import pytest

from flowyard import cron, cron_words

SAYS = [
    ("* 7-18 * * 1-5", "Every minute from 7:00 to 18:59, Monday to Friday.",
     "Každou minutu od 7:00 do 18:59, ve dnech pondělí až pátek."),
    ("0 8 * * *", "At 8:00 every day.", "V 8:00 každý den."),
    ("*/15 * * * *", "Every 15 minutes.", "Každých 15 minut."),
    ("*/2 * * * *", "Every 2 minutes.", "Každé 2 minuty."),
    ("* * * * *", "Every minute.", "Každou minutu."),
    ("0 0 1 jan,jul *", "At 0:00 on day 1 of the month, in January and July.",
     "V 0:00, 1. den v měsíci, v měsících leden a červenec."),
    ("30 2 * * 0", "At 2:30 on Sunday.", "Ve 2:30 v neděli."),
    ("0 8,12 * * 1,3,5", "At 8:00 and 12:00, Monday, Wednesday and Friday.",
     "V 8:00 a 12:00, ve dnech pondělí, středa a pátek."),
    ("0 8 1 * 1", "At 8:00 on day 1 of the month or on Monday.", "V 8:00, 1. den v měsíci nebo v pondělí."),
    ("5 * * * *", "At minute 5 of every hour.", "V 5. minutě každé hodiny."),
    ("0 */6 * * *", "At 0:00, 6:00, 12:00 and 18:00 every day.", "V 0:00, 6:00, 12:00 a 18:00 každý den."),
    ("0 */2 * * *", "At minute 0 every 2 hours.", "V 0. minutě každé 2 hodiny."),
    ("*/10 9-17 * 6 *", "Every 10 minutes from 9:00 to 17:50, in June.", "Každých 10 minut od 9:00 do 17:50, v červnu."),
    ("15,45 * * * *", "At minutes 15 and 45 of every hour.", "V minutách 15 a 45 každé hodiny."),
    ("* 7,9,20 * * *", "Every minute during the hours 7, 9 and 20.", "Každou minutu v hodinách 7, 9 a 20."),
    ("0 8 1-5,15 * *", "At 8:00 on days 1–5 and 15 of the month.", "V 8:00, ve dnech 1–5 a 15 v měsíci."),
    ("0 8 * 1-6 *", "At 8:00 every day, in January to June.", "V 8:00 každý den, v měsících leden až červen."),
    ("30 7-18 * * *", "At minute 30 from 7:30 to 18:30.", "Ve 30. minutě od 7:30 do 18:30."),
    ("0 20 * * 3", "At 20:00 on Wednesday.", "Ve 20:00 ve středu."),
    # every minute of hours that happen to be an even step is not "every 12 hours"
    ("* 0,12 * * *", "Every minute during the hours 0 and 12.", "Každou minutu v hodinách 0 a 12."),
    # an even step that does not divide the hour is no rhythm: from :56 the next is :00 (review of plans 63 and 68)
    ("*/7 * * * *", "At minutes 0, 7, 14, 21, 28, 35, 42, 49 and 56 of every hour.",
     "V minutách 0, 7, 14, 21, 28, 35, 42, 49 a 56 každé hodiny."),
]


@pytest.mark.parametrize(("text", "english", "czech"), SAYS, ids=[row[0] for row in SAYS])
def test_a_cron_is_said_in_words(text, english, czech):
    found = cron.parse(text)
    assert cron_words.describe(found, "en") == english
    assert cron_words.describe(found, "cs") == czech
