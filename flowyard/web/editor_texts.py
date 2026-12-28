# SPDX-License-Identifier: AGPL-3.0-or-later
"""The texts of the editor (design of the editor, E5): the editor asks for them by their English
key (t("Steps")); /editor-texts.json gives them in the reader's language from Flowyard's own
dictionaries, so the translation guards see them as any other text. tests/test_editor_page.py
checks that the editor asks for none that is not here."""
from __future__ import annotations

from ..i18n_keys import N_, Nn_

EDITOR_TEXTS = (
    N_("Steps"), N_("Search steps"), N_("Close"), N_("Back to the workflow"), N_("Add a step"), N_("Fit to view"),
    # plan 82: a workflow whose version's author is gone
    N_("Save it again"),
    N_("The account that saved a version that runs is turned off or deleted. It goes on running as it was set up; "
       "whoever saves the workflow again becomes its author."),
    N_("Zoom in"), N_("Zoom out"), N_("Read only"),
    N_("UAT v{number}"), N_("Production v{number}"), N_("off#an environment"), N_("Production: not deployed"),
    N_("Undo"), N_("Redo"), N_("Delete"), N_("Nothing found."),
    N_("Click the empty canvas to add a step, or drag one here from Steps."),
    N_("Loading…"), N_("The editor could not load the workflow. Reload the page."),
    N_("Drag to the canvas, or click to add"),
    # the settings window (settings/SettingsWindow.vue, fields.js)
    N_("Name of the step"), N_("Input"), N_("Output"),
    N_("This step has nothing to set."), N_("Name"), N_("Value"), N_("Comparison"), N_("Compare with"),
    N_("Add a condition"), N_("Add a row"), N_("This is no valid JSON."),
    N_("Write a whole number of more than 15 digits in quotes: this browser changes its last digits."), N_("This is no number."),
    # saving (App.vue) and the preview
    N_("Save"), N_("Canvas"), N_("A workflow you cannot see"), N_("None"),
    # The addresses of a Webhook step and listening for a test call (plan 18, Task 2)
    N_("Addresses"), N_("Test"), N_("UAT"), N_("Production"), N_("Off"), N_("Copy"), N_("Copied."),
    N_("Fill in the path first."), N_("Answers once while you listen."),
    N_("Answers the version saved there while it is on."), N_("Listen for a test call"),
    N_("Listening… until {time}"), N_("Stop"),
    N_("This step takes all its items at once: when it fails, the run stops."),
    N_("Waiting for a call of {address}"),  # Run with a Webhook start (plan 19)
    N_("Run to this step"), N_("Edit"), N_("Open the step"),  # the bar over a clicked step (plan 19)
    N_("Choose a workflow"), N_("A workflow not offered here (id {id})"), N_("Open it"),  # Run a workflow (plan 20)
    N_("Open the run it called"), N_("Called by another run"),  # links between a call and its run (plan 20)
    N_("None#a credential"), N_("A credential you may not use here (id {id})"), N_("New credential"),  # plan 21
    N_("This is the UAT version: the one Run runs."),
    N_("Data from the last run"), N_("Changed since the run"), N_("The start does not reach this step."),
    # A field of the input into a parameter (plan 18, Task 10)
    N_("Insert"), N_("Data of"), N_("The input of this step"),
    # The preview of an expression (plan 18, Task 9)
    N_("Result: {value}"), N_("Run the workflow to see the result."),
    # Action on failure of a start step (plan 17, Task 8)
    N_("Action on failure"), N_("When a run in production fails"), N_("Run a step On error of this workflow"),
    N_("Run another workflow"), N_("Add a step On error first."), N_("No workflow with a step On error that you may run."),
    N_("The chosen step On error is not in the workflow."), N_("Save to UAT"), N_("Save to production"), N_("Saved to UAT as version {number}."),
    N_("Saved to production as version {number}."), N_("It cannot be saved there: see the marked steps."),
    N_("It cannot be saved there."), N_("Not saved: {why}"), N_("It stays turned off there: turn it on in the workflow's page."),
    N_("No answer came from the server: the version may be saved, or not. Save again."),
    # why a call was refused (saving.js), and unsaved work that is not kept (App.vue; audit of 24. 12. 2026)
    N_("No answer came from the server."), N_("It is no longer there: it was deleted, or it is in the trash."),
    N_("You are signed out. Sign in in another window: this page keeps your work meanwhile."),
    N_("It is too big: 2 MB at most."), N_("Unsaved changes"),
    N_("Your changes are in no version yet. Flowyard keeps them for you, also when you leave."),
    N_("Your changes are not being kept: {why}"), N_("Keep these instead"),
    N_("Your unsaved changes from before could not be read yet. What you change now is not kept until they are."),
    N_("Other unsaved changes of yours are kept for this workflow, from another window. The ones here are not."),
    # what no save takes is not made (graph.js; the server's own words)
    N_("A workflow has at most {steps} steps and {edges} connections."), N_("The connections go round in a circle."),
    N_("A connection leads into or out of a package: Run package calls it."),
    N_("The way back into a loop comes from the steps of its batch."),
    N_("A step of a loop's batch takes connections only from the batch's steps."),
    N_("A workflow has at most {count} notes."),
    N_("Open the editor"),
    N_("No steps yet."), N_("Delete the step"),
    # changes and merge (changes/ChangesPanel.vue, App.vue; design of the editor, E6)
    N_("Changes"), N_("No changes."), N_("Only in the editor"), N_("Different"), N_("Only in version {number}"), N_("Connections added: {count}"),
    N_("Connections removed: {count}"), N_("Merge"), N_("Discard my changes"), N_("Credential (id {id})"),
    # a form's fields, its addresses and its name and password (settings/SettingsWindow.vue, FormLogin.vue; plan 29)
    N_("A step takes a file by its name in the item. How long the files stay, you choose on the workflow's page: Details, Files of its runs."),
    N_("Add a field"), N_("No field yet."), N_("Kind of the field"), N_("Label"), N_("Name in the item"), N_("Required"),
    N_("Hint"), N_("Move up"), N_("Move down"), N_("Remove the field"), N_("Options, one a line"),
    N_("Text"), N_("Long text"), N_("Number"), N_("Email"), N_("Date"), N_("Choice from a list"), N_("Checkbox"), N_("Next page"), N_("Show only when"), N_("Has the value"),
    # a form field's conditions (plan 76), as IF's
    N_("equals"), N_("does not equal"), N_("contains"), N_("does not contain"), N_("starts with"), N_("ends with"),
    N_("is empty"), N_("is not empty"), N_("Condition"),
    N_("Ticked"), N_("Not ticked"), N_("Field"),
    N_("File"), N_("Open"), N_("Listen for a test send"), N_("Name and password of the form"),
    N_("Asks for a name and password."), N_("Name {name}; the password is set."), N_("Change"), N_("Password"),
    N_("Saved. The forms signed in with the old password ask again."), N_("The name and password could not be read."),
    # a step turned off from its bar (canvas/StepNode.vue; the owner, 4. 12.)
    N_("Turn off"), N_("Turn on"), N_("Turned off"), N_("Turned on"), N_("Remove the step"),
    N_("Turned off: a run passes its items on without running this step"),
    # the fields of an AI's data (settings/DataFields.vue; plan 32)
    N_("Name in the data"), N_("Type"), N_("Yes or no"), N_("List of texts"),
    N_("What it means"), N_("What it means (the model reads it)"),
    # pinned data (run/pinning.js, SettingsWindow.vue, App.vue; plan 30)
    N_("Pin this output"), N_("Pin the last run's output"), N_("No run has given this step's whole output yet."),
    N_("Pinned the output of run {number} of {when} until you unpin it or save."),  # plan 75
    N_("Unpin"), N_("Pinned"), N_("Pinned: runs from the editor take this output and do not run the step, until you unpin it or save."),
    N_("Only a whole output of a step that succeeded pins."), N_("Pinned until you unpin it or save."),
    # plan 53: pins kept with the workflow, data typed by hand to pin
    N_("The pinned data could not be removed. Try again."),
    N_("Type data to pin"), N_("Items as JSON: a list of objects, or one object"), N_("Pin"),
    N_("This step has no output to pin."), N_("Write JSON: a list of objects, or one object."),
    N_("The data of the step could not be read. Try again."),
    # the saved versions (changes/VersionsPanel.vue, App.vue; plan 30)
    N_("Versions"), N_("Version {number}"), N_("Compare with the editor"), N_("Restore into the editor"),
    N_("Compare UAT with production"), N_("The versions could not be read."), N_("Compared with version {number}."),
    N_("Version {number} is in the editor: save it to keep it."), N_("Version {number}, read only"),
    N_("Back to the editor"), N_("UAT (version {uat}) against production (version {production})."),
    N_("Only in UAT (version {number})"), N_("Only in production (version {number})"),
    # the looks of Email received at its mailbox (settings/MailLooks.vue; TODO, 3. 12.)
    N_("Looks at the mailbox"), N_("It looks once the workflow is saved and switched on."),
    N_("No look yet; the first at {time}."), N_("Looked at {time} and failed: {problem}"),
    N_("Looked at {time}; the next look at {next}."), N_("The looks could not be read."),
    N_("Merge opens that version with copies of your added and changed steps beside it, for you to connect."),
    N_("Nothing to compare with yet."), N_("Compared with production (version {number})."),
    N_("Compared with UAT (version {number})."), N_("The version could not be loaded. Try again."),
    N_("Not saved: a newer version was saved meanwhile."), N_(" (yours)"),
    N_("Merged: your changes stand beside version {number}. Connect them and save."),
    N_("Your changes will be lost. Load version {number}?"), N_("Version {number} is loaded."),
    N_("{name} saved version {number} meanwhile ({when})."), N_("Your changes since version {number}"),
    N_("You added"), N_("You changed"), N_("You removed"), N_("In version {number}"), N_("Added"), N_("Changed"),
    N_("Removed"), N_("What the merge did not take over"), N_("Connection added: {from} → {to}"), N_("Connection removed: {from} → {to}"),
    N_("Connection turned off: {from} → {to}"), N_("Connection turned on: {from} → {to}"), N_("Note removed: {text}"),
    N_("Note of a step that is not there: {text}"), N_("Your change"),
    N_("Connections turned off: {count}"), N_("Connections turned on: {count}"),
    N_("Notes added: {count}"), N_("Notes changed: {count}"), N_("Notes removed: {count}"),  # plan 62
    # the editor's menu (canvas/editorMenu.js, EditorMenu.vue; plan 62)
    N_("Editor menu"), N_("Add a sticky note"), N_("Edit the note"), N_("Remove the note"),
    # the note's window (notes/NoteWindow.vue, notes/noteForm.js; plan 62)
    N_("Where"), N_("Stuck to a step"), N_("Free on the canvas"), N_("Step"), N_("Choose a step"), N_("Side"),
    N_("Top"), N_("Right"), N_("Bottom"), N_("Left"), N_("Write the note."), N_("A note has at most 1000 characters."),
    N_("Choose the step the note sticks to."),
    N_("Turn off the connection"), N_("Turn on the connection"), N_("Delete the connection"),
    # what a screen reader says of the canvas (canvas/FlowView.vue)
    N_("Sticky note"), N_("Connection#between steps"), N_("From {from} to {to}"), N_("Enter opens the step."),
    N_("Enter chooses the step."), N_("Enter chooses the step, Delete removes it, Escape lets it go."),
    # runs (design of runs, B2, B3, B7: App.vue, run/, settings/SettingsWindow.vue)
    N_("Run"), N_("Start with"), N_("Open the run"), N_("The run waits for a worker…"),
    N_("The run is running…"), N_("The run is done."), N_("The run was stopped."),
    N_("The run failed: {error}"), N_("The run could not be read: trying again."),
    N_("Done"), N_("Failed"), N_("Skipped"), N_("Not reached"),
    N_("Items: {count}"), N_("{shown} of {count} shown"), N_("Show as"), N_("Table"), N_("JSON"),
    N_("Nothing came here."), N_("The items were larger than what a run keeps."), N_("Download"),
    N_("The run could not be loaded. Reload the page."), N_("The data could not be loaded."), N_("item {number}"),
    N_("attempt {number}"),
    N_("This step did not run in the last run."), N_("Run the workflow to see the data here."),
    N_("When an item fails"), N_("On error"), N_("Stop the run"), N_("Go on with the item as it came"),
    N_("Retries"), N_("Seconds between them"), N_("Send it to the output Error"), N_("Error"),
    # the tab Runs (run/RunsList.vue, RunCanvas.vue, history.js; plan 16, Task 4)
    N_("Tidy up"), N_("The flow is tidy already."),
    N_("Cancel the run"), N_("Stopping…"), N_("This run is not of this workflow."), N_("Try again"),
    N_("Run started."), N_("Run stopped."), N_("The run had already ended."),
    N_("Editor"), N_("Editor or runs"), N_("No runs yet."), N_("No runs match."),
    N_("Load more"), N_("State"), N_("Environment"), N_("Every state"), N_("Both"),
    N_("Content of the editor"), N_("{ms} ms"), N_("{seconds} s"), N_("{minutes} min {seconds} s"),
    N_("Parameters"), N_("Settings#of a step"), N_("This step did not run in this run."),
    N_("Schema"), N_("text#a type"), N_("number#a type"), N_("yes/no#a type"), N_("list#a type"), N_("object#a type"),
    N_("empty#a type"), N_("The items have no fields."),
    N_("file#a type"), N_("Files#of the items"), N_("A step takes a file by the name in front of it."),  # 27. 12.
    N_("deleted {when}"), N_("last worked with {when}"),  # plan 90
    N_("Runs"), N_("The runs could not be loaded. Try again."),
    # a Jira: event step's webhook (plan 70)
    N_("Webhook in Jira"), N_("Off: nothing is registered."), N_("On: Flowyard registers it within half a minute."),
    N_("Registered in Jira by Flowyard."), N_("To set up by hand in Jira."),
    N_("Jira did not answer: Flowyard tries again."), N_("Being removed from Jira."),
    N_("The state of the webhook could not be read."), N_("The address Jira calls"),
    # the review of plans 69-73: a step not saved yet, a registration Jira refused, a webhook left in Jira
    N_("On, but its version does not hold this step yet: save the workflow."),
    N_("Jira refused it: change the step and save to try again."), N_("Forget"),
    N_("In Jira: Settings, System, WebHooks, Create a WebHook. Paste the address and tick: {events}."),
    N_("By hand"), N_("Waits"), N_("Running"),
    N_("Stopped"),
    N_("Run {when}"),
    # A new credential in a window of the editor (plan 25)
    N_("Its values are kept encrypted. Nobody sees them again, you neither: they can only be written anew."),
    N_("Project"), N_("For the whole project"), N_("Only for the workflow {name}"), N_("Name#of a project or workflow"),
    N_("Kind"), N_("Values kept in"), N_("Flowyard, or a vault an admin connected in Settings."), N_("UAT (optional)"),
    # the tokens of a Webhook step that requires one (plan 28)
    N_("Tokens"), N_("Requires a token."), N_("UAT and test"), N_("Making the token…"), N_("New token"),
    N_("The old token stops working at once."), N_("Make a new token"), N_("Keep it"),
    N_("Callers send the header Authorization: Bearer <token>."), N_("The tokens could not be read."),
    N_("Hosts it may go to"),
    N_("Its values go only to these hosts: required, except for a secret, which needs them only to go out with HTTP Request. One a line, such as api.example.com or *.example.com (which leaves out example.com itself)."),
    N_("Required when UAT has values of its own."),
    N_("In UAT use the production values when it has none of its own"), N_("From the vault"),
    N_("No: the value typed above"), N_("Cancel"), N_("Create credential"),
    N_("The form could not be loaded."), N_("The secrets of the vault could not be listed."),
    # A step's input before it runs (plan 26)
    N_("Not run yet: what the steps before it gave in the last run"), N_("Some steps before it have no data yet."),
    N_("Run the steps before"), N_("The steps before it gave nothing here in the last run."),
    # Approval (plan 35): its people, and a run that waits for an answer
    N_("Search people and groups"), N_("Comment (optional)"), N_("Approve"), N_("Reject"), N_("Answer the request"),
    N_("The run waits for an answer at {step}."),
    N_("Waits for an answer"),
    N_("The project has no variables yet (its page, Variables)."),  # the project's variables in a step (plan 36)
    # packages of steps (plan 38)
    N_("Package: {name}"), N_("Package name"), N_("What is a package?"),
    N_("A package is a group of steps in a frame of their own. The workflow runs it with the step Run package, as a function: the items come in through Package input, go through its steps and come back out through Package output to the next step. Several Run package steps may run one package. Fold it to keep a long workflow tidy."),
    N_("Rename"), N_("Unfold"), N_("Fold"), N_("Unpack"), N_("New package"),
    N_("Pack into a package"), N_("A package's name has 1 to 60 characters."), N_("Another package has this name."),
    N_("Packing takes steps with one way in and one way out."), N_("A start cannot go into a package."),
    N_("These steps are in a package already."), N_("Choose the steps to pack first."),
    N_("A Loop, an Approval, a Form or a Run package cannot go into a package."),
    N_("Packed. These steps read a step that is in the package now and get nothing from it: {steps}"),
    N_("Choose a package"), N_("Package"), N_("Console"), N_("Map of the workflow"), N_("No package"), N_("Package added: {name}"),
    N_("Package removed: {name}"), N_("Package renamed: {from} → {to}"),
    # plan 57: a step that misses something, marked as the workflow is built
    N_("Missing: {list}"), N_("Show the next step that misses something"),
    N_("Export"), N_("Only the structure"), N_("With the steps' settings"),  # plan 58
    # the Code step's findings (plan 81)
    N_("Line {line}, column {column}: {name} is n8n's; here the code gets the data itself (items, or item and index)."),
    N_("Line {line}, column {column}: {name} is not declared."),
    N_("Line {line}: the last run failed here. {message}"),
    # steps from a file and to one (plan 78)
    N_("The chosen steps, only the structure"), N_("The chosen steps with their settings"), N_("Import steps"),
    N_("Put in the steps of a file: the export of a workflow or of steps, also one of n8n."),
    N_("There is no step to put in."), N_("These steps cannot be read."), N_("This Flowyard does not know these steps: {types}"),
    N_("{name} is at the path {path}: another start has the one it had."),
    N_("Steps put in from the file: {count}. Their credentials are chosen again."),
    N_("The file is too big: 2 MB at most."), N_("This is no workflow file of Flowyard."),
    N_("Something went wrong. Try again later."),
    # a newer version of a custom step offered (plan 60)
    N_("{name} {from} has a newer version {to}: check its settings after the update."), N_("Update"), N_("Not now"),
    N_("{name} is on version {version} now: check its settings, then save."), N_("Not carried over: {fields}."), N_("Updated: check its settings"),
    # the bar over chosen steps (the owner, 7. 12.)
    N_("The chosen steps"), N_("Turn off or on"), N_("Remove the chosen steps"),
    N_("Delete the package"),
    # the maker of custom steps (plan 60)
    N_("A block runs it"), N_("A custom step"),
    N_("A list of objects, or one: each goes out as an item."),
    N_("A project credential of this kind you may use; its UAT values."),
    N_("A step never holds a credential: whoever uses it chooses one of this kind."), N_("Add a block"),
    N_("Add a header"), N_("Add a parameter"), N_("Add a script"), N_("Add an operation"), N_("Address"),
    N_("Author"), N_("Back to Custom steps"), N_("Body (JSON)"),
    N_("Somebody saved this draft meanwhile."), N_("Choices, one a line"), N_("Code of {name}"),
    N_("Could not be saved"), N_("Credential"), N_("Default"), N_("Description"),
    N_("Draft {version}"), N_("Empty at first."),
    N_("Every workflow sees an installed step. A version once installed never changes: Edit makes the next one."),
    N_("Fields it shows"), N_("Got"), N_("Headers"), N_("Homepage"),
    N_("How the step signs in"), N_("Icon"), N_("Id"), N_("In the blocks: {expression}"), N_("Install"),
    N_("Install {name} {version}?"), N_("Items from"), N_("Items that would go out"),
    N_("JavaScript in a sandbox: it gets answer, params and json and returns the next answer. No network, no files."),
    N_("Kind of the new block"), N_("Kind of the new field"), N_("License"),
    N_("Like 1.2.0. A version once installed never changes."),
    N_("Like author.name: small letters, digits, - and dots. It stays with the step for good."), N_("May reach"),
    N_("Method"), N_("Name in expressions"), N_("No block yet: an operation does what its blocks do, in order."),
    N_("No field yet. A field is what whoever uses the step fills in."),
    N_("Not saved yet"), N_("Nothing on the network"),
    N_("On by default"),
    N_("Operation"), N_("Operations"), N_("Parts of the step"), N_("Query parameters"), N_("Reload"), N_("Remove"),
    N_("Remove the block {number}"), N_("Remove {name}"), N_("Run once"), N_("Running…"), N_("Saved"), N_("Saving…"),
    N_("Script"), N_("Scripts"), N_("Sent"), N_("Show the window of the step"),
    N_("Sign in with the credential of the step"), N_("Sign-in"),
    N_("Small letters, digits and _, starting with a letter, and no other field of that name."),
    N_("Small letters, digits and _, starting with a letter, and no other script of that name."),
    N_("Somebody saved this draft meanwhile. Reload it to go on; what you changed since is lost."),
    N_("The item (JSON)"),
    N_("This draft could not be read."), N_("Try could not run: {why}"),
    N_("Unnamed step"),
    N_("Version"), N_("What the step gets from the step before it: {expression} in its blocks."),
    N_("from {version}"), N_("Where it may connect"),
    N_("The step reaches public addresses only."),
    N_("Choice"), N_("Switch"), N_("Pairs of a name and a value"), N_("HTTP request"), N_("Items"),
    # a version's name and notes at its save, the drafts, the versions told by environment (the owner, 7. 12.)
    N_("Name of the version"), N_("Notes"), N_("Discard them"), N_("Keep them"), N_("Not deployed"),
    N_("Your unsaved changes from {when} are back."),
    N_("Version {number} was saved meanwhile: a save offers to merge."),
    N_("What changed, as Flowyard found it against the version in this environment: change it as you like. It is shown in the history of versions."),
    N_("Nothing changed since version {number}: it goes there with its own name and notes."),  # review of 7. 12.
    N_("Added: {names}"), N_("Changed: {names}"), N_("Removed: {names}"), N_("Connections: {list}"),
    N_("{count} added"), N_("{count} removed"), N_("{count} turned off or on"),
    N_("{count} changed"), N_("Notes: {list}"), N_("Packages: {list}"), N_("{names} and {count} more"),  # sticky notes in a version's notes (plan 62)
    # back and forward in a step's window (the owner, 7. 12.)
    N_("Previous step"), N_("Next step"), N_("Previous step: {name}"), N_("Next step: {name}"),
    # the place an admin chose for new credentials (the owner, 7. 12.)
    N_("An admin chose the place."), N_("Values kept in: {name}"),
    # the maker in five stages (plan 61)
    N_("A value from an item goes into the command as it is: put each through the filter shell_quote, never bare."),
    N_("The host of the credential whoever uses the step chooses must be one of these. On the local network also a name or an address, such as nas or 192.168.1.10."),
    N_("A JSON list in their order, such as [1, 2], or an expression that gives one."),
    N_("A file share, an SSH or FTP server, a database or a mail server shows here once a block of the step uses it (What it does)."),
    N_("A path in the share of the credential, such as reports/2026."),
    N_("A path on the server, such as /in/orders.csv."),
    N_("A sentence under the box, as this one: where the person finds what to fill in."),
    N_("Addresses separated by commas. Sent from the address of the credential."),
    N_("An expression, or the name of a script, giving the next page from the answer; nothing when there is no next page."),
    N_("Blind copy"),
    N_("Choose a credential: {kind}"),
    N_("Command"),
    N_("Continue: {stage}"),
    N_("Copy#of an email"),
    N_("Each request of an HTTP block that signs in is signed with EdgeGrid, and goes only to the credential's own host."),
    N_("First page"),
    N_("Folder"),
    N_("For a service that wants a token, a key or a password. An HTTP block then sends it where it says Sign in."),
    N_("HTML"),
    N_("Hide how it looks"),
    N_("Its blocks connect to a service: choose the kind they sign in with."),
    N_("More in the guide"),
    N_("More: id, version, author"),
    N_("New path"),
    N_("No field to fill in: the step always does the same."),
    N_("One host a line: api.example.com, or *.example.com for every host under it. No address, port or https:// — the step reaches nothing else, not even by a redirect."),
    N_("One sentence on what it does, under its name in the list of steps."),
    N_("Pages at most"),
    N_("Query"),
    N_("Runs on the server of the credential. The answer: exit_code, stdout and stderr."),
    N_("Runs the block before it again for each next page. In that block, the page is {page}."),
    N_("Show how it looks"),
    N_("Small letters, digits and _; kept in the workflows that use it."),
    N_("Subject"),
    N_("Such as the list of the answer's body. The answer after paginate is all of them in one list."),
    N_("Text, or an expression, such as the answer of a block before."),
    N_("The answer of Read: name, size and the text (base64 for a file that is no text)."),
    N_("The blocks of the step cannot sign in with this kind."),
    N_("The hosts of the addresses its HTTP blocks call, such as api.cloudflare.com."),
    N_("The step as its user sees it"),
    N_("To#of an email"),
    N_("Values of the query"),
    N_("What each page adds"),
    N_("What it does"),
    N_("What the editor's list of steps and the canvas call it, such as Cloudflare."),
    N_("What the file holds"),
    N_("What the step's window offers under Operation, such as Purge the cache."),
    N_("What the window shows above the box, such as Zone ID."),
    N_("Whoever uses the step fills in under Credentials: {fields}."),
    N_("With %s where a value goes (PostgreSQL and MySQL alike), never the value itself. The answer: its rows."),
    N_("Calls an address on the web."),
    N_("Says what goes out of the step."),
    N_("Runs a piece of JavaScript of the step."),
    N_("Pages"),
    N_("Runs the block before it again for each next page."),
    N_("File share (SMB)"),
    N_("Lists, reads, writes, renames or deletes files on a share."),
    N_("FTP or SFTP"),
    N_("The same on an FTP, FTPS or SFTP server."),
    N_("SSH command"),
    N_("Runs a command on a server."),
    N_("Database query"),
    N_("Asks PostgreSQL or MySQL."),
    N_("Sends an email."),
    N_("A line of text; it may hold an expression."),
    N_("One of a list you give."),
    N_("On or off."),
    N_("A number."),
    N_("JSON, for a whole object or list."),
    N_("Pairs of a name and a value, such as headers."),
    N_("Web addresses (HTTP)"),
    N_("File shares (SMB)"),
    N_("FTP, FTPS and SFTP servers"),
    N_("SSH servers"),
    N_("Databases (PostgreSQL, MySQL)"),
    N_("Mail servers (SMTP)"),
    N_("List a folder"),
    N_("Read a file"),
    N_("Write a file"),
    N_("Rename or move"),
    N_("What the step does"),
    N_("What the person using it fills in"),
    N_("Where it connects and how it signs in"),
    N_("Try and install"),
    N_("Start with what the step is: the name the editor's list shows, one sentence on what it does, and an icon. For example: Cloudflare, Lists the zones and purges the cache. The id and the version, under More, tell it apart from other steps and from its own later versions."),
    N_("Fields are the boxes in the step's window that whoever uses the step fills in, such as Cloudflare's Zone ID. In the blocks you use a field as {example}. A step that always does the same needs no field."),
    N_("Say which hosts the step may reach, for each protocol its blocks use, such as api.cloudflare.com: it reaches nothing else. When the service wants a token or a password, choose the kind of credential: whoever uses the step chooses one of theirs, and the step never holds it."),
    N_("An operation is one thing the step can do, such as List the zones. It is a list of blocks that run in order for each item: call an address, read a file, run a script… What a block gives back is {answer} in the next one; an Items block says what goes out of the step."),
    N_("Run an operation once, now, with your own credential, and see what each block sent and got; nothing is kept. When it works, install it: the step then is in the list of steps of every workflow."),
    N_("Trigger#a step in the store"),  # a service's trigger in its section of the store (plan 69)
    N_("Services#a caption of the store"),  # before the services' sections of the store (plan 72)
    N_("And {count} more: type to narrow them."), N_("Now: {sample}"),  # offered values, a pattern's sample (64)
    N_("Fill in for"),  # a step's buttons that fill several fields (plan 64)
    N_("Output {id}"), N_("At most {count} rows."), N_("Move row {number} up"), N_("Move row {number} down"),
    N_("Remove row {number}"),  # rows (plan 66; a row said by its number: review of plans 64-67)
    # a field's choices loaded from the service (plan 67)
    N_("Load from the service"), N_("Loaded: {count}"), N_("The service gave no choice."),
    N_("Choose the step's credential first."), N_("Choose {field} first."),
    # a long list of choices picked from a panel (plan 73)
    N_("Choose…"), N_("Nothing chosen."), N_("Search"), N_("All of {group}"),
    N_("Chosen: {count}"),
    # the cron of a Schedule, built by clicking (plan 63)
    N_("Minutes"), N_("Hours"), N_("Months"), N_("Days of the week"), N_("Days of the month"),
    N_("All#of a cron's row"), N_("Every minute#of a cron"), N_("Every 5#minutes"), N_("Every 15#minutes"),
    N_("Every 30#minutes"), N_("On the hour"), N_("Next runs"), N_("This cron cannot be read yet."),
    N_("A day that fits either the days of the month or the days of the week runs."), N_("Mon#a short day"),
    N_("Tue#a short day"), N_("Wed#a short day"), N_("Thu#a short day"), N_("Fri#a short day"), N_("Sat#a short day"),
    N_("Sun#a short day"), N_("Jan#a short month"), N_("January#a month"), N_("Feb#a short month"),
    N_("February#a month"), N_("Mar#a short month"), N_("March#a month"), N_("Apr#a short month"),
    N_("April#a month"), N_("May#a short month"), N_("May#a month"), N_("Jun#a short month"), N_("June#a month"),
    N_("Jul#a short month"), N_("July#a month"), N_("Aug#a short month"), N_("August#a month"),
    N_("Sep#a short month"), N_("September#a month"), N_("Oct#a short month"), N_("October#a month"),
    N_("Nov#a short month"), N_("November#a month"), N_("Dec#a short month"), N_("December#a month"), N_("Monday"),
    N_("Tuesday"), N_("Wednesday"), N_("Thursday"), N_("Friday"), N_("Saturday"), N_("Sunday"),
    N_("A field holds a text that is no valid JSON. Mend it first: it is in no version and no run."),
    N_("A list could not be loaded."),
    N_("Click into a field that takes text first."),
    N_("Some parts of the file have a shape the maker cannot edit and are left out: {parts}."),
    N_("Take the credential away"),
    N_("The pinned data could not be kept: {why}"),
    N_("The window shows once the step has no problem left: each stage lists its own."),
    N_("Try runs once the step has no problem left: each stage lists its own."),
    N_("{why} What was here before is kept."),
    N_("Workflow (id {id})"),
    N_("0 to 5 retries, 1 to 60 seconds between them. What the service did before its answer was lost is done again."),
    N_("Loaded: {count}, and there are more. Type the one that is not among them."),
    N_("Credentials taken off: {names}"),
    N_("Not saved: the marked steps have credentials you may not use."),
    N_("Production takes only finished steps: where one needs a credential, choose one of yours there."),
    N_("Runs of the version you save act for you. Saving takes the credentials you may not use off these steps:"),
    N_("Save without these credentials?"),
    N_("Take off and save"),
    N_("a credential you do not see"),
)

# Texts with a count (tn() in the editor; plan 16, Task 1): /editor-texts.json gives each plural form
# of the reader's language as "<key>_<form>", its {count} kept for the editor to fill in.
EDITOR_PLURALS = (
    Nn_("{count} item"), Nn_("{count} more item"), Nn_("{count} time"),  # the batches of a loop a step ran (plan 20)
    Nn_("{count} step"),  # a package's frame (plan 38)
    Nn_("{count} line"),  # Code's console in a step's data (plan 39)
    Nn_("{count} Run package steps call this package. Unpack and delete them?"),
    Nn_("{count} steps are not finished"),  # plan 57
    Nn_("{count} steps are marked"),  # in a folded package
    Nn_("{count} connection or field does not fit here and is left out."),  # a paste (pasting.js)
    Nn_("Delete the package with its {count} steps?"),  # the owner, 7. 12.
    Nn_("Delete the package with its {count} steps and the Run package steps that call it?"),
    Nn_("{count} thing is still missing before it can be installed; each stage says its own."),  # plan 61
    Nn_("{count} problem"),
)
