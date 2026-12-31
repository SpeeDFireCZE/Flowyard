# SPDX-License-Identifier: AGPL-3.0-or-later
"""The loops of a workflow exported from n8n (plan 89, task 8). There a loop goes on only when something comes back to it: one
nothing leads back to gives its first batch and no more, and one whose batch left by another way ends there. Here a Loop in
batches runs its steps for every batch: what deleted the first ten rows deleted them all."""
from __future__ import annotations

from collections import Counter, defaultdict

from .. import nodes
from ..engine import is_off, loops
from ..i18n_keys import N_
from .after import Step, loops_in
from .made import Made, listed
from .wires import Edge, forward

ENDS_THERE = N_("From n8n: nothing leads back to this loop, so there it gave its first batch and no more; here it is a Limit of as many items.")
NEVER_DONE = N_("From n8n: nothing leads back to this loop, so there it gave its first batch and no more; here it is a Limit of as many items. "
                "Its connections to {steps} never brought anything and are left out.")
GOES_ON = N_("From n8n: there the loop ended when nothing of a batch came back to it, and {steps} may lead out of it; here it goes on with the "
             "next batch: check it.")
MAY_GIVE_NOTHING = ("filter",)  # by its only output
RAN_EACH = N_("From n8n: items come to one of its inputs from {steps}; there it ran for each of these connections by itself, here once for all: "
              "check it.")
AT_ONCE = ("aggregate", "summarize", "limit", "sort", "removeDuplicates", "toFile", "merge", "compare", "code", "runWorkflow", loops.LOOP)


def first_batches(steps: dict[str, Step], edges: list[Edge]) -> tuple[list[Edge], bool]:
    """A loop nothing leads back to becomes a Limit: the connections as they are then, and whether there was one."""
    led_back = {edge["to"] for edge in edges if edge["input"] == loops.BACK}
    alone = set(loops_in(steps)) - led_back
    for step_id in alone:
        one = steps[step_id]
        done = [steps[edge["to"]].title for edge in edges if edge["from"] == step_id and edge["output"] == loops.DONE]
        if done:
            one.said.say(NEVER_DONE, steps=listed(done))
        else:
            one.said.say(ENDS_THERE)
        one.becomes(Made("limit", {"count": one.step["params"]["batch_size"], "keep": "first"}, adds=()))
        one.said.renamed_param("batch_size", "count")
    kept = []
    for edge in edges:
        if edge["from"] not in alone:
            kept.append(edge)
        elif edge["output"] == loops.BATCH:
            kept.append({**edge, "output": "main"})
    return kept, bool(alone)


def _ways(edges: list[tuple[str, str]], ends: Counter[str]) -> Counter[str]:
    """How many ways lead from each step along the connections to one of the `ends`; there is no circle."""
    ways, waiting = Counter(ends), Counter(source for source, _target in edges)
    into: dict[str, list[str]] = defaultdict(list)
    for source, target in edges:
        into[target].append(source)
    ready = [one for one in {*ends, *into} if not waiting[one]]
    while ready:
        now = ready.pop()
        for source in into[now]:
            ways[source] += ways[now]
            waiting[source] -= 1
            if not waiting[source]:
                ready.append(source)
    return ways


def _ways_out(loop_id: str, steps: dict[str, Step], edges: list[Edge], looped: set[str]) -> list[Step]:
    """The steps every batch goes through on its way back, by which some of it may go elsewhere or be lost."""
    ahead = forward(edges, looped)
    inside = loops.body(loop_id, ahead)
    within = [edge for edge in ahead if edge["to"] in inside and (edge["from"] in inside or edge["from"] == loop_id)]
    last = [edge for edge in edges if edge["to"] == loop_id and edge["input"] == loops.BACK]
    there = [(edge["from"], edge["to"]) for edge in within]
    to_back = _ways(there, Counter(edge["from"] for edge in last))
    from_loop = _ways([(target, source) for source, target in there], Counter([loop_id]))
    leads_back = {(edge["from"], edge["output"]) for edge in [*last, *(edge for edge in within if to_back[edge["to"]])]}
    found = []
    for step_id in inside:
        one, ways = steps[step_id], from_loop[step_id] * to_back[step_id]  # from the loop back to it, through this step
        if is_off(one.step) or not ways or ways != to_back[loop_id]:
            continue
        # the batch of a loop inside comes back to that one
        outputs = [output for output in nodes.REGISTRY[one.step["type"]].outputs_with(one.step) if output != loops.BATCH]
        if one.step["type"] in MAY_GIVE_NOTHING or any((step_id, output) not in leads_back for output in outputs):
            found.append(one)
    return sorted(found, key=lambda one: one.step["name"])


def say_ways_out(steps: dict[str, Step], edges: list[Edge]) -> None:
    looped = set(loops_in(steps))
    for loop_id in looped:
        if out := _ways_out(loop_id, steps, edges, looped):
            steps[loop_id].said.say(GOES_ON, steps=listed(one.title for one in out))


def _takes_all_at_once(one: Step) -> bool:
    kind = one.step["type"]
    if kind not in AT_ONCE or is_off(one.step):
        return False
    return not nodes.REGISTRY[kind].by_item(one.step) and one.step["params"].get("mode") != "each"


def say_ran_each(steps: dict[str, Step], edges: list[Edge]) -> None:
    """There a node runs once for each connection that brings something to one input; it matters where a step works with all
    its items at once."""
    came: dict[tuple[str, str], list[str]] = defaultdict(list)
    for edge in edges:
        if edge["input"] != loops.BACK:
            came[edge["to"], edge["input"]].append(steps[edge["from"]].title)
    for (step_id, _input), names in came.items():
        if len(names) > 1 and _takes_all_at_once(steps[step_id]):
            steps[step_id].said.say(RAN_EACH, steps=listed(names))
