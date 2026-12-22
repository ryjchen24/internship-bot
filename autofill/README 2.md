# Autofill dashboard

A private page on your Mac that fills in internship applications for you to
review. It never submits: every application waits for you to press the
employer's own Submit button.

## Start it

Double-click `autofill/start.command` (the first run takes a minute to set up).
Keep that window open; closing it stops the dashboard. Then go to
http://localhost:8765, open **Profile**, upload your resume, press **Fill blanks
from resume**, and check the rest. Work eligibility matters most, because those
questions stay blank until you set it.

Needs Google Chrome and Claude Code signed in (`claude`). To have it start with
your Mac, add `start.command` in System Settings → General → Login Items.

## Use it

1. Press **Review & autofill** on a Discord alert. The job lands in your queue.
   You can also add roles from **Browse**, or paste any job link there.
2. **Yes** (or `Y`) starts filling in the background. **No** (or `N`) removes it.
3. When it's done you get a Mac notification. The review page lists what needs
   you, what was written or worked out for you, and what came from your profile.
   Edit anything and press **Put in form**.
4. **Open filled form** brings up the actual application. Read it and submit,
   then press **I submitted it**.

Greenhouse, Ashby, Lever and Workday have dedicated support. Other sites get a
best-effort fill of the first page.

**Workday:** each company has a separate Workday account. The first time, sign in
or create the account in the tab that opens, let Chrome save the password, and
filling carries on by itself. It stops at the Review page.

## What it leaves for you

- Anything not covered by your profile, resume or remembered answers
- Social security numbers, bank details, passwords and similar: always
- "I certify" and terms boxes, unless you turn that on in Profile
- Salary, criminal history, relatives at the company, and similar questions,
  until you answer once with **Remember** ticked
- Any answer that would claim a citizenship or visa status you haven't entered
- Cover letters and essays when the company says not to use AI
- CAPTCHAs

## Privacy

Your profile, resume, queue and sign-ins live in `~/.internship-autofill`, never
in this repo, which is public. The dashboard only answers to this Mac. Your
resume and profile are sent to Claude to answer questions, and to the employer's
site when a form is filled. Some sites save a draft or read your resume as soon
as it is attached, before you submit.

Answers come from Claude Haiku 5.5 through your Claude Code login, at well under
a cent of usage per application. Set `AUTOFILL_MODEL` to use another model.

## From your phone (optional, not tested)

`localhost` links only work on the Mac itself. With [Tailscale](https://tailscale.com)
on both devices:

1. Run `tailscale serve --bg 8765` on the Mac and note the `https://…ts.net` name.
2. Start the dashboard with `AUTOFILL_HOSTS=<that name> autofill/start.command`.
3. Add a repository **secret** `AUTOFILL_URL` with the full `https://…` address.

Don't use `tailscale funnel`, which makes it public. The filled form itself stays
in Chrome on the Mac, so you can review and edit from your phone but submit there.

## Tests

`autofill/tests/run.sh` runs everything against a pretend job site.
