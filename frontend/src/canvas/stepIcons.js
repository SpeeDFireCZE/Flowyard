// SPDX-License-Identifier: AGPL-3.0-or-later
// Each kind of step's icon (the review of the GUI, 4. 12.: a step told apart at a glance, not by its group's
// character): Flowyard's own drawings, 24 × 24 by a stroke (canvas/Icon.vue), as the canvas's other icons. A step
// without one of its own gets its group's. tests/test_step_icons.py keeps a step of the server without one from
// slipping in.
import { PENCIL } from "./icons.js";

const CIRCLE = "M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18z";
const DATABASE = "M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6"
  + "M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3";
const BRACKETS = "M8 7l-5 5 5 5M16 7l5 5-5 5";

export const STEP_ICONS = {
  // a custom step (plan 59): a piece of a puzzle
  custom: "M9 4h3a2 2 0 1 1 4 0h2a1 1 0 0 1 1 1v3a2 2 0 1 0 0 4v3a1 1 0 0 1-1 1h-3a2 2 0 1 0-4 0H8a1 1 0 0 1-1-1v-3"
    + "a2 2 0 1 1 0-4V5a1 1 0 0 1 1-1z",
  // starts
  manualTrigger: `${CIRCLE}M10 8.5v7l5.5-3.5z`,
  webhookTrigger: "M10 14a4 4 0 0 1 0-5.7l2.3-2.3a4 4 0 0 1 5.7 5.7l-1.5 1.5M14 10a4 4 0 0 1 0 5.7l-2.3 2.3"
    + "a4 4 0 0 1-5.7-5.7l1.5-1.5",
  scheduleTrigger: `${CIRCLE}M12 7v5l3 2`,
  errorTrigger: "M12 4l9 16H3zM12 10v4M12 17v.5",
  calledByWorkflow: "M3 12h10M9 8l4 4-4 4M15 4h5v16h-5",
  emailTrigger: "M4 13l2-8h12l2 8v6H4zM4 13h5l1 2h4l1-2h5",
  formTrigger: "M6 3h12v18H6zM9 8h6M9 12h6M9 16h3",
  telegramTrigger: "M21 4L3 11l6 2 2 6 3-4 5 4zM9 13l8-6",
  discordTrigger: "M4 5h16v11H9l-5 4zM9 10h.01M15 10h.01",
  // actions
  httpRequest: `${CIRCLE}M3 12h18M12 3c2.5 2.5 3.5 6 3.5 9s-1 6.5-3.5 9M12 3c-2.5 2.5-3.5 6-3.5 9s1 6.5 3.5 9`,
  respondToWebhook: "M10 7L4 12l6 5M4 12h10a6 6 0 0 1 6 6",
  sendEmail: "M3 6h18v12H3zM3 7l9 6 9-6",
  ftp: "M3 6h6l2 2h10v11H3zM12 11v5M10 14l2 2 2-2",
  ssh: "M3 5h18v14H3zM7 10l3 2-3 2M12 15h4",
  smb: "M4 5h16v6H4zM4 13h16v6H4zM8 8v.01M8 16v.01",
  graphql: "M12 3l8 4.5v9L12 21l-8-4.5v-9zM12 3v18M4 7.5l16 9M20 7.5l-16 9",
  postgres: DATABASE,
  mysql: `${DATABASE}M12 21v-6`,
  telegramSend: "M21 4L3 11l6 2 2 6 3-4 5 4z",
  discordSend: "M4 5h16v11H9l-5 4z",
  formEnding: "M6 3h12v18H6zM9 12l2 2 4-4",
  notify: "M6 16v-5a6 6 0 0 1 12 0v5l2 2H4zM10 20h4",
  ai: "M7 7h10v10H7zM10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4",
  akamai: "M4 15a8 8 0 0 1 14-7M7 19a8 8 0 0 0 13-6M12 9a3 3 0 1 1 0 6",
  // Jira (plan 70): a ticket of a task, with its notch and its lines (Flowyard's own, not Atlassian's mark)
  jira: "M4 6h16v4a2 2 0 0 0 0 4v4H4v-4a2 2 0 0 0 0-4zM9 10h6M9 14h4",
  // Jira: event: the ticket with a spark of a start
  jiraTrigger: "M4 6h12v4a2 2 0 0 0 0 4v4H4v-4a2 2 0 0 0 0-4zM20 4l-2 4h3l-3 5",
  // logic
  if: "M12 4l8 8-8 8-8-8z",
  switch: "M4 12h6M10 12l8-6M10 12h8M10 12l8 6",
  noOp: "M5 12h14M13 6l6 6-6 6",
  stopAndError: "M8 3h8l5 5v8l-5 5H8l-5-5V8zM12 8v5M12 16v.5",
  wait: "M7 3h10M7 21h10M8 3c0 5 8 5 8 9s-8 4-8 9M16 3c0 5-8 5-8 9s8 4 8 9",
  loop: "M4 12a7 7 0 0 1 12-5l2 2M20 12a7 7 0 0 1-12 5l-2-2M18 4v5h-5M6 20v-5h5",
  runWorkflow: "M3 5h7v6H3zM14 13h7v6h-7zM10 8h3a2 2 0 0 1 2 2v3",
  runPackage: "M4 7l8-4 8 4v10l-8 4-8-4zM4 7l8 4 8-4M12 11v10",
  packageInput: "M3 12h12M11 8l4 4-4 4M17 4h4v16h-4",
  packageOutput: "M7 4H3v16h4M9 12h12M17 8l4 4-4 4",
  approval: "M9 11l2 2 4-4M12 3l7 3v5c0 4.5-3 8-7 10-4-2-7-5.5-7-10V6z",
  formWait: "M7 3h7l4 4v14H7zM14 3v4h4M10 12h5M10 16h5",  // a sheet with lines: a form a run waits for (plan 49)
  // data
  set: PENCIL,
  filter: "M4 5h16l-6 7v6l-4 2v-8z",
  merge: "M6 4v5a5 5 0 0 0 5 5h7M6 20v-5M14 10l4 4-4 4",
  sort: "M7 4v16M4 17l3 3 3-3M14 6h6M14 12h4M14 18h2",
  limit: "M4 6h16M4 12h10M4 18h4",
  removeDuplicates: "M8 8h12v12H8zM4 16V4h12",
  renameKeys: "M3 12V4h8l10 10-8 8zM7.5 8v.01",
  splitOut: "M12 4v6M12 10l-6 10M12 10l6 10",
  aggregate: "M6 4l6 10 6-10M12 14v6",
  summarize: "M17 5H7l6 7-6 7h10",
  dateTime: "M4 6h16v14H4zM4 10h16M8 3v4M16 3v4",
  crypto: "M6 11h12v9H6zM8 11V8a4 4 0 0 1 8 0v3",
  toFile: "M6 3h8l4 4v14H6zM12 10v7M9 14l3 3 3-3",
  fromFile: "M6 3h8l4 4v14H6zM12 17v-7M9 13l3-3 3 3",
  xml: `${BRACKETS}M14 4l-4 16`,
  html: `${BRACKETS}M10 17h4`,
  markdown: "M3 6h18v12H3zM6 15V9l3 3 3-3v6M17 9v6M15 13l2 2 2-2",
  compression: "M4 4h16v5H4zM5 9v11h14V9M10 13h4",
  compare: "M4 4h7v16H4zM13 4h7v16h-7zM6 9h3M15 9h3M6 13h3M15 14h3",
  code: `${BRACKETS}M13 5l-2 14`,
  readVariables: "M5 4h14v16H5zM9 9h6M9 13h4M15 15l2 2 3-3",
  writeVariable: "M5 4h14v16H5zM9 9h6M9 13h3M14 17l5-5 1 1-5 5h-1z",
};

