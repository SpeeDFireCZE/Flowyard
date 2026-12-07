// SPDX-License-Identifier: AGPL-3.0-or-later
// The looks of an Email received step, for its window (TODO, 3. 12.): each environment's last look, as a line.
import { t } from "../texts.js";
import { when } from "../when.js";

export const ENVIRONMENTS = ["production", "uat"];

// {environment: {last_look_at, problem, next_look_at}} -> [{environment, text, failed}] of those that look
export function lines(looks) {
  return ENVIRONMENTS.filter((environment) => looks?.[environment]).map((environment) => {
    const look = looks[environment];
    if (!look.last_look_at) {
      return { environment, failed: false, text: t("No look yet; the first at {time}.", { time: when(look.next_look_at) }) };
    }
    if (look.problem) {
      return { environment, failed: true,
        text: t("Looked at {time} and failed: {problem}", { time: when(look.last_look_at), problem: look.problem }) };
    }
    return { environment, failed: false,
      text: t("Looked at {time}; the next look at {next}.", { time: when(look.last_look_at), next: when(look.next_look_at) }) };
  });
}
