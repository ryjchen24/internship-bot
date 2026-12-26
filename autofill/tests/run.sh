#!/bin/sh
# Runs every test, one process per group (each has its own Chrome and data dir).
cd "$(dirname "$0")/../.." || exit 1
PY=${PYTHON:-.venv/bin/python}; T=autofill.tests.test_engine.EngineTests; OUT=$(mktemp -d); pids=""
# A fresh data folder each, so nothing can reach your real one.
export AUTOFILL_FAKE_KEYCHAIN=1  # and nothing can reach your saved passwords
go() { name=$1; shift; mkdir "$OUT/home-$name"; AUTOFILL_HOME="$OUT/home-$name" "$PY" -W ignore::ResourceWarning -m unittest "$@" >"$OUT/$name" 2>&1 & pids="$pids $!"; }
go fill $T.test_fills_form_and_leaves_the_right_things_alone $T.test_closed_posting
go link $T.test_follows_apply_link_but_not_apply_buttons $T.test_no_ai_policy_means_no_drafts
go edit $T.test_edit_updates_live_form_and_is_remembered $T.test_reconnects_after_every_window_was_closed
go guard $T.test_you_can_submit_after_the_bot_is_done $T.test_guard_blocks_submit_while_filling $T.test_tabs_survive_an_app_restart
go workday $T.test_workday_steps_to_review_and_stops $T.test_resume_is_not_uploaded_again_when_the_box_is_renamed
go pages $T.test_goes_through_every_page_and_stops_before_sending
go upload $T.test_workday_waits_for_the_resume_upload
go resume $T.test_workday_resume_is_attached_once
A=autofill.tests.test_accounts.AccountTests
go popup $A.test_google_popup
go google $A.test_google_in_the_same_tab $A.test_google_is_left_alone_when_it_wants_more
go create $A.test_makes_a_workday_account_then_signs_in_next_time $A.test_password_chrome_saved
go confirm $A.test_confirms_the_email_with_a_code $A.test_confirms_the_email_with_a_link
go asks $A.test_existing_account_asks_once_and_carries_on $A.test_robot_check_is_left_to_you $A.test_saved_password_gets_in
go fixes $A.test_puts_right_what_the_site_refuses $A.test_answering_the_last_question_carries_on
go methods $A.test_page_that_asks_for_the_resume_first $A.test_reads_the_text_around_a_question
go ranked $A.test_ranked_choices_hints_and_a_pdf_viewer $A.test_blank_choices_are_not_choices
go select2 $A.test_ibm_style_dropdowns
go other $A.test_school_that_is_not_listed
go logic autofill.tests.test_accounts.Offline autofill.tests.test_accounts.Inference
go chrome autofill.tests.test_own_chrome.Settings
go reader autofill.tests.test_reader
go offline test_bot autofill.tests.test_pay $( [ -f autofill/tests/test_server.py ] && echo autofill.tests.test_server )
rc=0; for p in $pids; do wait "$p" || rc=1; done
for f in "$OUT"/*; do [ -d "$f" ] && continue; echo "== $(basename "$f")"; grep -vE ' (INFO|WARNING) ' "$f" | tail -${LINES_EACH:-25}; done
rm -r "$OUT"; exit $rc