const BY_GROUP = { trigger: STEP_ICONS.manualTrigger, action: "M7 17L17 7M9 7h8v8", logic: STEP_ICONS.if,
  data: STEP_ICONS.set };

// Each section of the store (plan 72; the owner, 8. 12.: a service found by its picture too): Flowyard's own drawings,
// never a brand's logo (the owner chose none); Flowyard's section its mark, as the pages draw it (_icons.html).
const SECTION_ICONS = {
  flowyard: "M3 8h18M3 16h18M7 8l10 8", jira: STEP_ICONS.jira, akamai: STEP_ICONS.akamai,
  discord: STEP_ICONS.discordSend, telegram: STEP_ICONS.telegramSend, email: STEP_ICONS.sendEmail, ai: STEP_ICONS.ai,
  databases: DATABASE, servers: STEP_ICONS.smb, custom: STEP_ICONS.custom,
};

export function sectionIcon(key) {
  return SECTION_ICONS[key] || BY_GROUP.action;
}

export function iconOf(type, group) {
  return STEP_ICONS[type] || BY_GROUP[group] || BY_GROUP.action;
}

// A step type as the server describes it: a custom step (plan 59) takes the icon its file names (a built-in step's,
// or "custom"), a built-in step its own.
export function iconOfType(type) {
  return iconOf(type?.icon || type?.type, type?.group);
}
