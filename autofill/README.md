# Autofill dashboard

A private page on your Mac that fills in internship applications for you to
review. It never submits: every application waits for you to press the
employer's own Submit button.

## Start it

Double-click `autofill/install.command` once. From then on
http://localhost:8765 is always there while you're logged in to your Mac: it
starts at login and restarts itself if it stops. You don't need a Terminal window.

Open **Profile**, upload your resume, press **Fill blanks from resume**, and check
the rest. Work eligibility matters most, because those questions stay blank until
you set it.

- **After changing the code**, run `autofill/install.command` again.
- **To turn it off**, run `autofill/install.command --uninstall`. Your data stays.
- **If something goes wrong**, look in `~/.internship-autofill/app.log`.

Needs Google Chrome and Claude Code signed in (`claude`).

## Use your own Chrome

By default forms open in a separate Chrome window. To have them open as new tabs
in the Chrome you already use, signed in as you:

1. In the Chrome window for the account you want, install the
   [Playwright Extension](https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm).
2. Click its icon and copy the token.
3. Paste it under **Profile > Browser** and press **Connect**.

If that account has a window open, forms open there as ordinary tabs; if not, one
opens. If the autofill app restarts while a form is waiting, it can't find that tab
again: finish the form there yourself, or press **Fill again**. While a form is waiting for you, Chrome
shows a bar saying the extension is debugging the browser. Leave it: it goes away
once you've applied or closed the form's tab.

The site can only control tabs it opened, but through the extension it could read
that account's cookies. Treat the token like a password. It is kept in
`~/.internship-autofill/own-chrome.json`, which only your Mac user can read. **Use a
separate window instead** on the same page deletes it.

## Use it

**Alerts** is the Discord channel's list: the same internships in the same order,
newest at the top, with new ones appearing within about 5 minutes of Discord.
(Discord itself puts the newest at the bottom.) The bot reads the list back from
the channel after every check, so the two can't drift apart.
The list shows today, yesterday and the day before. Older alerts are hidden, but
all of them are kept in `alerts.jsonl`.
**All**, **Today** or **Starred** picks which alerts you see. **Sent** or **Posted** sorts them
by when they reached Discord or by when the job was posted, and **Today** goes by whichever is on. A job with no time next
to it only came with a date.
**Salary** is read from the posting's text, so it's **N/A** when the posting doesn't say.
Pay listed only for graduate students is left out when there's undergraduate pay too.
Click one to read it, then **Fill it in** or **Save**. You can also paste any job link into the search box, or press
**Review & autofill** on a Discord alert. That only shows the job: nothing is
kept until you press **Fill it in** or **Save**.

**Saved** holds the jobs you've saved but not started. Press **Fill it in** to move one
to the queue.

**Queue** holds only what you're working on. When a form is filled in you get a
Mac notification, and the job shows what needs you, what was written or worked out
for you, and what came from your profile. Edit anything and press **Put in form**.
**Open filled form** brings up the real application for you to read and submit.
**Remove** (or stopping a fill) deletes the job from the queue; you have a few
seconds to undo.

**Applied** is a table of what you've submitted: company, position, date applied,
location and application status. Change the status there when you hear back. Jobs move there by themselves when the
site confirms your application. If one doesn't, press **I submitted it**.

Keys: arrows move through the list, `F` fills in, `S` saves, `O` opens the filled
form, `R` removes, `/` searches.

**Descriptions** are shown for postings on any site, and are read in the background
before you click, so they open at once. Job systems with public data (Greenhouse,
Ashby, Lever, Workday, SmartRecruiters, Workable, Oracle, BambooHR, Eightfold) are asked
directly. Any other page is read as is, or in a hidden Chrome that has none of your
sign-ins if it needs scripts to show anything. A few sites (Tesla, for one) turn
automatic readers away; those say so, and **Open posting** still works. If a site
is down, it's tried again later.

For filling in forms, Greenhouse, Ashby, Lever and Workday have dedicated support.
Other sites get a best-effort fill.

**Forms with several pages:** it fills each page and presses Next, Continue or Save
and Continue for you. It stops when a required question needs you, at a page that can
send the application, and at the final summary. If it stops partway, fix what it names
and press **Keep filling**.

**Sign-ins:** when a site wants an account, it gets in by itself. It tries, once each: the
password it made for that site before, one Chrome has filled in, "Continue with Google",
then a new account with its own random password. If the site emails a code or link to
confirm the account, it searches your Gmail for that one message and uses it. Passwords
are kept in your Mac's Keychain (search for "Internship autofill"). Switch any of this off
under **Sign-ins** in Profile.

It asks you only for a robot check, a code sent to your phone, Google asking for your
password, or an account you made yourself whose password it doesn't have. Do that one
thing in the open tab and filling carries on by itself.

**Workday:** each company has a separate account, handled as above. It stops at the Review
page. Your resume is attached once: Workday carries over the one it reads at the start, so
no second copy is added.

**Questions your profile doesn't cover** are worked out. Some follow from your details (a
sophomore is enrolled and holds no clearance). The rest are answered from who you are and
what your resume shows, never making you sound better than it does. Guesses are listed
under **Check these** with the reason. If a site refuses an answer, it's reworded and tried
again.

**"How did you hear about us?"** is answered with the company's careers page, or else a
job board, "Other", LinkedIn, or any other neutral choice. It never picks a referral,
school, club or event.

**College start and end dates** come straight from Profile, as a month name, number or
year, whichever the form wants. Dates for jobs are filled separately from your resume.

**Family at the company, conflicts, other offers or deadlines, and referrals** get a No.
Change those under **Background** and **Preferences** in Profile.

**Talent communities** get a No, even if the site has already picked Yes. Change that
under **Preferences** in Profile.

**"Highest level of education"** uses your answer in Profile, which counts the degree
you're working on. If a form offers "in progress", it picks that. Questions about a
degree you've *finished* use the separate answer below it.

## What it leaves for you

- Facts nobody could work out, such as a test score or an ID number
- Your date of birth, unless you add it in Profile
- Social security numbers, bank details, passwords and similar: always
- "I certify" and terms boxes, unless you turn that on in Profile
- Salary, criminal history, drug tests, and similar questions, until you answer
  them once under **Background** or **Preferences** in Profile
- Race, gender, disability and veteran status, unless set in Profile. If one is
  required, it picks "decline to answer"
- Statements that you didn't use AI, and signatures unless you turn those on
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
2. Run `AUTOFILL_HOSTS=<that name> autofill/install.command`.
3. Add a repository **secret** `AUTOFILL_URL` with the full `https://…` address.

Don't use `tailscale funnel`, which makes it public. The filled form itself stays
in Chrome on the Mac, so you can review and edit from your phone but submit there.

## Tests

`autofill/tests/run.sh` runs everything against a pretend job site.
