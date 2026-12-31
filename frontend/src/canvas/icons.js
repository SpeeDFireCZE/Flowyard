// SPDX-License-Identifier: AGPL-3.0-or-later
// The paths of the canvas's icons (24 × 24, drawn by a stroke), shared by the bars over a connection and over a step
// (the owner, 4. 12.: icons in the step's bar, not words; their words in the title and for a screen reader).
export const PLAY = "M8 5.5v13l10.5-6.5z"; // filled
export const STOP = "M7 7h10v10H7z"; // filled
export const POWER = "M12 3v8M7.1 6.6a7 7 0 1 0 9.8 0";
export const PACK = "M4 7l8-4 8 4v10l-8 4-8-4zM4 7l8 4 8-4M12 11v10";  // a package (Run package's)
export const BIN = "M4 7h16M10 4h4M6 7l1 13h10l1-13M10 11v6M14 11v6";
export const BUILD = "M4 7h9M17 7h3M4 17h3M11 17h9M13 7a2 2 0 1 0 4 0a2 2 0 1 0-4 0M7 17a2 2 0 1 0 4 0a2 2 0 1 0-4 0"; // two sliders: a value set by clicking
export const PENCIL = "M4 20h4L19 9l-4-4L4 16zM14 6l4 4";
export const OPEN = "M14 4h6v6M20 4l-9 9M18 14v5H5V6h5";
// the canvas's own controls (the review of the GUI, 4. 12.: icons, not characters)
export const UNDO = "M9 14L4 9l5-5M4 9h11a5 5 0 0 1 0 10h-3";
export const REDO = "M15 14l5-5-5-5M20 9H9a5 5 0 0 0 0 10h3";
export const PLUS = "M12 5v14M5 12h14";
export const MINUS = "M5 12h14";
// Tidy up is a broom, Fit to view aims at the middle (the owner, 5. 12.: four boxes and the corners of a full screen
// did not say what they do)
export const TIDY = "M12 2.5v8M8.5 10.5h7M8.5 10.5L5.5 21h13l-3-10.5M9.8 15.5L9 21M12 15.5V21M14.2 15.5L15 21";
export const FIT = "M12 2.5v3.5M12 18v3.5M2.5 12H6M18 12h3.5M12 6.5a5.5 5.5 0 1 0 0 11a5.5 5.5 0 1 0 0-11M12 12h.01";
