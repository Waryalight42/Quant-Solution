# Review evidence on your desktop

Run `python -m quant_solution.interfaces.review` with the package installed
and a Python build that includes Tk. The window starts without a project.
It needs no web browser, provider account, server or network connection.
On a machine without a graphical display, use the [CLI](cli.md).

## Open a local project

1. Choose **Open trusted folder** and select the existing directory that
   contains your `project.sqlite`. Use a direct local folder that you control.
   The window never creates a new project. Opening an existing one can
   initialize missing review and library tables.
2. Choose **Needs review**, **Blocked**, **Accepted** or **All visible**.
   Enter part of a claim key and press Enter to narrow the queue. The
   count is the number visible in that filter. Unavailable claims are
   hidden, including any that depend on withdrawn evidence.
3. Select a row. Compare the proposed statement, prior decision, formula
   reading, comparator, checks and assumptions with the highlighted
   original span. Use the **Observation** selector to inspect each anchor,
   including contrary evidence. The scrollable right panel shows the
   surrounding raw extracted region, location, zero-based character range
   with exclusive end, engine and permission receipts. Control characters
   appear as escape sequences. For visual documents, check the original
   file separately. Extracted text can contain recognition errors.
4. Choose a decision and type a reviewer label and a reason. For
   **Accept**, open every observation, tick each applicable assumption
   separately and retype the complete proposed reading if there is a
   formula. No acknowledgement starts selected. Formula consistency alone
   cannot resolve contradictory observations or a missing prerequisite.
5. **Record decision** appends to the actual project history and reloads
   the queue. A reviewer label documents intent and provides no authentication.
   To change an existing decision, explicitly reopen the claim when allowed.
   A correction to the claim itself uses the [CLI](cli.md) or
   [notebook API](review.md) and always requires fresh review.

Tab moves between controls. Arrow keys select rows or options. Space toggles
a focused assumption. F5 reloads the queue and clears the selection and
unfinished decision. Drag the dividers to adjust the reading areas.

## Permissions and stale data

The numbers beside **Store** and **Extract** identify current grant
revisions for the source followed by any nested components. They do not
grant permission to share evidence, export quotations or run inference.
The window has no export, remote processing or grant-editing control.

With a project open, a read-only check of local revision counters and
permission deadlines runs about every two seconds while the event loop
is responsive. A change closes the view and clears the evidence. Reopen
the project and check the new revision. The check is conservative and can
also respond to unrelated changes in that project. The ledger still checks
visibility and the exact claim token at decision time. There is no timer or
service left running after the window closes.

This is a single-owner desktop tool. Displayed material cannot be recalled.
Protect the workspace and screen as you would the original documents.
Use a trusted machine and keep backups. The application runs ledger checks
synchronously, so large queues can take time to load. A withdrawn-window
test exercises selection, evidence highlighting, individual acknowledgements,
submission and clearing after revocation where Tk is available. Visual
layout, assistive technology and native folder dialogs need manual checks
on each target platform.
