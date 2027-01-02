# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the steps of a run do beside pinned data (runs/beside_pins.py; the second review of plan 99). A run by hand, or a call to one step:
pinned steps give their data at once, and what leads only to them does not run, unless a step that runs reads it. A test call through the whole
flow: as in production, and a pinned step gives its data once something comes to it."""
from __future__ import annotations

import time

import pytest
from sqlalchemy import select

from flowyard import step_names
from flowyard.engine import loops, walk
from flowyard.models import Approval, utcnow
from flowyard.nodes.services import notify
from flowyard.projects import Invalid
from flowyard.runs import approvals, beside_pins
from tests._engine import definition, edge, fields, node
from tests._world import API, sign_in
from tests.test_pinned_data import STARTS, called_run, goes_on, listen, newest
from tests.test_run_to_a_step import run_now, start

HOOK = node("w", "webhookTrigger", "Start", STARTS["webhookTrigger"])
ANSWERED = node("w", "webhookTrigger", "Start", {**STARTS["webhookTrigger"], "respond": "respond_step"})
MANUAL = node("m", "manualTrigger", "Start")


def sets(node_id, name, field, value, x=200, y=0):
    return node(node_id, "set", name, fields((field, value)), x, y)


def gives(**data):
    return {"main": [{"json": data}]}


def chain(*steps, more=()):
    return definition(list(steps), [edge(one["id"], other["id"]) for one, other in zip(steps, steps[1:], strict=False)] + list(more))


def first(steps, node_id):
    """The data of the first item that a step gave; None for one that gave nothing."""
    return next((item["json"] for items in (steps.get(node_id) or (False, {}))[1].values() for item in items), None)


@pytest.fixture
def by_hand(world):
    client, people, ids = world

    def runs(flow, **values):
        status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], flow, **values))
        assert status == "success"
        return steps
    return runs


@pytest.fixture
def by_call(world, monkeypatch):
    """Listens with a flow and its pins as its editor, and calls it; gives the run. What Approval sends goes nowhere."""
    client, people, ids = world
    monkeypatch.setitem(notify.SENDERS, "ntfy", lambda _ctx, _title, _text: None)
    sign_in(client, people["mia"])
    return lambda flow, pinned, **more: called_run(client, ids["Invoices"], flow, pinned=pinned, **more)


def answers(client, run_id, answer):
    with client.app.state.database.session() as db:
        request = db.scalar(select(Approval).where(Approval.execution_id == run_id))
        assert approvals.answer(db, request.id, answer=answer, by="the boss", comment=None, now=utcnow())


# --- a test call through the whole flow: as in production -------------------------------------------------------------------------------
ASKS = node("a", "approval", "The boss agrees", {"channels": "ntfy", "title": "Pay?", "text": "5"}, 200)


@pytest.mark.parametrize("answer", ["approved", "rejected"])
def test_a_payment_that_was_rejected_is_not_made_beside_pinned_data(world, by_call, answer):
    """The pinned Price gave its data though nothing came to it, and Pay ran for real after the boss had said no."""
    client, _people, _ids = world
    flow = definition([HOOK, ASKS, sets("p", "Price", "eur", "9", 400), sets("y", "Pay", "paid", "yes", 600), sets("n", "Refused", "no", "1", 400, 200)],
                      [edge("w", "a"), edge("a", "p", "approved"), edge("p", "y"), edge("a", "n", "rejected")])
    run = by_call(flow, {"p": gives(eur=7)})
    assert goes_on(client, run.id)[0] == "waiting"
    answers(client, run.id, answer)
    status, steps = goes_on(client, run.id)
    assert status == "success"
    assert (first(steps, "p"), first(steps, "y"), first(steps, "n") is None) == (({"eur": 7}, {"eur": 7, "paid": "yes"}, True) if answer == "approved" else (None, None, False))


def test_one_who_has_to_agree_is_asked_though_only_a_pinned_step_comes_after(world, by_call):
    """Approval leads only to a pinned step: it was left out, and Pay ran at once."""
    client, _people, _ids = world
    flow = definition([HOOK, ASKS, sets("p", "Price", "eur", "9", 400), sets("y", "Pay", "paid", "yes", 600)], [edge("w", "a"), edge("a", "p", "approved"), edge("p", "y")])
    run = by_call(flow, {"p": gives(eur=7)})
    assert goes_on(client, run.id)[0] == "waiting"


def test_a_call_that_goes_the_other_way_takes_no_pinned_data(world, by_call):
    client, _people, _ids = world
    big = node("i", "if", "Big?", {"conditions": [{"left": "{{ json.body.n }}", "operator": "greater", "right": "{{ 100 if json.body.n == 5 else 1 }}"}]}, 200)
    flow = definition([HOOK, big, sets("p", "Price", "eur", "9", 400), sets("y", "Pay a lot", "paid", "much", 600), sets("n", "Pay little", "paid", "little", 400, 200)],
                      [edge("w", "i"), edge("i", "p", "true"), edge("p", "y"), edge("i", "n", "false")])
    _status, steps = run_now(client, by_call(flow, {"p": gives(eur=7)}).id)  # called with n = 5: false
    assert (first(steps, "p"), first(steps, "y")) == (None, None) and first(steps, "n")["paid"] == "little"
    big["params"]["conditions"][0]["right"] = "1"
    _status, steps = run_now(client, by_call(flow, {"p": gives(eur=7)}).id)
    assert first(steps, "y") == {"eur": 7, "paid": "much"} and first(steps, "n") is None and steps["p"][0]


def test_in_a_call_the_steps_before_a_pinned_one_run(world, by_call):
    """They ran in 1.3.3, and will in production: an order is kept though the price is pinned."""
    client, _people, _ids = world
    _status, steps = run_now(client, by_call(chain(HOOK, sets("k", "Keep the order", "kept", "yes"), sets("p", "Price", "eur", "9", 400)), {"p": gives(eur=7)}).id)
    assert not steps["k"][0] and first(steps, "k")["kept"] == "yes" and first(steps, "p") == {"eur": 7}


@pytest.mark.parametrize("where", ["a loop", "a package"])
def test_the_caller_is_answered_from_inside_beside_pinned_data(world, make_client, where):
    """A loop, or a call of a package, that led only to a pinned step was left out with the answer in it."""
    client, people, ids = world
    sign_in(client, people["mia"])
    says = node("r", "respondToWebhook", "Answer", {"code": 201, "body": "json", "json": {"ok": 1}}, 600)
    if where == "a loop":
        flow = definition([ANSWERED, node("l", "loop", "Each", {"batch_size": 1}, 200), sets("p", "Price", "eur", "9", 400), says],
                          [edge("w", "l"), edge("l", "p", "batch"), edge("p", "r"), {**edge("r", "l"), "input": "back"}])
    else:
        inside = [{**one, "package": "p"} for one in (node("i", "packageInput", "In"), says, node("o", "packageOutput", "Out", None, 400))]
        flow = {**definition([ANSWERED, node("c", "runPackage", "Call", {"package": "p"}, 200), sets("p", "Price", "eur", "9", 400), *inside],
                             [edge("w", "c"), edge("c", "p"), edge("i", "r"), edge("r", "o")]), "packages": [{"id": "p", "name": "P"}]}
    assert listen(client, ids["Invoices"], flow, pinned={"p": gives(eur=7)}).status_code == 200
    came = make_client(workers=1).post("/webhook-test/hook/test", json={"n": 5})
    assert (came.status_code, came.json()) == (201, {"ok": 1})


@pytest.mark.parametrize(("limit", "answer"), [("1", (200, {"given": 2})), ("100", (500, {"error": "no_answer"}))])
def test_a_pinned_answer_counts_when_the_call_comes_to_it(world, make_client, limit, answer):
    """The last step answered for one pinned on a way the call did not go, where production says that nobody answers."""
    client, people, ids = world
    sign_in(client, people["mia"])
    flow = definition([ANSWERED, node("i", "if", "Big?", {"conditions": [{"left": "{{ json.body.n }}", "operator": "greater", "right": limit}]}, 200),
                       node("r", "respondToWebhook", "Answer", {}, 400), sets("n", "Small", "x", "1", 400, 200)], [edge("w", "i"), edge("i", "r", "true"), edge("i", "n", "false")])
    assert listen(client, ids["Invoices"], flow, pinned={"r": gives(given=2)}).status_code == 200
    came = make_client(workers=1).post("/webhook-test/hook/test", json={"n": 5})
    assert (came.status_code, came.json()) == answer


def packed(*inside, before=(), edges=()):
    """Start -> ... -> Call of a package that holds the steps `inside` one after another."""
    inner = [node("i", "packageInput", "In"), *inside, node("o", "packageOutput", "Out", None, 900)]
    flow = chain(*before, node("c", "runPackage", "Call", {"package": "p"}, 600), more=[*edges, *(edge(one["id"], other["id"]) for one, other in zip(inner, inner[1:], strict=False))])
    flow["nodes"] += [{**one, "package": "p"} for one in inner]
    return {**flow, "packages": [{"id": "p", "name": "P"}]}


def test_a_pinned_input_of_a_package_counts_in_a_call(world, by_call):
    """No connection leads into it, so nothing ever came to it: the step behind it got the real customer, not the pinned one (security review of 1.3.4)."""
    client, _people, _ids = world
    flow = packed(sets("s", "Letter", "to", "{{ json.who }}"), before=(HOOK, sets("a", "Customer", "who", "the real one")))
    _status, steps = run_now(client, by_call(flow, {"i": gives(who="a test")}).id)
    assert first(steps, "s")["to"] == "a test" and steps["i"][0]


@pytest.mark.parametrize("numbers", ["[{ n: 1 }, { n: 9 }]", "[{ n: 9 }, { n: 1 }]"])
def test_a_pinned_answer_counts_in_whichever_batch_the_call_comes_to_it(world, make_client, numbers):
    """Reached in the second batch only, it counted as never reached: 500 (security review of 1.3.4)."""
    client, people, ids = world
    sign_in(client, people["mia"])
    flow = definition([ANSWERED, node("a", "code", "Numbers", {"mode": "all", "code": f"return {numbers};"}, 200), node("l", "loop", "Each", {"batch_size": 1}, 400),
                       node("i", "if", "Big?", {"conditions": [{"left": "{{ json.n }}", "operator": "greater", "right": "5"}]}, 600), node("r", "respondToWebhook", "Answer", {}, 800),
                       sets("z", "Small", "x", "1", 800, 200)],
                      [edge("w", "a"), edge("a", "l"), edge("l", "i", "batch"), edge("i", "r", "true"), edge("i", "z", "false"), {**edge("r", "l"), "input": "back"}, {**edge("z", "l"), "input": "back"}])
    assert listen(client, ids["Invoices"], flow, pinned={"r": gives(given=2)}).status_code == 200
    assert make_client(workers=1).post("/webhook-test/hook/test", json={"n": 5}).status_code == 200


# --- a run by hand ------------------------------------------------------------------------------------------------------------------------
LOOP = definition([MANUAL, node("l", "loop", "Each", {"batch_size": 1}, 200), sets("p", "Fetch", "eur", "9", 400), sets("u", "Use", "seen", "{{ json.eur }}", 600)],
                  [edge("m", "l"), edge("l", "p", "batch"), edge("p", "u"), {**edge("u", "l"), "input": "back"}])


def test_a_loop_with_a_pinned_step_in_its_batch_runs(by_hand):
    """With nothing on its Done it led only to the pinned step: it was left out, and its whole batch with it."""
    steps = by_hand(LOOP, stop_at="u", pinned={"p": gives(eur=7)})
    assert first(steps, "u") == {"eur": 7, "seen": 7} and steps["p"][0] and not steps["u"][0]


def test_a_run_to_a_step_in_a_pinned_loop_gets_there(by_hand):
    """The loop gave its data and its batch did not run: done, without the step that was asked for."""
    steps = by_hand(LOOP, stop_at="u", pinned={"l": {"done": [{"json": {"eur": 1}}], "batch": []}})
    assert first(steps, "u") == {"eur": "9", "seen": "9"} and not steps["u"][0]


def test_the_steps_before_a_pinned_one_show_what_comes_into_it(by_hand):
    """They led only to the pinned step that the run stops before, and none of them ran."""
    steps = by_hand(chain(MANUAL, sets("a", "Customer", "who", "Ada"), sets("p", "Price", "eur", "9", 400)), stop_at="p", stop_before=True, pinned={"p": gives(eur=7)})
    assert first(steps, "a") == {"who": "Ada"} and not steps["a"][0] and "p" not in steps


def test_what_is_beside_the_way_to_a_step_is_not_asked(by_hand):
    """A branch of its own beside the pinned step: the run to Letter waited for a call, and ran what comes before the price, for nobody."""
    flow = chain(HOOK, sets("a", "Customer", "who", "Ada"), sets("p", "Price", "eur", "9", 400), sets("s", "Letter", "z", "1", 600),
                 more=[edge("w", "x"), edge("a", "x")])
    flow["nodes"].append(sets("x", "Archive", "kept", "1", 400, 200))
    steps = by_hand(flow, stop_at="s", pinned={"p": gives(eur=7)})  # no call is asked for (Invalid)
    assert first(steps, "s") == {"eur": 7, "z": "1"} and steps["w"][0] and steps["a"][0]


CUSTOMER = chain(MANUAL, sets("a", "Customer", "who", "Ada"), sets("p", "Price", "which", "9", 400), sets("s", "Letter", "to", "", 600))


@pytest.mark.parametrize("text", ["{{ steps[json.which][0].who }}", "{{ steps['Cus' ~ 'tomer'][0].who }}", "{{ (steps.values() | list)[1][0].who }}",
                                  "{{ steps | length and steps[json.which][0].who }}"])
def test_a_step_read_by_a_name_that_only_the_run_knows_is_not_left_out(by_hand, text):
    CUSTOMER["nodes"][3]["params"] = fields(("to", text))
    assert first(by_hand(CUSTOMER, pinned={"p": gives(which="Customer")}), "s")["to"] == "Ada"


@pytest.mark.parametrize(("code", "is_read"), [
    ("const { Customer } = steps; return { to: Customer[0].who };", True), ("const all = steps;\nreturn { to: all['Customer'][0].who };", True),
    ("return { to: Object.values(steps).length };", True), ("return { to: steps[item.json.which][0].who };", True),
    ("if (steps[item.json.which]) { return { to: steps[item.json.which][0].who }; }", True), ("for (const name in steps) { if (name) return { to: name }; }", True),
    ("return { to: `https://x.example/${steps[item.json.which]?.[0]?.who}` };", True), ("return { to: `It's ${Object.keys(steps).length} ${`of ${steps}`}` };", True),
    ("const quote = /it's/; return { to: steps[item.json.which] };", True), ("return { to: 4 / 2, one: 'a', two: steps[item.json.which], three: 6 / 3 };", True),
    ("return { to: `the steps, ${item.json.n} steps[x] and } steps[y] of \\` steps[z]` };", False), ("return { to: /steps[xyz]/.test('a') };", False),
    ("function last(steps) { return steps[steps.length - 1]; }\nreturn { to: last([1]) };", False),
    ("return { to: Object.keys(steps || {}).length };", True), ("const all = steps ?? {};\nreturn { to: 1 };", True), ("const all = () => steps;\nreturn { to: 1 };", True),
    ("const all = item.json.n ? steps : {};\nreturn { to: 1 };", True), ("const ok = ['x'].filter((x) => /^https?:\\/\\//.test(x)); return { to: steps[item.json.which] };", True),
    ("let to = 'PRG', origin = 'BRQ';\nreturn { to: origin };", False), ("let n = 0, steps = 2;\nreturn { to: steps };", False), ("return { steps: 3, to: 1 };", False),
    ("for (const { steps, day } of item.json.days) { if (day) return { to: steps }; }\nreturn { to: 1 };", False),
    ("// two steps: this and steps to come\nreturn { to: 'steps' };", False), ("const origin = item.json.which;\nreturn { to: origin };", False),
    ("return { to: [1].map((steps) => steps)[0] };", False)])
def test_what_the_program_of_code_reads_is_found_too(code, is_read):
    """A name in a comment, a text or of its own is no reading: what comes before pinned data would run for nothing."""
    assert step_names.read_in({"type": "code", "params": {"code": code}}).anything is is_read


def test_a_step_named_in_a_comment_does_not_run_for_it(by_hand):
    """Its card was charged at every run beside a pinned price, for a line that was taken out of the program (security review of 1.3.4)."""
    program = "// before: steps['Charge'][0].id, and origin.Charge\n/* steps.Charge */\nconst origin = { Charge: 1 }, text = 'https://x // y';\nreturn { to: origin.Charge };"
    flow = chain(MANUAL, sets("a", "Charge", "charged", "yes"), sets("p", "Price", "eur", "9", 400), node("s", "code", "Letter", {"mode": "each", "code": program}, 600))
    steps = by_hand(flow, pinned={"p": gives(eur=7)})
    assert steps["a"][0] and first(steps, "s")["to"] == 1
    flow["nodes"][3]["params"]["code"] = "const text = '// no comment'; return { to: steps[`Charge`][0].charged };"
    assert first(by_hand(flow, pinned={"p": gives(eur=7)}), "s")["to"] == "yes"


@pytest.mark.parametrize("program", ["=/" + "[/]" * 30_000, "let[" * 25_000, "const {" * 15_000, "steps(" * 15_000, "=/a" * 30_000, "`${" * 30_000, "return /" + "[" * 90_000])
def test_a_program_made_to_be_hard_is_looked_through_at_once(program):
    """A regular expression that does not end was looked for again from each of its characters: one request held up everybody for seconds. Measured
    against a plain program as long, on this machine as it is now."""
    def took(text):
        began = time.perf_counter()
        step_names.read_in({"type": "code", "params": {"code": "steps " + text}})
        return time.perf_counter() - began

    assert took(program) < 6 * max(took("a = b; " * (len(program) // 7)) for _ in range(3)) + 0.02


def test_the_steps_are_looked_through_once_however_many_read_one_another(by_hand, monkeypatch):
    """Again and again for each that was found: one Run of five hundred such steps kept the server busy for a minute."""
    looked, turns = [], []
    real, leading = step_names.read_in, beside_pins.leading_only_to
    monkeypatch.setattr(step_names, "read_in", lambda one: (looked.append(one["id"]), real(one))[1])
    monkeypatch.setattr(beside_pins, "leading_only_to", lambda *given: (turns.append(1), leading(*given))[1])
    many = [sets(f"n{one}", f"Step {one}", "x", f"{{{{ steps['Step {one + 1}'] | length }}}}", 200 + one) for one in range(12)]
    by_hand(chain(MANUAL, *many, sets("p", "Price", "eur", "9", 900), sets("s", "Letter", "z", "{{ steps['Step 0'] | length }}", 1000)), pinned={"p": gives(eur=7)})
    assert len(looked) == len(set(looked)) >= 13 and len(turns) == 2


def test_the_origin_of_an_item_goes_through_the_steps_before_a_pinned_one(by_hand):
    """Two customers, a step between and two pinned prices: origin could not tell whose price it is."""
    flow = definition([MANUAL, node("a", "code", "Customer", {"mode": "all", "code": "return [{ who: 'Ada' }, { who: 'Bob' }];"}, 200), sets("b", "Between", "x", "1", 400),
                       sets("p", "Price", "eur", "9", 600), sets("s", "Letter", "to", "{{ origin['Customer'].who }}", 800)],
                      [edge("m", "a"), edge("a", "b"), edge("b", "p"), edge("p", "s")])
    steps = by_hand(flow, pinned={"p": {"main": [{"json": {"eur": 1}}, {"json": {"eur": 2}}]}})
    assert [item["json"]["to"] for item in steps["s"][1]["main"]] == ["Ada", "Bob"]


def test_a_pinned_step_behind_a_connection_turned_off_has_readers_too(by_hand):
    """By hand it gives its data wherever it stands, and what comes after it runs."""
    flow = chain(MANUAL, sets("a", "Customer", "who", "Ada"), sets("q", "Other", "eur", "1", 400), more=[edge("m", "p"), edge("p", "s")])
    flow["nodes"] += [sets("p", "Price", "eur", "9", 200, 200), sets("s", "Letter", "to", "{{ steps['Customer'][0].who }}", 400, 200)]
    flow["edges"][2]["disabled"] = True
    assert first(by_hand(flow, pinned={"p": gives(eur=7), "q": gives(eur=7)}), "s")["to"] == "Ada"


def test_a_pinned_step_in_a_package_has_readers_behind_a_connection_turned_off_too(by_hand):
    flow = packed(sets("q", "Price", "eur", "9"), sets("s", "Letter", "to", "{{ steps['Customer'][0].who }}", 400), before=(MANUAL, sets("a", "Customer", "who", "Ada"), sets("p", "Pinned", "x", "1", 400)))
    next(one for one in flow["edges"] if one["to"] == "q")["disabled"] = True
    assert first(by_hand(flow, pinned={"p": gives(x=1), "q": gives(eur=7)}), "s")["to"] == "Ada"


def test_the_way_to_a_step_of_a_package_looks_at_each_loop_once(monkeypatch):
    """For every call of the package again: two hundred loops and two hundred calls took eleven seconds, several times in a run."""
    looked = []
    real = loops.body
    monkeypatch.setattr(loops, "body", lambda loop_id, edges: (looked.append(loop_id), real(loop_id, edges))[1])
    steps, edges = [MANUAL], []
    for one in range(4):
        steps += [node(f"l{one}", "loop", f"Loop {one}", {"batch_size": 1}), sets(f"b{one}", f"Body {one}", "x", "1"), node(f"c{one}", "runPackage", f"Call {one}", {"package": "p"})]
        edges += [edge("m" if not one else f"l{one - 1}", f"l{one}", "main" if not one else "done"), edge(f"l{one}", f"b{one}", "batch"), {**edge(f"b{one}", f"l{one}"), "input": "back"}, edge(f"l{one}", f"c{one}", "done")]
    flow = definition(steps, edges)
    found = walk.members_of(flow, "m", frozenset({"c0", "c1", "c2", "c3"}))
    assert found == {one["id"] for one in steps} and sorted(looked) == ["l0", "l1", "l2", "l3"]


def test_what_is_pinned_in_a_loop_is_read_by_its_name_after_it(by_hand):
    """It gives its data in the first batch; the second one took them away from everybody behind the loop."""
    flow = definition([MANUAL, node("a", "code", "Two", {"mode": "all", "code": "return [{ n: 1 }, { n: 2 }];"}, 200), node("l", "loop", "Each", {"batch_size": 1}, 400),
                       sets("p", "Fetch", "eur", "9", 600), sets("s", "Letter", "eur", "{{ steps['Fetch'][0].eur }}", 600, 200)],
                      [edge("m", "a"), edge("a", "l"), edge("l", "p", "batch"), {**edge("p", "l"), "input": "back"}, edge("l", "s", "done")])
    assert first(by_hand(flow, pinned={"p": gives(eur=7)}), "s")["eur"] == 7


@pytest.mark.parametrize("how", ["turned off", "removed"])
def test_data_that_came_by_a_connection_that_is_gone_are_not_taken(world, by_hand, how):
    """Start -> Ada -> Customers and Start -> Bob -> Customers -> Letter: without the way to Ada, Letter had her from the last run still, two steps behind."""
    client, people, ids = world
    flow = definition([MANUAL, sets("a", "Ada", "who", "Ada"), sets("b", "Bob", "who", "Bob", 200, 200), sets("c", "Customers", "x", "1", 400), sets("s", "Letter", "z", "1", 600)],
                      [edge("m", "a"), edge("m", "b"), edge("a", "c"), edge("b", "c"), edge("c", "s")])
    last = start(client, people["mia"], ids["Invoices"], flow, stop_at="s")
    assert run_now(client, last)[0] == "success"
    if how == "removed":
        del flow["edges"][0]
    else:
        flow["edges"][0]["disabled"] = True
    steps = by_hand(flow, stop_at="s", reuse_run=last)
    assert [item["json"]["who"] for item in steps["s"][1]["main"]] == ["Bob"] and steps["b"][0]


def test_a_call_to_a_step_goes_as_a_run_by_hand(world, by_call):
    """It is for the step: what leads only to pinned data does not run, and they come whatever the call says."""
    client, _people, _ids = world
    flow = chain(HOOK, sets("k", "Keep the order", "kept", "yes"), sets("p", "Price", "eur", "9", 400), sets("s", "Letter", "to", "{{ steps['Start'][0].body.n }}", 600))
    _status, steps = run_now(client, by_call(flow, {"p": gives(eur=7)}, stop_at="s").id)
    assert steps["k"][0] and first(steps, "s") == {"eur": 7, "to": 5}


def test_a_start_with_nothing_pinned_to_it_waits_in_a_run_by_hand(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    with pytest.raises(Invalid):
        start(client, people["mia"], ids["Invoices"], chain(HOOK, sets("p", "Price", "eur", "9")), pinned={"p": gives(eur=7)})
    assert newest(client) is None and client.get(f"/api/v1/workflows/{ids['Invoices']}/runs", headers=API).json()["total"] == 0
