# ZachApp test suite review

Dec 21, 2026 · @David

## Verdict

This is a good suite with a blind spot around PDFs. Of 433 tests (834 cases), 351 are good, 65 are weak and 17 are bad. All 57 expected failures are failing for the right reason.

- **Strongest:** permissions, payments, timesheets and accounting. They check exact numbers and real database rows, and they go red when the code breaks.
- **Weakest:** PDFs. An invoice printing the wrong total, or with no PAID stamp, passed all 88 PDF and billing cases.
- **Missing:** two requests arriving together, tables with more than one record, and blank or negative input. Those gaps hide real bugs, listed under “Tests to add”.

Fix these first:

1. Mark the 57 expected failures with `xfail(strict=True)`, so a red build means something new broke.
2. Read the text of each PDF instead of comparing its bytes (findings 1 and 2).
3. Add the first five tests under “Tests to add”. Each one fails today because of a real bug.

The other tabs cover every test: what it tests, how, a change that turns it red, and a verdict. The number beside a weak or bad verdict is the finding below that explains it.

## How the tests were checked

Each test got the check from your rubric: break the code and see if it goes red. All of this ran on the `testing` branch in a scratch copy with Postgres 16 (yours is 15). Nothing in your repo was changed.

- **Baseline:** 777 passed and 57 failed, as you expected. A shuffled run gave the same 57, so no test depends on another.
- **With your documented fixes applied:** all 834 passed. The expected failures are fair, and none contradict each other.
- **Deliberate breakages:** about 1,300 single changes to the code, such as a deleted line or a flipped condition. 432 of the 433 tests went red at least once. The exception is in finding 7.

Going red once doesn’t make a test good. The findings below are cases where a test stayed green when it shouldn’t have.

## Bad tests

These 17 can stay green while the thing they name is broken, or they protect nothing.

### 1. PDF tests that compare raw bytes (3 tests)

`test_mark_paid`, `test_void_invoice`, `test_approve_regenerates_pdf_with_approval`

They check that the PDF’s bytes changed. The bytes change anyway: the embedded fonts carry the time of rendering, so two identical invoices made a second apart differ. The tests catch a PDF that is never rebuilt, but not one rebuilt wrongly.

- With the VOID stamp deleted, `test_void_invoice` passed 5 of 6 runs.
- With the approval left off the rebuilt PDF, the approval test passed 2 of 5 runs.

That makes them flaky exactly when they should fail. Read the text instead. This version (using `pypdf`) caught the missing stamp:

```python
def pdf_text(data):
    pages = pypdf.PdfReader(io.BytesIO(data)).pages
    return "\n".join(p.extract_text() for p in pages)

assert "PAID" not in pdf_text(before)
assert "PAID" in pdf_text(after)
assert "Total $250.00" in pdf_text(after)
```

### 2. Template tests that match the wrong text (2 tests)

`test_invoice_template_renders_key_values`, `test_estimate_template_renders_approval`

- `"PAID" in html` is always true, because a CSS comment in `invoice.html` contains the word. An unpaid invoice passes too.
- `"APPROVED"` also matches the “APPROVED & SIGNED” label. `"Jane Doe"` is both the client and the signer, so removing the signature goes unnoticed.
- Neither checks the total. Nothing else in the suite does either.

Use a signer name that differs from the client, and assert on the PDF’s text.

### 3. “Passes the guard” tests that accept a crash (3 tests)

`test_owner_passes_every_guard`, `test_manager_passes_the_guard_on_manager_and_user_routes`, `test_employee_passes_the_guard_on_user_routes`

They accept any code except 401 and 403, including 500. Today `POST /invoices/999/resend-email` returns 500 and the Owner test passes. Add `assert r.status_code < 500`.

### 4. A public-route test that passes when the route is gone (1 test)

`test_public_routes_do_not_require_login`

It accepts anything but 401. With the approve, PDF and pay routes renamed, a 404 would still count as success; the approve and PDF cases were run that way and passed. Expect the exact code for each route.

### 5. An email test that misses a dead button (1 test)

`test_estimate_email_contents`

The link appears twice: on the button and as text below it. Pointing the button at `#` passed all 125 email and estimate cases. Check for `href="http://frontend.test/estimate/tok123"`.

### 6. A leak check that only knows eight names (1 test)

`test_public_view_shows_customer_fields_only`

It lists eight fields that must be absent. Adding the client’s email and the internal ID under other names passed all 27 cases. Compare the full set of keys with the allowed set, as `test_assignable_users_only_active_employees_and_managers` already does.

### 7. Tests that protect nothing (6 tests)

| Test | Why |
| --- | --- |
| `test_mark_invoice_first_view_stamps_and_notifies_once` | No route calls the function |
| `test_mark_invoice_first_view_not_found` | Same function |
| `test_is_stripe_configured_reflects_config` | Nothing calls the helper |
| `test_format_tax_label` | Nothing calls the helper |
| `test_deleting_notification_removes_read_receipts` | No app code deletes notifications; it tests Postgres |
| `test_single_migration_head` | With two heads, the database setup fails first, so this check never runs |

Delete the unused helpers with their tests, or keep the tests until the feature arrives. The migration check can go: the suite already stops with a clear Alembic error.

## Weak tests

These 65 do catch something. Each has a gap worth closing when you next touch the file.

### 8. The route list is typed by hand (1 test)

`test_every_protected_route_requires_login` can’t see a new route. Adding an unguarded `/finances/export/all` left all 358 auth and accounting cases green. Your document says this test catches that. Build the list from the app instead:

```python
for path, methods in app.openapi()["paths"].items():
    for method in methods:
        r = await client.request(method, re.sub(r"\{\w+\}", "999", path))
        if r.status_code != 401:
            open_routes.add((method, path))
assert open_routes == PUBLIC_ROUTES   # the 8 you mean to be public
```

### 9. 404 tests that can’t tell “no record” from “no route” (29 tests)

FastAPI also returns 404 for a route that doesn’t exist. After renaming five routes, nine of these tests still passed. Assert that the message isn’t FastAPI’s default, `Not Found`. A one-line helper covers all 29.

### 10. Only one record in the table (14 tests)

With one row, code that ignores its filter looks correct. All of these passed:

- Deleting a job unlinks **every** estimate in the database.
- A job’s Paid status counts **other jobs’** invoices.
- “Mark all read” skips items that **someone else** has read.
- The next number is taken from any row, not the highest. Two sends can’t show this; three can.

Seed a second, unrelated record and check it didn’t change.

### 11. Tests that check less than they claim (9 tests)

- `test_create_client_with_addresses` and the matching edit test check only the street. Losing line 2 and swapping city and state passed.
- `test_resend_email` passed with a wrong customer link and with resend changing the status.
- `test_update_draft_replaces_items_and_recomputes` passed when the new client, address or tax location wasn’t saved. The invoice version has the same gap for tax location and disclaimer.
- `test_staff_mark_all_read_only_touches_visible` counts one receipt. It passed when the receipt was for the hidden item.

### 12. Tied to how the code is written (10 tests)

Most of `test_pdfs.py` calls private helpers (`_build_invoice_context`, `_build_filename`) and checks dictionary keys. That is how `sent_data` slipped through: the key test passes while the PDF is blank. Check the finished PDF instead.

`test_generate_invoice_pdf_writes_real_pdf` also fixes the exact filename. If you solve the filename clash by adding `invoice_` to invoices, it breaks. Adding `estimate_` to estimates passes everything.

### 13. Too much in one test (2 tests)

`test_send_estimate` and `test_send_invoice` each check about a dozen things, so the first failure hides the rest. Split them into number, tax, PDF and email.

## Problems with the suite as a whole

- **It is always red.** With 57 known failures, a 58th is easy to miss. `@pytest.mark.xfail(strict=True, reason=...)` keeps the build green now, and turns red once a fix lands so you remember to remove the mark.
- **Running one file always fails.** Coverage must reach 90% on every run, so `pytest tests/test_notifications.py` passes 16 of 16 and still exits with an error. Move the coverage options out of `pytest.ini` and into the full-run command.
- **It is slow.** The full run took about 4 minutes. Rendering real PDFs is about half of the time without coverage. Fake the renderer everywhere except the PDF tests.
- **It can fail at New Year.** The year is read once at the start, in UTC. A run that crosses 5 p.m. Denver time on December 31 could fail up to 11 tests.

## Where your document and the tests disagree

Every test in the code is in your document, and its totals (834, 777, 57, 97.8% coverage) are right. These details aren’t:

| Your document says | The code says |
| --- | --- |
| Catalog 27, tax 17, PDFs 22, email 15 cases | 24, 18, 21 and 13. The document’s per-file counts add up to 839 |
| 77 protected routes | 76 |
| The login matrix fails if “a new route forgot its guard” | It only sees routes typed into its list (finding 8) |
| Marking paid and voiding check the PAID and VOID watermarks | They check only that the bytes changed (finding 1) |
| The approval template test fails if “the template dropped the block” | Dropping the signature or the stamp passes (finding 2) |
| The estimate email test fails if the link points to the wrong place | Only if both links do (finding 5) |
| `test_resend_email` confirms resend “changes nothing else” | It compares only the number, address and subject (finding 11) |
| Creating a client saves “all fields” | Only the street is checked in each address (finding 11) |
| Requiring a name stops nameless clients | A blank name (`""`) is accepted today |

You mentioned 15 test files; there are 17. “Part 2 — Frontend tests” is an empty heading.

## Tests to add

All 834 tests miss the behavior below. Each result was observed by running the app unless marked otherwise.

### Real bugs: add these first

