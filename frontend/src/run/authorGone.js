// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 82 (the owner, 13. 12.): the environments whose version's author is turned off or deleted, as the server says
// (author_gone); the editor's bar says Save it again while there is one.

// After a save to `target` by somebody who is there, that environment asks for no new author.
export function afterSave(gone, target) {
  return (gone || []).filter((environment) => environment !== target);
}
