#!/bin/sh
# Runs every test, one process per group (each has its own Chrome and data dir).
cd "$(dirname "$0")/../.." || exit 1
PY=${PYTHON:-.venv/bin/python}; T=autofill.tests.test_engine.EngineTests; OUT=$(mktemp -d); pids=""
# A fresh data folder each, so nothing can reach your real one.
go() { name=$1; shift; mkdir "$OUT/home-$name"; AUTOFILL_HOME="$OUT/home-$name" "$PY" -W ignore::ResourceWarning -m unittest "$@" >"$OUT/$name" 2>&1 & pids="$pids $!"; }
go fill $T.test_fills_form_and_leaves_the_right_things_alone $T.test_closed_posting
go link $T.test_follows_apply_link_but_not_apply_buttons $T.test_no_ai_policy_means_no_drafts
go edit $T.test_edit_updates_live_form_and_is_remembered $T.test_reconnects_after_every_window_was_closed
go guard $T.test_you_can_submit_after_the_bot_is_done $T.test_guard_blocks_submit_while_filling $T.test_tabs_survive_an_app_restart
go workday $T.test_workday_steps_to_review_and_stops $T.test_resume_is_not_uploaded_again_when_the_box_is_renamed
go pages $T.test_goes_through_every_page_and_stops_before_sending
go upload $T.test_workday_waits_for_the_resume_upload
go resume $T.test_workday_resume_is_attached_once
go chrome autofill.tests.test_own_chrome.Settings
go reader autofill.tests.test_reader
go offline test_bot autofill.tests.test_pay $( [ -f autofill/tests/test_server.py ] && echo autofill.tests.test_server )
rc=0; for p in $pids; do wait "$p" || rc=1; done
for f in "$OUT"/*; do [ -d "$f" ] && continue; echo "== $(basename "$f")"; grep -vE ' (INFO|WARNING) ' "$f" | tail -${LINES_EACH:-25}; done
rm -r "$OUT"; exit $rc