| # | Test to add | What happens today |
| --- | --- | --- |
| 1 | The Stripe charge equals the total on the PDF | $54.00 at 6.75% prints **$57.65** and charges **$57.64**. The total is never rounded to cents. It affects about 1 in 10 whole-dollar amounts at 6.75%, and none at 6% |
| 2 | A line item with no description prints blank | The customer’s PDF shows the word **None** |
| 3 | Two clock-ins at the same moment make one shift | Both succeed. After that, clock-out and the current-shift page return 500 until the extra shift is deleted |
| 4 | The last Owner can’t be demoted | An Owner can edit their own role to Employee, leaving no Owner. Delete and deactivate are guarded; edit isn’t |
| 5 | A user needs a real password | A blank password is accepted, and that user can log in with it |
| 6 | Two invoices sent at once both get numbers | One or two of three return 500. Sending the same invoice twice at once emails the customer twice |
| 7 | Stripe delivering an event twice at once notifies once | Three simultaneous deliveries made 3 notifications. The current test sends them one after another |
| 8 | Bank payments that clear later mark the invoice paid | The app ignores `checkout.session.async_payment_succeeded`, the event [Stripe sends](https://docs.stripe.com/checkout/fulfillment) when a delayed payment succeeds. The invoice stays Sent. This matters only if you allow delayed methods |
| 9 | An estimate can’t be created on another client’s job | It is accepted. Your rule covers linking, but creating skips the check |

### Before you fix the approval PDF

The PDF templates don’t escape HTML. A name typed as `<b>Bold</b>` goes in as markup. Today only the Owner’s own data reaches a PDF. Once approval rebuilds it, the signature will too, and anyone with the link can type that. Turn on Jinja’s `autoescape` in the same change, and add a test that a signature containing tags prints as plain text.

### Gaps in coverage

- **Two of everything:** repeat the job delete, Paid status and mark-all-read tests with a second, unrelated record (finding 10).
- **Bad numbers:** negative prices, hours and money in are accepted. So is “due in days” with no number of days.
- **Blank text:** blank client names and item names are accepted.
- **Fields nobody checks:** the invoice disclaimer, line descriptions, and the address and tax location on edit can stop saving unnoticed.
- **List order:** approving, voiding, paying and linking should move a record to the top. Only create, edit, send and archive are tested.
- **A shift edited with no break:** every edit test that should succeed uses a break above 0. Rejecting 0 goes unnoticed.
- **Migrations with data:** they run only on an empty database. A new required column with no default would pass here and fail on your real one.
- **The logo:** if it goes missing from PDFs, nothing notices.

### Decide first, then test

- **Should Rad Renovations PDFs say Rad Renovations?** Both templates always print “Rad Power Washing” at the top. Emails and Stripe use the job’s brand.
- **Can an estimate number be reused?** Delete a sent estimate and the next one gets the same number.
- **Which day is it?** Dates are stored in UTC. From reading the code, an 8 p.m. clock-in in Ohio is filed under tomorrow, and an invoice sent then shows tomorrow’s date.
- **What if a voided invoice gets paid?** The webhook ignores it and nobody is told, though the money has moved. This can happen if checkout was open before the void.
- **Can you edit an event whose worker has since been deactivated?** Your new rule would block even a name change.

## The 57 expected failures

All 57 are legitimate: each fails because of the bug its docstring names, and all pass once your documented rules are in place.

| File | Red today | Cause |
| --- | --- | --- |
| Estimates | 19 | Job status rules (10), `email_status` missing (4), unchecked IDs and passwords (5) |
| Billing | 13 | Resend crash (5), delete guard commented out (3), Void counted as unpaid (2), unchecked IDs (2), wording (1) |
| Jobs | 9 | Any status text is accepted, and the default is `New` |
| Calendar | 7 | Dates ignored on edit, no date or worker checks |
| Customer page | 2 | Drafts viewable, PDF not rebuilt on approval |
| Payments | 2 | `VOID` against `Void`, 404 for unknown invoices |
| PDFs | 2 | `sent_data` typo, filename clash |
| Migrations | 2 | Index mismatch, two broken downgrades |
| Auth | 1 | Deactivated users keep access |

Three things to know as you fix them:

- `test_approve_regenerates_pdf_with_approval` can go green on a wrong fix. Rewrite it first (finding 1).
- At least ten cases that pass today do so only because the feature doesn’t exist yet, such as `test_estimates_never_move_a_later_job_backwards`. They start working for you once the status rules are in.
- Nine of the 57 are one-line fixes: the missing `db` (5), `VOID` (1), `sent_data` (1), the notification wording (1), and the job default (1).

# Auth: test\_auth.py

26 tests, 335 cases. The permission matrix works: weakening the guards turned exactly the affected routes red. Its weak spots are the “passes the guard” tests and the hand-typed route list. Numbers in the last column point to the findings on the Review tab.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_hash_password_never_stores_plaintext` | Passwords are stored as bcrypt hashes | Hashes a password; result differs from the input and starts with `$2` | `hash_password` returns its input | Good |
| `test_hash_password_is_salted` | Equal passwords get different hashes | Hashes the same string twice and compares | A fixed salt is used | Good |
| `test_verify_password_accepts_correct_and_rejects_wrong` | Password checking works both ways | Verifies the right and a wrong password against one hash | `verify_password` always returns True | Good |
| `test_token_round_trip_carries_user_id_and_permissions` | A token carries the user ID and role | Creates a token, decodes it, reads `sub` and `permissions` | `sub` is renamed in the payload | Good |
| `test_token_expires_after_12_hours` | Sessions last 12 hours | Pins the constant at 720 and compares `exp` with now + 720 min, within 5 s | The constant becomes 60 × 24 | Good |
| `test_expired_token_is_rejected` | Expired tokens fail to decode | Signs a token that expired 1 s ago, expects ValueError | Expiry checking is switched off | Good |
| `test_token_signed_with_another_key_is_rejected` | Only our key is trusted | Signs with a different key, expects ValueError | Signature checking is switched off | Good |
| `test_tampered_token_is_rejected` | A payload can’t be edited | Puts an Owner payload in an Employee token, keeps the old signature | Signature checking is switched off | Good |
| `test_garbage_token_is_rejected` | Junk fails cleanly | Decodes `not-a-jwt`, expects ValueError | `JWTError` stops being caught and re-raised | Good |
| `test_capability_helpers` (5) | Role rules, including case | Checks both helpers for Owner, Manager, Employee, `owner` and blank | Employee is added to the manager tier | Good |
| `test_missing_authorization_header_returns_401` | No header means 401 | GET /jobs/ with no header, checks code and message | The header check is removed | Good |
| `test_malformed_authorization_header_returns_401` (4) | Only `Bearer <token>` is accepted | Sends four bad header shapes | The `startswith("Bearer ")` check goes, so `Bearer` alone crashes | Good |
| `test_invalid_token_returns_401` | A junk token gives 401 | Sends `not.a.token`, checks code and message | ValueError is no longer caught, giving a 500 | Good |
| `test_expired_token_returns_401` | An expired session is refused by the API | Real user, token expired 1 min ago | Expiry checking is switched off | Good |
| `test_token_without_subject_returns_401` | A token without a user is refused | Signs a valid token with no `sub` | The `user_id is None` check is removed (500) | Good |
| `test_token_for_deleted_user_returns_401` | Deleted users lose access | Deletes the user, then calls with their token | The `user is None` check is removed | Good |
| `test_valid_token_is_accepted` | A normal login works | An Employee calls GET /jobs/ | GET /jobs/ is tightened to Owner only | Good |
| `test_guards_use_current_database_role_not_token_role` | Role changes apply at once | Same token gets 403, user is promoted in the database, then gets 200 | Guards read the role from the token | Good |
| `test_deactivated_user_with_live_token_is_rejected` | Deactivation locks the user out at once | Deactivates, then calls with a live token | **Red today:** `is_active` is never checked | Good |
| `test_every_protected_route_requires_login` (76) | Listed routes need a login | Calls each with no header, expects 401 | A listed route loses its guard. A new, unlisted route goes unnoticed | Weak (8) |
| `test_employee_is_forbidden_from_manager_and_owner_routes` (60) | Employees can’t reach higher routes | Calls each as an Employee, expects 403 | `require_owner` becomes `get_current_user` | Good |
| `test_manager_is_forbidden_from_owner_routes` (47) | Managers can’t reach Owner routes | Calls each as a Manager, expects 403 | An Owner route is lowered to manager level | Good |
| `test_manager_passes_the_guard_on_manager_and_user_routes` (29) | Managers aren’t locked out | Expects anything except 401 or 403 | A manager route is tightened to Owner. A crash (500) still passes | Bad (3) |
| `test_employee_passes_the_guard_on_user_routes` (15) | Employees can use their own routes | Same check as an Employee | A user route is tightened to Owner. A crash still passes | Bad (3) |
| `test_owner_passes_every_guard` (75) | The Owner can reach everything except clock-in | Same check as the Owner | The guard rejects Owners. It passes today on a route that returns 500 | Bad (3) |
| `test_public_routes_do_not_require_login` (7) | Customer pages work without a login | Calls each anonymously, expects anything but 401 | A login guard is added. Deleting the route still passes | Bad (4) |

# Employees and clients

Both files are mostly strong: they check database rows, not just responses. The two address tests claim more than they check. Numbers in the last column point to the findings on the Review tab.

## Employees: test\_employees.py

34 tests, 42 cases.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_owner_creates_user` | A new user is saved in full, password hashed | POSTs a user, checks each response field, reads the row and verifies the hash | The password is stored as typed | Good |
| `test_create_user_without_pay_fields` | Pay type and rate are optional | Creates with both null | `pay_rate` becomes a required number | Good |
| `test_create_user_duplicate_email_rejected` | Emails are unique | Creates with a used email, expects 400 and one row | The duplicate check is removed (500) | Good |
| `test_create_user_invalid_values_rejected` (4) | Only listed roles and pay types | Sends `Admin`, `owner`, `Weekly` and a text rate, expects 422 | `permissions` becomes a plain string | Good |
| `test_create_user_missing_required_field_rejected` (4) | Name, role, email, password required | Drops each in turn, expects 422 | `password` gets a default | Good |
| `test_login_success_returns_working_token` | Login returns a usable token | Logs in, decodes the token, uses it on /timesheets/me | The token is issued for the wrong user ID | Good |
| `test_login_wrong_password` | A wrong password is refused | Logs in with a bad password, checks 401 and message | The password check is skipped | Good |
| `test_login_unknown_email_gives_same_message` | Login doesn’t reveal which emails exist | Unknown email; same 401 and message | The message becomes “No such user” | Good |
| `test_login_deactivated_user_blocked` | Deactivated users can’t log in | Inactive user, right password, expects 403 | The `is_active` check is removed | Good |
| `test_login_deactivated_user_with_wrong_password_reveals_nothing` | “Deactivated” shows only after a correct password | Inactive user, wrong password, expects 401 | The two checks swap order | Good |
| `test_login_missing_fields` | Malformed login is refused | Sends no password, expects 422 | `password` becomes optional | Good |
| `test_list_users_includes_everyone` | The list includes inactive staff | Seeds 4 users, compares the ID set | The query filters on `is_active` | Good |
| `test_assignable_users_only_active_employees_and_managers` | Pickers show active staff and 3 fields only | Seeds 4 users, checks IDs and the exact field set | `email` is added to `UserAssignable` | Good |
| `test_get_user` | Fetch one user | Gets an existing ID, checks the email | The route returns another user | Good |
| `test_get_user_not_found` | Missing user gives 404 | GET ID 9999, checks code and message | The `user is None` check goes (500) | Good |
| `test_update_user_fields` | All five fields save on edit | PUTs new values, reads the row | `user.pay_rate = ...` is deleted | Good |
| `test_update_user_blank_password_keeps_old_one` (2) | Blank or null keeps the password | Edits, then logs in with the old password | `if data.password:` is removed | Good |
| `test_update_user_new_password` | A new password replaces the old | Edits; old login fails, new one works | The new hash is never assigned | Good |
| `test_update_user_email_taken_by_someone_else` | Can’t take another user’s email | Edits to the Manager’s email, expects 400 | The duplicate check is removed (500) | Good |
| `test_update_user_keeping_own_email_is_fine` | Your own email isn’t a duplicate | Edits only the name, expects 200 | `User.id != user_id` is dropped | Good |
| `test_update_user_not_found` | Missing user gives 404 | PUT ID 9999 | The lookup stops raising 404 | Good |
| `test_deactivate_employee` | Deactivation saves and blocks login | Deactivates, checks response, row and login | `user.is_active = active` is deleted | Good |
| `test_deactivate_keeps_timesheet_history` | Pay history survives deactivation | Seeds a shift, deactivates, counts shifts | Deactivation deletes timesheets. The response isn’t checked, so a failing deactivate still passes | Weak (11) |
| `test_owner_cannot_be_deactivated` | The Owner can’t be locked out | Deactivates the Owner, expects 400 and still active | The Owner guard is removed | Good |
| `test_reactivate_user` | Reactivation restores login | Reactivates, then logs in | The route passes False | Good |
| `test_reactivating_an_owner_is_allowed` | The guard only blocks deactivation | Reactivates the Owner, expects 200 | `and not active` is dropped from the guard | Good |
| `test_activation_user_not_found` (2) | Missing user gives 404 | Both routes on ID 9999 | The lookup stops raising 404 | Weak (9) |
| `test_delete_user_with_correct_password` | Delete removes the user, shifts and read marks | Seeds both, deletes, counts rows | `db.delete(user)` is removed | Good |
| `test_delete_user_wrong_password` | A wrong password blocks the delete | Expects 403 and the user still exists | The password check is skipped | Good |
| `test_owner_cannot_delete_self` | The Owner can’t delete themselves | Right password on own ID, expects 400 | The self-delete guard is removed | Good |
| `test_delete_user_not_found` | Missing user gives 404 | Right password, ID 9999 | The lookup stops raising 404 | Weak (9) |
| `test_delete_user_requires_password_field` | The password field is required | Empty body, expects 422 | `password` becomes optional | Good |
| `test_user_timesheets_newest_first_and_only_theirs` | One user’s shifts, newest first | Seeds 2 for the employee and 1 for the manager, checks ID order | The user filter or the sort is dropped | Good |
| `test_user_timesheets_empty` | No shifts gives an empty list | Calls for a new employee | The service raises 404 on no rows | Good |

## Clients: test\_clients.py

16 tests, 19 cases.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_create_client_with_addresses` | A client saves with addresses and a timestamp | POSTs 2 addresses, checks name, phone, email, both streets, row count | Addresses aren’t appended. Losing line 2 or swapping city and state still passes | Weak (11) |
| `test_create_client_minimal` | Only the name is required | POSTs just a name | `phone` becomes required | Good |
| `test_create_client_requires_name` | The name field is required | Omits it, expects 422 | `name` becomes optional. A blank name is accepted today | Good |
| `test_create_client_address_requires_fields` (4) | Street, city, state, ZIP required | Drops each in turn, expects 422 | `zip` becomes optional | Good |
| `test_list_clients_most_recently_modified_first` | Newest-edited first | Creates A, B, then edits A | The sort is dropped, or edits stop bumping the timestamp | Good |
| `test_list_clients_includes_addresses` | The list carries addresses | Seeds one client, counts its addresses | `addresses` leaves the response schema | Good |
| `test_get_client` | Fetch one client | Checks name and city | The route stops returning the record. With one row in the table, a lost ID filter still passes | Weak (10) |
| `test_get_client_not_found` | Missing client gives 404 | GET ID 9999, checks code and message | The `client is None` check goes | Good |
| `test_update_client_fields_and_replace_addresses` | Edits save and old addresses are deleted | Edits to a different address, checks the old row is gone | `client.addresses.clear()` is removed. Losing line 2 or swapping city and state still passes | Weak (11) |
| `test_update_client_can_remove_all_addresses` | An empty list clears addresses | PUTs `[]`, counts rows | `clear()` is removed | Good |
| `test_update_client_does_not_change_existing_job_addresses` | Past jobs keep their address | Seeds a job, edits the client, reads the job | A client edit rewrites job addresses. The PUT’s response isn’t checked | Good |
| `test_update_client_not_found` | Missing client gives 404 | PUT ID 9999 | The lookup stops raising 404 | Good |
| `test_delete_client_removes_client_and_addresses` | Delete removes both | Deletes, then counts rows | `db.delete(client)` is removed | Good |
| `test_delete_client_with_jobs_blocked` | A client with jobs is protected | Seeds a job, expects 400 and the client still there | The job-count guard is removed (500). Counting every client’s jobs still passes | Weak (10) |
| `test_delete_client_with_estimates_blocked` | A client with estimates is protected | Seeds an estimate, expects 400 | The estimate guard is removed. Counting every client’s estimates still passes | Weak (10) |
| `test_delete_client_not_found` | Missing client gives 404 | DELETE ID 9999 | The lookup stops raising 404 | Good |

# Jobs and calendar

Both files are strong. One jobs test misses a serious failure: deleting a job could unlink every estimate in the database and it would stay green. Numbers in the last column point to the findings on the Review tab.

## Jobs: test\_jobs.py

28 tests, 44 cases, 9 red today.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_create_job_freezes_composed_address` | The address is stored as fixed text | Creates from an address with line 2, checks the exact string and timestamp | `street_line2` is left out of the address | Good |
| `test_create_job_address_without_line2` | No stray comma without line 2 | Creates from an address without it | The `if addr.street_line2` check goes | Good |
| `test_create_job_default_status_is_new_no_estimates` | The agreed default status | Creates without a status | **Red today:** the default is `New` | Good |
| `test_create_job_with_explicit_status` | A given status is kept | Creates with Scheduled | The status is ignored | Good |
| `test_create_job_rad_renovations` | The second brand is allowed | Creates a Rad Renovations job | The brand is dropped from the list | Good |
| `test_create_job_invalid_job_type` (3) | Only the two brands | Sends an unknown brand, blank and null, expects 422 | `job_type` becomes a plain string | Good |
| `test_create_job_client_not_found` | Missing client gives 404 | Client ID 9999, checks code and message | The client check is removed (400 instead) | Good |
| `test_create_job_with_another_clients_address` | Can’t use another client’s address | Expects 400 and no job row | The `client_id` filter leaves the address lookup | Good |
| `test_create_job_with_missing_address` | Missing address gives 400 | Address ID 9999 | The `addr is None` check goes (500) | Good |
| `test_create_job_missing_required_field` (3) | Client, address, brand required | Drops each in turn, expects 422 | `client_address_id` becomes optional | Good |
| `test_list_jobs_most_recently_modified_first` | Newest-edited first | Creates A, B, then edits A | The sort is dropped | Good |
| `test_get_job` | Fetch one job | Checks the description | The route stops returning the record. With one row in the table, a lost ID filter still passes | Weak (10) |
| `test_get_job_not_found` | Missing job gives 404 | GET ID 9999, checks code and message | The `job is None` check goes | Good |
| `test_update_job_description_and_status` | Edits save | Edits, reads the row, timestamp moves on | `job.description = ...` is deleted | Good |
| `test_update_job_type_cascades_to_linked_estimates` | A brand change reaches the job’s estimates only | One linked and one unlinked estimate, checks both | The `Estimate.job_id` filter is dropped | Good |
| `test_update_job_changes_address_when_given` | A new address is saved | Edits with the second address | The address assignment is deleted | Good |
| `test_update_job_keeps_address_when_not_given` | No address means no change | Edits without one | The `is not None` check goes | Good |
| `test_update_job_with_another_clients_address` | Can’t move to another client’s address | Expects 400 and the old address | The ownership filter is dropped | Good |
| `test_update_job_not_found` | Missing job gives 404 | PUT ID 9999 | The lookup stops raising 404 | Good |
| `test_update_job_without_status_keeps_current_status` | No status means leave it alone | Edits a Scheduled job without a status | **Red today:** it resets to `New` | Good |
| `test_every_listed_status_is_accepted` (8) | All eight statuses save | Sets each in turn | One is misspelled in the new allowed list | Good |
| `test_unknown_status_rejected_on_update` (5) | Unknown statuses are refused | Sends typos, old names and wrong case, expects 422 | **Red today:** any text saves | Good |
| `test_unknown_status_rejected_on_create` (2) | Same on create | Sends `banana` and `New`, expects 422 and no row | **Red today:** any text saves | Good |
| `test_delete_job` | Delete removes the row | Deletes, reads the row | `db.commit()` is removed | Good |
| `test_delete_job_with_invoices_blocked` | Billing records are protected | Seeds an invoice, expects 400 | The invoice guard is removed (500). Counting every job’s invoices still passes | Weak (10) |
| `test_delete_job_unlinks_but_keeps_estimates` | Estimates survive, unlinked | One linked estimate, checks `job_id` is null | The unlink is removed (500). Unlinking every estimate in the database still passes | Weak (10) |
| `test_delete_job_removes_its_finances` | The accounting record goes too | Seeds finances, counts rows | The finances cascade is dropped | Good |
| `test_delete_job_not_found` | Missing job gives 404 | DELETE ID 9999 | The lookup stops raising 404 | Good |

## Calendar: test\_calendar.py

17 tests, 22 cases, 7 red today.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_create_event` | Every field saves | Creates with two people, checks response and row | `employees` isn’t saved | Good |
| `test_create_event_defaults` | Comments and people are optional | Omits both, expects null and `[]` | `employees` becomes required | Good |
| `test_create_event_validation` (4) | Bad events are refused | Null name, bad date, null end, text ID, expects 422 | `employees` accepts strings | Good |
| `test_list_events_visible_to_employees` | Everyone sees the calendar | An Employee lists 2 events | The list is limited to managers | Good |
| `test_get_event` | Fetch one event | Checks the name | The route stops returning the record. With one row in the table, a lost ID filter still passes | Weak (10) |
| `test_get_event_not_found` | Missing event gives 404 | GET ID 9999 | The `job is None` check goes | Good |
| `test_update_event_name_comments_employees` | Edits save three fields | Edits, reads the row | `job.job_comments = ...` is deleted | Good |
| `test_update_event_can_clear_employees` | Everyone can be unassigned | Edits to `[]` | An empty list is treated as “no change” | Good |
| `test_update_event_moves_dates` | Edits move the dates | Edits both dates, checks the response | **Red today:** dates are ignored on edit | Good |
| `test_update_event_not_found` | Missing event gives 404 | PUT ID 9999 | The `job is None` check goes | Good |
| `test_event_ending_before_start_rejected_on_create` | An event can’t end before it starts | End is a day early, expects 400 or 422 and nothing saved | **Red today:** no date check | Good |
| `test_event_ending_before_start_rejected_on_edit` | Same on edit | End is a minute early, checks only the code | **Red today:** no date check | Good |
| `test_event_with_same_start_and_end_allowed` | Start equal to end is fine | Same timestamp, expects 200 | The new check uses `<=` instead of `<` | Good |
| `test_event_rejects_non_assignable_employees` (3) | Only active staff can be assigned | Unknown ID, inactive user, the Owner | **Red today:** any ID is stored | Good |
| `test_event_edit_rejects_unknown_employee` | Same on edit, old list kept | Edits to `[9999]`, reads the row | **Red today:** any ID is stored | Good |
| `test_delete_event` | Delete removes the row | Deletes, reads the row | `db.commit()` is removed | Good |
| `test_delete_event_not_found` | Missing event gives 404 | DELETE ID 9999 | The `job is None` check goes | Good |

# Estimates: test\_estimates.py

71 tests, 85 cases, 19 red today. The status-lifecycle group is the best-designed part of the suite: some tests force the fix, others stop it going too far. Numbers in the last column point to the findings on the Review tab.

## Creating

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_create_estimate_for_job` | An estimate takes its address and brand from the job | Creates on a Rad Renovations job while sending the other brand, checks every field | `linked_job.job_type` stops winning | Good |
| `test_create_estimate_from_client_address` | Without a job, uses the client’s address | Address with line 2, checks the exact text | `street_line2` is dropped | Good |
| `test_create_estimate_money_without_tax` | Totals without tax | $250 subtotal, $0 tax, $250 total | Quantity is ignored in the sum | Good |
| `test_create_estimate_money_with_tax` | Drafts use the live rate | 6% gives $15 and $265; tax name still empty | The rate isn’t divided by 100 | Good |
| `test_create_estimate_with_zero_percent_tax` | 0% is valid | 0% location gives $250 | 0% is treated as an error | Good |
| `test_create_estimate_with_no_items` | Empty drafts are allowed | No items gives $0 | Empty drafts are refused | Good |
| `test_create_estimate_adds_new_line_items_to_catalog_once` | New names join the catalog once | Pre-seeds one, creates twice, checks exact rows | The existing-name check is removed (500) | Good |
| `test_each_estimate_gets_a_unique_public_token` | Links are unique | Creates two, compares tokens | The token is a constant (500) | Good |
| `test_create_estimate_needs_job_or_address` | One of the two is required | Sends both null, checks 400 and message | The final `raise` is removed | Good |
| `test_create_estimate_client_not_found` | Missing client gives 404 | Client ID 9999 | Both client checks go (500). Removing only the first still gives 404, because the address lookup repeats it | Good |
| `test_create_estimate_job_not_found` | Missing job gives 404 | Job ID 9999 | The `job is None` check goes (500) | Good |
| `test_create_estimate_with_another_clients_address` | Can’t use another client’s address | Expects 400 and no row | The `addr is None` check goes (500) | Good |
| `test_create_estimate_tax_location_not_found` | Unknown tax location gives 400 | Tax ID 9999, expects no row | The `location is None` check goes (500) | Good |
| `test_create_estimate_validation` (4) | Bad types are refused | Bad brand, fractional quantity, text price, no name | `quantity` becomes a float | Good |

## Listing, viewing and editing

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_list_estimates_most_recently_modified_first` | Newest-edited first | Creates A, B, then archives A | The sort is dropped | Good |
| `test_get_estimate` | Fetch one estimate | Compares the ID | The route stops returning the record. With one row in the table, a lost ID filter still passes | Weak (10) |
| `test_get_estimate_not_found` | Missing estimate gives 404 | GET ID 9999 | The `estimate is None` check goes | Good |
| `test_update_draft_replaces_items_and_recomputes` | Editing replaces lines and totals | New item at 10% tax gives $330; old rows gone | `estimate.items.clear()` is removed. Not saving the new client, address or tax location still passes | Weak (11) |
| `test_update_awaiting_changes_estimate_allowed` | Revisions are allowed | Sets Awaiting Changes, edits | That status is dropped from the check | Good |
| `test_update_locked_estimate_rejected` (2) | Sent and approved are locked | Edits each, expects 400 and the old title | The status check is removed | Good |
| `test_update_job_type_cascades_to_job_and_sibling_estimates` | A brand change reaches the job and its estimates | Two on a job, one off it, checks all | The sibling loop is removed | Good |
| `test_update_estimate_not_found` | Missing estimate gives 404 | PUT ID 9999 | The lookup stops raising 404 | Good |
| `test_update_estimate_tax_location_not_found` | Unknown tax location on edit gives 400 | Tax ID 9999 | **Red today:** 500 from the foreign key | Good |
| `test_update_estimate_to_missing_client_gives_404` | Missing client on edit gives 404 | Client ID 9999 with an address | The client check leaves the address lookup | Good |
| `test_update_job_estimate_to_missing_client_gives_404` | Same when a job is set | Client ID 9999 on a job estimate | **Red today:** 500, never checked | Good |

## Deleting

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_delete_draft_needs_no_password` | Drafts delete freely, with their lines | Empty body, checks estimate and item rows are gone | Drafts start asking for a password | Good |
| `test_delete_sent_estimate_with_correct_password` | The right password deletes | Approved estimate, right password | The password check is inverted | Good |
| `test_delete_sent_estimate_wrong_password` | A wrong password is refused | Expects 403 and the estimate still there | The password check is skipped | Good |
| `test_delete_sent_estimate_without_password_gives_403` | A missing password is refused cleanly | Empty body on a sent estimate | **Red today:** bcrypt gets None (500) | Good |
| `test_delete_estimate_not_found` | Missing estimate gives 404 | POST delete on ID 9999 | The lookup stops raising 404 | Weak (9) |

## Sending

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_send_estimate` | The whole send: status, number, tax, PDF, email | Sends, then checks response, row, file header and email | The status assignment is removed. Covers about 12 things, so the first failure hides the rest | Weak (13) |
| `test_send_numbers_estimates_in_sequence` | Numbers count up | Sends two, expects 001 and 002 | The `+ 1` is dropped. Dropping the sort still passes: only a third send needs it | Weak (10) |
| `test_send_numbering_ignores_previous_years` | Numbering restarts yearly | Seeds last year’s 057, sends, expects 001 | The year filter is dropped | Good |
| `test_send_uses_live_tax_rate_at_send_time` | The rate at send applies | 6% becomes 8% after drafting; expects $270 | Send stops recalculating | Good |
| `test_send_after_tax_location_deleted_drops_tax` | A deleted location means no tax | Deletes it, sends, expects $250 | Send stops recalculating | Good |
| `test_resend_after_changes_keeps_number` | A revised estimate keeps its number | Sends, sets Awaiting Changes, sends again | The `is None` check on the number goes | Good |
| `test_send_with_email_failure_still_sends` | An email outage doesn’t block sending | The fake email fails | A failed email raises an error | Good |
| `test_send_reports_email_status` (2) | The response says sent or failed | The fake email succeeds, then fails | **Red today:** the field isn’t in `EstimateRead` | Good |
| `test_resend_reports_email_status` (2) | Same for resend | Same | **Red today:** same cause | Good |
| `test_send_without_items_rejected` | Empty estimates can’t go out | Expects 400, Draft and no email | The item-count check goes | Good |
| `test_send_to_client_without_email_rejected` | No email address means no send | Expects 400, Draft, no number used | The email check goes | Good |
| `test_send_wrong_status_rejected` (2) | Can’t send twice | Sent and Approved, expects 400 | The status check goes | Good |
| `test_send_estimate_not_found` | Missing estimate gives 404 | POST send on ID 9999 | The lookup stops raising 404 | Weak (9) |

## Resending, archiving and PDF download

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_resend_email` | Resend emails the same client | Sends, resends, compares number, address and subject | The recipient changes. A wrong link, or resend changing the status, still passes | Weak (11) |
| `test_resend_email_goes_to_updated_client_address` | Resend uses the current email | Fixes the address between sends | The old address is reused | Good |
| `test_resend_draft_rejected` | Drafts can’t be resent | Expects 400, message and no email | The Draft check goes (500) | Good |
| `test_resend_client_without_email_rejected` | No address means 400 | Clears the email after sending | The email check goes | Good |
| `test_resend_estimate_not_found` | Missing estimate gives 404 | POST on ID 9999 | The lookup stops raising 404 | Weak (9) |
| `test_toggle_archive_both_ways` | Archive flips on and off | Toggles twice, checks row and response | The toggle always sets True | Good |
| `test_toggle_archive_not_found` | Missing estimate gives 404 | POST on ID 9999 | The lookup stops raising 404 | Weak (9) |
| `test_pdf_download_after_send` | The Owner can download the PDF | Checks type, `%PDF` header and filename | `pdf_path` isn’t saved | Good |
| `test_pdf_for_draft_is_404` | Drafts have no PDF | GET before sending | The path check goes (500) | Weak (9) |
| `test_pdf_missing_on_disk_is_404` | A lost file gives a clean 404 | Deletes the file, then GETs | The `os.path.exists` check goes | Weak (9) |
| `test_pdf_estimate_not_found` | Missing estimate gives 404 | GET ID 9999’s PDF | The lookup stops raising 404 | Weak (9) |

## Linking to a job

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_link_estimate_to_job` | Links and saves the corrected address | Links to a job, checks both fields | `estimate.address = address` is deleted | Good |
| `test_link_already_linked_estimate_rejected` | Can’t silently re-link | Links a linked estimate, expects 400 | The already-linked check goes | Good |
| `test_link_estimate_not_found` | Missing estimate gives 404 | POST on ID 9999 | The lookup stops raising 404 | Weak (9) |
| `test_link_to_missing_job_gives_404` | Missing job gives 404 | Job ID 9999 | **Red today:** 500 from the foreign key | Weak (9) |
| `test_link_to_other_clients_job_gives_400` | Can’t link across clients | Expects 400 and still unlinked | **Red today:** the link is allowed | Good |

## Job status driven by estimates

Tests marked “guards the fix” pass today only because the feature doesn’t exist yet. They earn their place once it does.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_drafting_estimate_moves_new_job_to_estimate_drafted` | Drafting advances a new job | Creates on a New job | **Red today:** the code looks for the old name `No Estimates` | Good |
| `test_sending_estimate_moves_job_to_estimate_sent` | Sending advances the job | Creates, then sends | **Red today:** send never touches the job | Good |
| `test_estimates_never_move_a_later_job_backwards` (5) | Status only moves forward | Drafts and sends on each later status | The fix skips the “later status” check. Guards the fix | Good |
| `test_drafting_another_estimate_does_not_undo_estimate_sent` | A second draft doesn’t pull it back | Drafts on an Estimate Sent job | The fix always sets Drafted. Guards the fix | Good |
| `test_editing_estimate_onto_a_job_moves_it_to_estimate_drafted` | Editing onto a job advances it | Edits to add `job_id` | **Red today:** same old name | Good |
| `test_linking_draft_estimate_moves_job_to_estimate_drafted` | Linking a draft advances the job | Links a Draft | **Red today:** linking never touches the job | Good |
| `test_linking_sent_estimate_moves_job_to_estimate_sent` (3) | Linking a sent one advances further | Links each sent status | **Red today:** same cause | Good |
| `test_linking_never_moves_a_later_job_backwards` | Linking only moves forward | Links to an In Progress job | The fix skips the check. Guards the fix | Good |
| `test_deleting_last_estimate_reverts_job_to_new` (2) | Losing the last estimate reverts the job | Deletes the only estimate | **Red today:** delete never touches the job | Good |
| `test_deleting_one_of_two_estimates_keeps_job_status` | One remaining estimate keeps the status | Deletes one of two | The fix ignores the other estimate. Guards the fix | Good |
| `test_deleting_last_estimate_of_scheduled_job_keeps_status` | No revert once Scheduled | Deletes the only estimate | The fix reverts every status. Guards the fix | Good |
| `test_moving_last_estimate_off_job_reverts_job_to_new` | Moving the last one away reverts too | Edits `job_id` to null | **Red today:** edit never touches the old job | Good |

# Customer estimate page and payments

The payment tests are the strongest file for the risk they cover: real signature checks, exact cents, replay and tampering. The customer page tests are good except for the PDF comparison and the leak check. Numbers in the last column point to the findings on the Review tab.

## Customer estimate page: test\_customer\_estimate.py

23 tests, 27 cases, 2 red today.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_public_view_shows_customer_fields_only` | The customer sees their estimate and nothing internal | Checks shown fields, then that 8 named fields are absent | `client_id` is added to the page. A leak under any other name still passes | Bad (6) |
| `test_first_view_stamps_and_notifies_once` | Only the first open counts | Opens twice, compares the timestamp, expects one exact notification | The `first_viewed_at is None` check goes | Good |
| `test_public_view_unknown_token` | A bad link gives 404 | Unknown token, checks code and message | The `estimate is None` check goes (500) | Good |
| `test_public_view_archived_estimate_is_hidden` | Archiving takes the link offline | Archives, opens, expects 404 and no notification | The `is_archived` check goes | Weak (9) |
| `test_public_view_of_draft_is_404` | Drafts can’t be opened | Opens a draft’s token, expects 404 and no stamp | **Red today:** drafts are viewable | Weak (9) |
| `test_approve_estimate` | Approval saves and notifies | Padded signature, checks response, row, date, exact message | `signature.strip()` is removed | Good |
| `test_approve_regenerates_pdf_with_approval` | The PDF is rebuilt on approval | Compares raw PDF bytes before and after | **Red today:** never rebuilt. Rebuilding it without the approval passed 2 of 5 runs | Bad (1) |
| `test_approve_requires_signature` (2) | A signature is required | Blank and spaces, expects 400 and status unchanged | The blank check goes | Good |
| `test_approve_only_when_awaiting_response` (2) | Can’t approve twice or mid-revision | Sets each status, expects 400 and message | The status check goes | Good |
| `test_approve_draft_rejected` | A draft can’t be signed | Expects 400 or 404 and still Draft | The status check goes | Good |
| `test_approve_archived_is_404` | Archived links can’t be approved | Archives, approves | The `is_archived` check goes | Weak (9) |
| `test_approve_unknown_token` | A bad link gives 404 | Unknown token | The `estimate is None` check goes | Weak (9) |
| `test_approve_missing_body` | A signature field is required | Sends `{}`, expects 422 | `signature` becomes optional | Good |
| `test_request_changes` | A change request saves and notifies | Padded message, checks status, text, exact notification | The status assignment is removed | Good |
| `test_request_changes_then_owner_edits_and_resends` | The full revision loop works | Request, edit, resend, approve, checking each step | Editing in Awaiting Changes is blocked. Broad on purpose; keep it | Good |
| `test_request_changes_requires_message` (2) | A message is required | Blank and spaces, expects 400 | The blank check goes | Good |
| `test_request_changes_only_when_awaiting_response` (2) | Only while awaiting a response | Sets each status, expects 400 | The status check goes | Good |
| `test_request_changes_unknown_token` | A bad link gives 404 | Unknown token | The `estimate is None` check goes | Weak (9) |
| `test_public_pdf` | The customer can download the PDF | Checks type and `%PDF` header | `pdf_path` isn’t saved | Good |
| `test_public_pdf_draft_is_404` | Drafts have no PDF | GETs a draft’s PDF | The path check goes (500) | Weak (9) |
| `test_public_pdf_archived_is_404` | Archived PDFs are offline | Archives, then GETs | The `is_archived` check goes | Weak (9) |
| `test_public_pdf_missing_file_is_404` | A lost file gives a clean 404 | Deletes the file, then GETs | The `os.path.exists` check goes | Weak (9) |
| `test_public_pdf_unknown_token` | A bad link gives 404 | Unknown token | The `estimate is None` check goes | Weak (9) |

## Payments: test\_payments.py

25 tests, 32 cases, 2 red today.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_pay_link_redirects_to_stripe_checkout` | The customer is sent to Stripe for the right amount | Opens the link, checks every argument sent to Stripe: 26500 cents, name, IDs, URLs | `* 100` is dropped from the amount | Good |
| `test_pay_link_uses_job_brand` | Checkout shows the job’s brand | A Rad Renovations invoice | The brand is hard-coded | Good |
| `test_pay_link_makes_a_fresh_session_each_time` | Old links never go stale | Opens twice, expects 2 sessions | Sessions are cached | Good |
| `test_pay_link_does_not_mark_invoice_paid` | Clicking isn’t paying | Opens the link, invoice stays Sent | The route marks it Paid | Good |
| `test_pay_link_rounds_to_cents` (4) | Dollars convert to whole cents | Sets the total directly, checks the cents | `round()` is removed. No exact half-cent is tried, which is where the real bug is | Good |
| `test_pay_link_zero_total_rejected` (3) | No $0 or negative checkout | Totals 0, 0.004 and -5, expects 400 and no Stripe call | The `<= 0` check goes | Good |
| `test_pay_link_unknown_token` | A bad link never reaches Stripe | Unknown token, expects 404 and no call | The `invoice is None` check goes | Weak (9) |
| `test_pay_link_draft_rejected` | Drafts can’t be paid | Draft token, checks 400 and message | The Draft check goes | Good |
| `test_pay_link_already_paid_redirects_to_friendly_page` | No second charge | Marks paid, opens, checks the redirect | The Paid check goes | Good |
| `test_pay_link_void_invoice_rejected` | Voided invoices can’t be paid | Voids, opens the link | **Red today:** checks `VOID`, stores `Void` | Good |
| `test_pay_link_when_stripe_not_configured` | No key gives a clean 503 | Runs without the fake | The `STRIPE_ENABLED` check goes | Good |
| `test_pay_link_when_stripe_errors` | A Stripe outage gives 502 | The fake raises an error | The `except` is removed (500) | Good |
| `test_is_stripe_configured_reflects_config` | A helper returns a flag | Flips the flag, reads it back | The helper ignores the flag. Nothing calls this helper | Bad (7) |
| `test_webhook_marks_invoice_paid` | A signed payment event marks it Paid | Posts a signed event, checks invoice, job and notification | The `mark_invoice_paid` call is removed | Good |
| `test_webhook_duplicate_delivery_is_idempotent` | A repeat event changes nothing | Posts twice in a row, compares date and count | Both status checks go. Two at the same moment do notify twice | Good |
| `test_webhook_ignores_unpaid_sessions` | Unpaid sessions don’t count | `payment_status` is unpaid | The `== "paid"` check goes | Good |
| `test_webhook_ignores_other_event_types` | Other events do nothing | A `payment_intent.created` event | The event-type check goes | Good |
| `test_webhook_ignores_sessions_without_invoice_id` (2) | Unrelated sessions are ignored | Metadata without the ID | The `if invoice_id_str` check goes (500) | Good |
| `test_webhook_ignores_invoices_that_are_not_sent` (2) | Draft and Void stay as they are | Sets each status, posts the event | The `!= "Sent"` check goes (400) | Good |
| `test_webhook_unknown_invoice_is_acknowledged` | Unknown invoices get a 200 | Invoice ID 9999 | **Red today:** returns 404, so Stripe retries | Good |
| `test_webhook_bad_signature_rejected` | Forged events are refused | Signs with the wrong secret | Signature checking is skipped | Good |
| `test_webhook_missing_signature_rejected` | Unsigned events are refused | No signature header | Signature checking is skipped | Good |
| `test_webhook_tampered_body_rejected` | An event can’t be redirected | Swaps the invoice ID after signing | Signature checking is skipped | Good |
| `test_webhook_replayed_old_event_rejected` | Old events can’t be replayed | Timestamp an hour old | The time tolerance is turned off | Good |
| `test_webhook_when_secret_not_configured` | No secret means refuse everything | Blanks the secret, expects 503 | The empty-secret check goes | Good |

# Billing: test\_billing.py

55 tests, 67 cases, 13 red today. Rules about which status allows what are well covered. What the customer’s PDF says is not. Numbers in the last column point to the findings on the Review tab.

## Creating, viewing and editing

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_create_invoice` | A new invoice starts right | Creates, checks status, empty dates, token, totals, line totals | Quantity is ignored in the total. Losing the disclaimer still passes | Good |
| `test_create_invoice_due_in_days` | “Due in N days” saves | 15 days, checks both fields | `due_days` isn’t saved | Good |
| `test_create_invoice_defaults_due_on_completion` | The default due term | Leaves `due_type` out | The default changes | Good |
| `test_create_invoice_with_tax` | Drafts use the live rate | 6% gives $15 and $265; tax name still empty | The rate isn’t divided by 100 | Good |
| `test_create_invoice_adds_items_to_catalog_once` | New names join the catalog once | Creates twice, checks names | The existing-name check goes (500) | Good |
| `test_create_invoice_with_no_items` | Empty drafts are allowed | No items gives $0 | Empty drafts are refused | Good |
| `test_create_invoice_job_not_found` | Missing job gives 404 | Job ID 9999, checks code and message | The job check goes (500) | Good |
| `test_create_invoice_tax_location_not_found` | Unknown tax location gives 400 | Tax ID 9999, expects no row | The `location is None` check goes | Good |
| `test_create_invoice_validation` (3) | Bad types are refused | Bad `due_type`, text days, fractional quantity | `due_type` becomes a plain string | Good |
| `test_list_invoices_most_recently_modified_first` | Newest-edited first | Creates A, B, then sends A | The sort is dropped | Good |
| `test_get_invoice` | Fetch one invoice | Compares the ID | The route stops returning the record. With one row in the table, a lost ID filter still passes | Weak (10) |
| `test_get_invoice_not_found` | Missing invoice gives 404 | GET ID 9999, checks code and message | The `invoice is None` check goes | Good |
| `test_update_draft_invoice` | Editing replaces lines, terms and tax | New item at 10% gives $330; old rows gone | `invoice.items.clear()` is removed. Not saving the tax location still passes, because it isn’t checked | Weak (11) |
| `test_update_invoice_can_move_to_another_job` | Drafts can change job | Edits `job_id` | `invoice.job_id = ...` is deleted | Good |
| `test_update_locked_invoice_rejected` (3) | Sent, Paid and Void are locked | Edits each, expects 400 and the old title | The status check goes | Good |
| `test_update_invoice_not_found` | Missing invoice gives 404 | PUT ID 9999 | The lookup stops raising 404 | Good |
| `test_update_invoice_to_missing_job_gives_404` | Missing job on edit gives 404 | Job ID 9999 | **Red today:** 500, never checked | Good |
| `test_update_invoice_tax_location_not_found` | Unknown tax location on edit gives 400 | Tax ID 9999 | **Red today:** 500 from the foreign key | Good |

## Deleting

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_delete_draft_invoice` | Drafts delete with their lines | Deletes, checks both rows are gone | `db.delete(invoice)` is removed | Good |
| `test_delete_non_draft_invoice_rejected` (3) | Sent, Paid and Void are kept | Expects 400 and the row still there | **Red today:** the guard is commented out | Good |
| `test_delete_invoice_not_found` | Missing invoice gives 404 | DELETE ID 9999 | The lookup stops raising 404 | Good |

## Sending and resending

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_send_invoice` | The whole send: number, tax, PDF, email, attachment | Sends, then checks response, row, file and email | The attachment isn’t passed. Covers about 12 things, so the first failure hides the rest | Weak (13) |
| `test_send_invoice_email_failure_reported` | A failed email is reported, not fatal | The fake email fails | `email_status` is always sent | Good |
| `test_send_numbers_invoices_in_sequence` | Numbers count up | Sends two, expects 001 and 002 | The `+ 1` is dropped. Dropping the sort still passes | Weak (10) |
| `test_send_numbering_ignores_previous_years` | Numbering restarts yearly | Seeds last year’s 044, sends, expects 001 | The year filter is dropped | Good |
| `test_send_uses_live_tax_rate` | The rate at send applies | 6% becomes 8%; expects $270 | Send stops recalculating | Good |
| `test_send_after_tax_location_deleted_drops_tax` | A deleted location means no tax | Deletes it, sends, expects $250 | Send stops recalculating | Good |
| `test_send_without_items_rejected` | Empty invoices can’t go out | Expects 400, Draft, no email | The item-count check goes | Good |
| `test_send_client_without_email_rejected` | No email address means no send | Expects 400, Draft, no number used | The email check goes | Good |
| `test_send_non_draft_rejected` (3) | Can’t send twice | Sets each status, expects 400 | The status check goes | Good |
| `test_send_invoice_not_found` | Missing invoice gives 404 | POST send on ID 9999 | The lookup stops raising 404. Deleting the route still passes | Weak (9) |
| `test_resend_invoice_email` | Resend emails the client with the PDF | Sends, resends, checks address and attachment | **Red today:** `db` isn’t passed. Once fixed, a blank subject still passes | Weak (11) |
| `test_resend_invoice_email_failure_reported` | A failed resend is reported | The fake email fails | **Red today:** same bug | Good |
| `test_resend_draft_invoice_rejected` | Drafts can’t be resent | Expects 400 | **Red today:** same bug | Good |
| `test_resend_client_without_email_rejected` | No address means 400 | Clears the email after sending | **Red today:** same bug | Good |
| `test_resend_invoice_not_found` | Missing invoice gives 404 | POST on ID 9999 | **Red today:** same bug | Weak (9) |

## Marking paid, and the job’s Paid status

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_mark_paid` | Marking paid saves the date and rebuilds the PDF | Checks status and date, then compares raw PDF bytes | `date_paid` isn’t set. A PDF rebuilt without the PAID stamp still passes | Bad (1) |
| `test_mark_paid_notifies_owner` | The Owner is told | Expects one notification with name and number | The `notify_invoice_paid` call is removed | Good |
| `test_mark_paid_notification_wording` | The exact wording | Compares the whole sentence | **Red today:** says “Jane Doe’s paid” | Good |
| `test_job_becomes_paid_when_all_invoices_paid` | The job is Paid only after the last invoice | Two invoices: pays one, then both | `all` becomes `any`. Counting other jobs’ invoices still passes | Weak (10) |
| `test_draft_invoice_keeps_job_from_becoming_paid` | An unsent draft counts as unpaid | Pays the only sent one while a draft exists | Drafts are ignored | Good |
| `test_paid_plus_void_makes_job_paid` | Void invoices don’t count | Voids one, pays the other | **Red today:** Void counts as unpaid | Good |
| `test_voiding_last_unpaid_invoice_makes_job_paid` | Voiding can complete a job | Pays one, voids the other | **Red today:** voiding never updates the job | Good |
| `test_job_with_only_void_invoices_is_not_paid` | Nothing paid means not Paid | Voids the only invoice | The fix treats “nothing left” as Paid. Guards the fix | Good |
| `test_mark_paid_wrong_status_rejected` (3) | Only Sent can be paid | Sets each status, expects 400 and message | The status check goes | Good |
| `test_mark_paid_not_found` | Missing invoice gives 404 | POST on ID 9999 | The lookup stops raising 404. Deleting the route still passes | Weak (9) |

## Voiding, PDF download and first view

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_void_invoice` | Voiding changes status and PDF, nothing else | Checks status, date, job, notifications, then raw PDF bytes | The status assignment is removed. With no VOID stamp it passed 5 of 6 runs | Bad (1) |
| `test_void_wrong_status_rejected` (3) | Only Sent can be voided | Sets each status, expects 400 and message | The status check goes | Good |
| `test_void_not_found` | Missing invoice gives 404 | POST on ID 9999 | The lookup stops raising 404. Deleting the route still passes | Weak (9) |
| `test_invoice_pdf_download` | The Owner can download the PDF | Checks type, header and filename | `pdf_path` isn’t saved | Good |
| `test_invoice_pdf_for_draft_is_404` | Drafts have no PDF | GET before sending | The path check goes (500) | Weak (9) |
| `test_invoice_pdf_missing_on_disk_is_404` | A lost file gives a clean 404 | Deletes the file, then GETs | The `os.path.exists` check goes | Weak (9) |
| `test_invoice_pdf_not_found` | Missing invoice gives 404 | GET ID 9999’s PDF | The lookup stops raising 404 | Weak (9) |
| `test_mark_invoice_first_view_stamps_and_notifies_once` | A first-view hook runs once | Calls the service twice, checks stamp and message | The `is None` check goes. No route calls this function | Bad (7) |
| `test_mark_invoice_first_view_not_found` | The hook raises 404 | Calls it with ID 9999 | The lookup stops raising 404. No route calls this function | Bad (7) |

# Timesheets, accounting and notifications

These are three of the best files in the suite: exact numbers, real rows and good edge cases. What they lack is any test of two requests arriving together. Numbers in the last column point to the findings on the Review tab.

## Timesheets: test\_timesheets.py

32 tests, 39 cases.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_clock_in` | A new shift starts right | Clocks in, checks user, times, break, date | `break_time` starts above 0 | Good |
| `test_clock_in_notifies_owner` | The Owner is told | Expects one exact notification | The `notify_clock_in` call is removed | Good |
| `test_manager_can_clock_in` | Managers clock in | Expects 200 | The Owner rule is widened to managers | Good |
| `test_owner_cannot_clock_in` | Owners don’t | Expects 403, message and no shift | The Owner rule is removed | Good |
| `test_cannot_clock_in_twice` | One open shift each | Clocks in twice in a row, expects 400 and one row | The open-shift check goes. Two at the same moment both succeed | Good |
| `test_two_employees_can_be_clocked_in_at_once` | Shifts are per person | Two people clock in | The `user_id` filter is dropped | Good |
| `test_break_start_and_end_adds_minutes` | A break’s minutes are counted | Moves the start back 15 min, ends it | The addition to `break_time` is removed | Good |
| `test_multiple_breaks_accumulate` | Breaks add up | 10 min and 20 min give 30 | Each break overwrites the last | Good |
| `test_new_break_clears_previous_break_end` | A second break starts clean | Break, end, break | `break_end = None` is removed | Good |
| `test_break_start_when_not_clocked_in` | Can’t break without a shift | Expects 400 and message | The `shift is None` check goes (500) | Good |
| `test_break_start_twice` | One break at a time | Starts twice, expects 400 | The on-a-break check goes | Good |
| `test_break_end_when_not_clocked_in` | Can’t end without a shift | Expects 400 and message | The `shift is None` check goes | Good |
| `test_break_end_without_break` | Can’t end what never began | Expects 400 and message | The not-on-a-break check goes (500) | Good |
| `test_break_end_twice` | Can’t end twice | Ends twice, expects 400 | `break_end is not None` is dropped | Good |
| `test_clock_out_computes_payable_minutes` | Pay is time worked minus breaks | 480 min with a 30 min break gives 450 | The minus becomes a plus | Good |
| `test_clock_out_while_on_break_rejected` | The break must end first | Expects 400 and the shift still open | The on-a-break check goes | Good |
| `test_clock_out_when_not_clocked_in` | Can’t clock out without a shift | Expects 400 and message | The `shift is None` check goes | Good |
| `test_can_clock_in_again_after_clock_out` | Two shifts in a day | In, out, in; expects 2 rows | The open-shift lookup ignores `clock_out` | Good |
| `test_one_employees_actions_do_not_touch_anothers_shift` | You only close your own shift | Two in, one out | The `user_id` filter is dropped | Good |
| `test_my_timesheets_only_mine_newest_first` | My shifts, newest first | Seeds mine and a manager’s, checks ID order | The user filter or the sort is dropped | Good |
| `test_current_shift` | The clock widget’s state | Null, open, then null | The open-shift lookup ignores `clock_out` | Good |
| `test_edit_completed_shift` | A manager’s edit recalculates pay and date | New times, 30 min break, gives 480 | `shift.date = ...` is deleted | Good |
| `test_edit_open_shift_rejected` | Live shifts can’t be edited | Expects 400 and message | The open-shift check goes | Good |
| `test_edit_validation_leaves_shift_unchanged` (4) | Bad edits save nothing | Four bad edits, checks message and row | `<=` becomes `<` in the time check | Good |
| `test_edit_break_equal_to_shift_gives_zero_payable` | The boundary is allowed | 60 min shift, 60 min break | `payable < 0` becomes `<= 0` | Good |
| `test_edit_shift_not_found` | Missing shift gives 404 | PUT ID 9999 | The `shift is None` check goes | Good |
| `test_delete_shift_with_password` | The Owner’s password deletes | Deletes, reads the row | `db.delete(shift)` is removed | Good |
| `test_delete_shift_wrong_password` | A wrong password doesn’t | Expects 403 and the row still there | The password check is skipped | Good |
| `test_delete_open_shift_allowed` | A bogus clock-in can be removed | Deletes an open shift, checks only the code | Open shifts are refused | Good |
| `test_delete_shift_not_found` | Missing shift gives 404 | POST delete on ID 9999 | The `shift is None` check goes | Weak (9) |
| `test_delete_shift_requires_password` | The password field is required | Empty body, expects 422 | `password` becomes optional | Good |
| `test_minutes_between_rounds_down` (5) | Part-minutes are dropped | Calls the private helper with five durations | The helper rounds up. Renaming the helper also breaks it | Weak (12) |

## Accounting: test\_accounting.py

20 tests, 23 cases.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_create_finances_computes_totals` | Materials, labor and profit | $500 in, $50 materials, $150 labor gives $300; checks each labor line | An explicit rate is ignored | Good |
| `test_create_finances_with_nothing_spent` | No costs | $120 in gives $120 profit | Empty lists crash | Good |
| `test_negative_profit_is_allowed` | Losses are recorded | $10 in, $100 out gives -$90 | Profit is held at 0 | Good |
| `test_create_finances_job_not_found` | Missing job gives 404 | Job ID 9999, checks code and message | The `job is None` check goes (500) | Good |
| `test_create_finances_twice_for_same_job_rejected` | One record per job | Second create gives 400 and message | The existing-record check goes (500) | Good |
| `test_create_finances_unknown_employee` | Unknown worker gives 400 | User ID 9999, checks the message | The `user is None` check goes | Good |
| `test_create_finances_employee_without_pay_rate` | No rate anywhere is an error | Employee with no rate, checks the message | The `pay_rate is None` check goes (500) | Good |
| `test_explicit_rate_works_for_employee_without_pay_rate` | A typed rate is enough | 2 h at $15 gives $30 | The explicit rate is ignored | Good |
| `test_create_finances_validation` (4) | Bad types are refused | Null and text money, text cost, no user ID | Material costs accept text | Good |
| `test_list_finances_most_recently_modified_first` | Newest-edited first | Creates 2, edits the first | The sort is dropped | Good |
| `test_get_finances_by_job` | Fetch by job ID | Checks the money in | The route returns the wrong field. With one row, a dropped job filter still passes | Weak (10) |
| `test_get_finances_not_found` | No record gives 404 | A job with no finances | The `finances is None` check goes | Good |
| `test_update_finances_recomputes` | Edits recalculate everything | $1000, $200 and 10 h gives $600 | `finances.job_profit = ...` is deleted. Not saving the new materials list still passes, because only the total is checked | Weak (11) |
| `test_update_keeps_frozen_rate_when_sent_back` | A raise doesn’t rewrite history | Raises pay to $99, sends the old rate back | The current pay rate always wins | Good |
| `test_update_without_rate_freezes_current_pay_rate` | A new line takes today’s rate | Raises to $30, sends no rate | A blank rate is refused | Good |
| `test_update_finances_not_found` | No record gives 404 | PUT on a job with none | The `finances is None` check goes | Good |
| `test_update_finances_unknown_employee` | Unknown worker gives 400 on edit | User ID 9999 | The `user is None` check goes | Good |
| `test_finances_keep_name_after_employee_is_deleted` | History survives a deleted employee | Deletes the user, re-reads the record | The name is no longer stored on the line | Good |
| `test_delete_finances` | Delete removes the row | Deletes, reads the row | `db.commit()` is removed | Good |
| `test_delete_finances_not_found` | No record gives 404 | DELETE on a job with none | The `finances is None` check goes | Good |

## Notifications: test\_notifications.py

14 tests, 16 cases.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_owner_sees_everything_newest_first` | The Owner sees all, newest first | Seeds 3 at different times, checks order | The sort is dropped | Good |
| `test_staff_only_see_broadcasts` (2) | Staff see only broadcasts | One of each type, lists as staff | The audience filter is dropped | Good |
| `test_mark_read_is_per_user` | Reading is personal | The Employee reads it; still unread for the Owner | The `user_id` filter is dropped from the list | Good |
| `test_mark_read_twice_creates_one_receipt` | Re-reading is harmless | Reads twice, counts receipts | The already-read check goes (500) | Good |
| `test_staff_cannot_mark_owner_only_notification` | Staff can’t probe Owner items | Expects 404 and no receipt | `_user_can_see` always returns True | Good |
| `test_mark_unknown_notification` | Missing item gives 404 | ID 9999, checks code and message | The `notification is None` check goes | Good |
| `test_owner_mark_all_read` | Mark-all covers everything | 2 items give 2 receipts | The commit is removed | Good |
| `test_staff_mark_all_read_only_touches_visible` | Staff mark only broadcasts | One of each gives 1 receipt | The audience filter is dropped, giving 2 receipts. Marking only the hidden item still passes: it counts receipts, not which ones | Weak (11) |
| `test_mark_all_read_is_idempotent_and_skips_already_read` | No duplicates | Reads one, then marks all twice | `- already_read` is dropped (500). Skipping items that *someone else* read still passes | Weak (10) |
| `test_mark_all_read_with_nothing_to_do` | An empty list is fine | Marks all with none | The route fails on an empty list | Good |
| `test_owner_message_broadcasts_to_everyone` | Broadcasts reach staff | Posts a padded message, lists as an Employee | The audience becomes owner | Good |
| `test_owner_message_cannot_be_blank` (2) | No empty broadcasts | Blank and spaces, expects 400 and no row | The blank check goes | Good |
| `test_owner_message_requires_field` | The field is required | Empty body, expects 422 | `message` becomes optional | Good |
| `test_deleting_notification_removes_read_receipts` | Receipts go with their notification | Deletes a row directly, counts receipts | The foreign key loses its cascade. No app code deletes notifications | Bad (7) |

# Catalog, tax, PDFs, email and migrations

The PDF file is the weakest in the suite: an invoice showing the wrong total, or no PAID stamp, passes every test in it. The rest is sound. Numbers in the last column point to the findings on the Review tab.

## Catalog: test\_catalog.py

24 tests, 24 cases.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_create_item` | An item saves | Checks response and row | The description isn’t saved | Good |
| `test_create_item_without_description` | Description is optional | Name only | `description` becomes required | Good |
| `test_create_item_duplicate_name` | Names are unique | Creates twice, expects 400 and message | The duplicate check goes (500) | Good |
| `test_create_item_requires_name` | Name is required | Description only, expects 422 | `name` becomes optional | Good |
| `test_list_items` | Lists all | Creates 2, compares names | The list returns one row | Good |
| `test_get_item_and_not_found` | Fetch one, and 404 | Existing ID, then 9999 | The `item is None` check goes | Good |
| `test_update_item` | Edits save | Edits, reads the row | `item.description = ...` is deleted | Good |
| `test_update_item_keeping_own_name` | Your own name isn’t a duplicate | Edits only the description | `Item.id != item_id` is dropped | Good |
| `test_update_item_to_taken_name` | Can’t take another’s name | Renames B to A, expects 400 | The duplicate check goes (500) | Good |
| `test_update_item_not_found` | Missing item gives 404 | PUT ID 9999 | The lookup stops raising 404 | Good |
| `test_delete_item` | Delete removes the row | Deletes, reads the row | `db.commit()` is removed | Good |
| `test_delete_item_not_found` | Missing item gives 404 | DELETE ID 9999 | The lookup stops raising 404 | Good |
| `test_deleting_catalog_item_keeps_existing_estimate_lines` | Estimates keep their own copy | Deletes the catalog entry, re-reads the estimate | Lines are linked to the catalog with a cascade | Good |
| `test_create_material` | A material saves | Reads the row | The name isn’t saved | Good |
| `test_create_material_duplicate_name` | Names are unique | Creates twice, expects 400 and message | The duplicate check goes (500) | Good |
| `test_create_material_requires_name` | Name is required | Empty body, expects 422 | `name` becomes optional | Good |
| `test_list_materials` | Lists all | Creates 2, compares names | The list returns one row | Good |
| `test_get_material_and_not_found` | Fetch one, and 404 | Existing ID, then 9999 | The `material is None` check goes | Good |
| `test_update_material` | Edits save | Edits, reads the row | `material.name = ...` is deleted | Good |
| `test_update_material_keeping_own_name` | Your own name isn’t a duplicate | Saves unchanged | The self-exclusion is dropped | Good |
| `test_update_material_to_taken_name` | Can’t take another’s name | Renames, expects 400 | The duplicate check goes (500) | Good |
| `test_update_material_not_found` | Missing material gives 404 | PUT ID 9999 | The lookup stops raising 404 | Good |
| `test_delete_material` | Delete removes the row | Deletes, reads the row | `db.commit()` is removed | Good |
| `test_delete_material_not_found` | Missing material gives 404 | DELETE ID 9999 | The lookup stops raising 404 | Good |

## Tax locations: test\_tax\_locations.py

16 tests, 18 cases.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_create_tax_location` | Name and rate save | Compares the whole response and the row | The rate isn’t saved | Good |
| `test_zero_percent_allowed` | 0% is valid | Creates 0% | `ge=0` becomes `gt=0` | Good |
| `test_negative_percent_rejected` | No negative rates | Creates -1%, expects 422 | `ge=0` is dropped | Good |
| `test_create_tax_location_validation` (3) | Name and rate required | Missing name, missing rate, text rate | `percentage` gets a default | Good |
| `test_duplicate_name_rejected` | Names are unique | Creates twice, expects 400 and message | The duplicate check goes (500) | Good |
| `test_list_tax_locations` | Lists all | Seeds 2, compares names | The list returns one row | Good |
| `test_get_tax_location_and_not_found` | Fetch one, and 404 | Existing ID (code only), then 9999 | The `location is None` check goes | Good |
| `test_update_tax_location` | Edits save | Edits, reads the row | `location.percentage = ...` is deleted | Good |
| `test_update_tax_location_keeping_own_name` | Your own name isn’t a duplicate | Edits only the rate | The self-exclusion is dropped | Good |
| `test_update_tax_location_to_taken_name` | Can’t take another’s name | Renames, expects 400 | The duplicate check goes (500) | Good |
| `test_update_tax_location_negative_rejected` | No negative rates on edit | -0.5%, expects 422 | `ge=0` is dropped | Good |
| `test_update_tax_location_not_found` | Missing location gives 404 | PUT ID 9999 | The lookup stops raising 404 | Good |
| `test_delete_tax_location` | Delete removes the row | Deletes, reads the row | `db.commit()` is removed | Good |
| `test_delete_tax_location_in_use_unlinks_estimates` | Estimates survive a deleted location | Deletes one in use, reads the estimate | The foreign key loses `SET NULL` (500) | Good |
| `test_delete_tax_location_not_found` | Missing location gives 404 | DELETE ID 9999 | The lookup stops raising 404 | Good |
| `test_format_tax_label` | A label helper | Compares one string | The format changes. Nothing calls this helper | Bad (7) |

## PDFs: test\_pdfs.py

15 tests, 21 cases, 2 red today.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_build_filename_is_safe` (4) | Client names can’t escape the folder | Calls a private helper, compares exact names | `/` and `.` are allowed through. Also breaks on a harmless change such as single underscores | Weak (12) |
| `test_invoice_context_due_on_completion` | Values handed to the template | Checks 8 dictionary keys | The date format changes. Renaming a key also breaks it | Weak (12) |
| `test_invoice_context_due_in_days` | Due date math | Mar 2 + 15 days gives Mar 17 | `due_days` is ignored | Weak (12) |
| `test_invoice_context_days_without_issue_date_falls_back` | No issue date doesn’t crash | Expects On Completion | The `date_issued` check goes (crash) | Weak (12) |
| `test_invoice_watermark` (4) | The watermark value per status | Checks one dictionary key | Paid and Void swap. It doesn’t show that the stamp is drawn | Weak (12) |
| `test_invoice_paid_date_shown` | The paid date is formatted | Checks one dictionary key | The paid date isn’t passed on | Weak (12) |
| `test_invoice_template_renders_key_values` | The invoice HTML has the key facts | Looks for 7 pieces of text | The client name goes missing. Removing the PAID stamp, or printing the wrong total, still passes | Bad (2) |
| `test_estimate_context_basics` | Values handed to the template | Checks 6 dictionary keys | The estimate number isn’t passed. It passes today beside the `sent_data` typo | Weak (12) |
| `test_estimate_context_approved` | Approval values | Checks 3 dictionary keys | The Approved check goes | Weak (12) |
| `test_estimate_pdf_shows_sent_date` | The Sent date is printed | Renders, looks for the date | **Red today:** the key is `sent_data` | Good |
| `test_estimate_template_renders_approval` | The approval block is printed | Looks for 5 pieces of text | The signed date goes missing. Removing the stamp or the signature still passes | Bad (2) |
| `test_generate_invoice_pdf_writes_real_pdf` | A real file is written | Checks the exact path and `%PDF` | Rendering crashes. The exact filename also blocks one valid fix | Weak (12) |
| `test_generate_estimate_pdf_writes_real_pdf` | A real file is written | Checks the folder and `%PDF` | Rendering crashes | Good |
| `test_regenerating_overwrites_same_file` | No pile-up of old copies | Generates twice, counts files | A timestamp is added to filenames | Good |
| `test_estimate_and_invoice_pdfs_do_not_collide` | The two never overwrite each other | Same client and number, compares paths | **Red today:** same filename | Good |

## Email: test\_email.py

10 tests, 13 cases.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_send_email_when_not_configured` | No key means no attempt | Expects failure and no HTTP call | The `EMAIL_ENABLED` check goes | Good |
| `test_send_email_builds_resend_request` | The request Resend receives | Compares address, body, key and timeout | The sender address changes | Good |
| `test_send_email_with_attachment` | PDFs are encoded with a name | Compares the attachment | Base64 encoding is dropped | Good |
| `test_attachment_needs_both_bytes_and_name` | No nameless attachments | Bytes only, expects none | `and` becomes `or` | Good |
| `test_send_email_reports_resend_errors` (4) | Resend errors are reported | Fake 400, 401, 422, 500 | Every response counts as success | Good |
| `test_send_email_survives_network_errors` | An outage doesn’t crash the send | The fake raises an error | The `except` is removed | Good |
| `test_estimate_email_contents` | The estimate email’s text and link | Looks for name, brand, number, link | The link’s path changes. A dead “View Estimate” button still passes | Bad (5) |
| `test_estimate_email_without_number` | Never “#None” | Builds with no number | The `if estimate_number` check goes (crash) | Good |
| `test_invoice_email_contents` | The invoice email’s text and pay link | Looks for name, brand, number, link | The button’s link changes; it appears only once here | Good |
| `test_invoice_email_without_number` | Never “#None” | Builds with no number | The `if invoice_number` check goes | Good |

## App and migrations: test\_app\_and\_migrations.py

7 tests, 7 cases, 2 red today.

| Test | What it tests | How | Goes red if | Verdict |
| --- | --- | --- | --- | --- |
| `test_health_route` | The health check answers | GET / | The response changes | Good |
| `test_cors_allows_configured_frontend` | Our frontend may call the API | Preflight from localhost:5173 | `allow_credentials` is turned off | Good |
| `test_cors_trims_spaces_in_origin_list` | A space in the setting is harmless | Preflight from the second origin | `.strip()` is removed | Good |
| `test_cors_rejects_unknown_origin` | Other sites may not | Preflight from evil.example | Origins become `*` | Good |
| `test_models_match_migrated_schema` | Nobody changed a model without a migration | Compares the migrated database with the models | **Red today:** `invoices.public_token` index differs | Good |
| `test_migrations_downgrade_and_upgrade_cleanly` | Every migration rolls back | Up, down, up on an empty scratch database | **Red today:** two downgrades pass `None` as a constraint name | Good |
| `test_single_migration_head` | One line of migration history | Counts Alembic heads | Its own check never gets to run. With two heads, the suite’s database setup errors first, for every test | Bad (7) |
