// SPDX-License-Identifier: AGPL-3.0-or-later
// What is asked of the server while a person writes, as the previews are: one call at a time, and what is written meanwhile once the answer is
// here. The server takes only a few of one person's previews at once; each change asked for its own, the last ones were refused, and nobody
// asked again (review of plans 93 and 94).
const RETRIES = 3;

function broken(error) { // a mistake of ours: said, and what is asked next is not held by it
  console.error(error);
  return false;
}

// `work({isStale, isLast})` asks and puts the answer away, and gives whether there was one. `isStale()`: something else is to be asked for by
// now, and will be; `isLast`: where it is refused or lost, it is not tried again. {ask(so many ms after the last change), stop()}
export function oneAtATime(work) {
  let [timer, isBusy, isStale, isOver, failures] = [null, false, false, false, 0];
  function inMs(wait) {
    clearTimeout(timer);
    if (!isOver) timer = setTimeout(go, wait);
  }
  async function go() {
    [isBusy, isStale] = [true, false];
    const came = await work({ isStale: () => isStale || isOver, isLast: failures >= RETRIES }).catch(broken);
    isBusy = false;
    failures = came ? 0 : failures + 1;
    if (isStale) inMs(0);
    else if (!came && failures <= RETRIES) inMs(700 * failures);
  }
  return {
    ask(wait) {
      if (isBusy) isStale = true;
      else inMs(wait);
    },
    stop() {
      isOver = true;
      clearTimeout(timer);
    },
  };
}
