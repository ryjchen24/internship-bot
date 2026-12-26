'use strict';
const $ = s => document.querySelector(s);
const main = $('#main');
let tab = 'alerts', picked = null;   // picked: the row open on the right
let jobs = [], missing = [], down = false;
let feed = { v: '', roles: [], synced: 0 };
let words = '', show = 'all', byPosted = localStorage.sort === 'posted', limit = 120;
let drawn = '', listed = '';
let linked = null;  // the job a Discord link opened, not saved until you say so
const dirty = new Set(), previews = new Map();
let seen = +(localStorage.seen || 0);  // newest alert you had seen when you last left

// Everything is built with textContent, so page text can never become markup.
function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k in el && k !== 'list') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  el.append(...kids.flat(2).filter(x => x !== null && x !== undefined && x !== false && x !== ''));
  return el;
}
async function api(path, body) {
  const opt = body === undefined ? {} : body instanceof FormData
    ? { method: 'POST', headers: { 'X-Autofill': '1' }, body }
    : { method: 'POST', headers: { 'X-Autofill': '1', 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  const r = await fetch(path, opt), text = await r.text();
  let data;
  try { data = JSON.parse(text); } catch { data = { error: text }; }
  if (!r.ok) throw new Error(data.error || 'That didn\u2019t work');
  return data;
}
let toastTimer;
function toast(msg, label, fn) {
  const t = $('#toast');
  t.replaceChildren(msg, ...(label ? [h('button', { className: 'link', onclick: () => { t.hidden = true; fn(); } }, label)] : []));
  t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, label ? 8000 : 3500);
}
const attempt = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message); } };

// ------------------------------------------------------------- small pieces
const ago = t => {
  const s = Date.now() / 1000 - t;
  return s < 90 ? 'just now' : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 86400 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`.replace(/^1 days/, '1 day');
};
const clock = t => new Date(t * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
const daysOld = t => Math.round((new Date().setHours(0, 0, 0, 0) - new Date(t * 1000).setHours(0, 0, 0, 0)) / 864e5);
function day(t, weekday = 'long') {
  const d = new Date(t * 1000), days = daysOld(t);
  return days === 0 ? 'Today' : days === 1 ? 'Yesterday' : d.toLocaleDateString([], { weekday, month: 'short', day: 'numeric' });
}
const LABEL = { opened: 'Saved', queued: 'Waiting', filling: 'Filling in', login: 'Sign in', needs_you: 'Needs you', ready: 'Ready', error: 'Problem', submitted: 'Applied' };
const jobFor = id => jobs.find(j => j.id === id || j.link === id);

function prose(text) {
  const box = h('div', { className: 'desc' });
  let ul = null;
  for (const line of text.split('\n').map(s => s.trim())) {
    if (!line) continue;
    if (/^[\u2022\u00b7*-]\s/.test(line)) { ul ||= box.appendChild(h('ul')); ul.append(h('li', {}, line.slice(2))); continue; }
    ul = null;
    box.append(h(line.length < 64 && !/[.!?,;]$/.test(line) ? 'h4' : 'p', {}, line));
  }
  return box;
}
function row(o, id, extra) {
  const job = jobFor(o.id);
  return h('button', { className: 'row', 'aria-current': id === picked ? 'true' : null, onclick: () => pick(id) },
    h('div', {},
      h('div', { className: 'co' + (extra.isNew ? ' new' : '') }, o.company, o.star && h('span', { className: 'star', title: 'Starred in Discord' }, ' \u2605')),
      h('div', { className: 'ti' }, o.title),
      h('div', { className: 'lo' }, extra.sub || (o.locations || []).join(' / '))),
    h('div', { className: 'end' }, extra.time, job && extra.tag !== false && h('span', { className: 'tag ' + job.status }, LABEL[job.status])));
}

// ------------------------------------------------------------------ alerts
const keyOf = r => `${r.id}.${r.at}`;
// The list stops after this many days. Older alerts stay in alerts.jsonl, and
// anything in Queue or Applied stays there however old it is.
const MAX_DAYS = 2;
const recent = () => feed.roles.filter(r => daysOld(r.at) <= MAX_DAYS);
// Midnight UTC means the source gave a date and no time. Read as a time, it
// would land on the evening before in the US.
const dateOnly = r => r.posted % 86400 === 0;
function postedAt(r) {
  const d = new Date(r.posted * 1000);
  return !r.posted ? r.at : Math.min(r.at, dateOnly(r) ? new Date(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()) / 1000 : r.posted);
}
const timeOf = r => byPosted ? postedAt(r) : r.at;
// Any website can make one of these links, so trust the alert over the link.
const linkedRole = () => linked && picked === linked.id ? feed.roles.find(r => r.id === linked.id) || linked : null;
function readLink(hash) {
  const [, id, about] = hash.match(/^#new\/(\w+)\?(.*)$/) || [], q = new URLSearchParams(about), url = q.get('u') || '';
  if (!id || !/^https?:\/\//i.test(url) || !URL.canParse(url)) return null;
  return { id, url, company: q.get('c') || new URL(url).host, title: q.get('t') || 'Internship', locations: [] };
}
function hits() {
  const ws = words.toLowerCase().split(/\s+/).filter(Boolean);
  const found = recent().filter(r => (show === 'all' || (show === 'today' ? daysOld(timeOf(r)) === 0 : r.star)) &&
    (!ws.length || (t => ws.every(w => t.includes(w)))([r.company, r.title, ...r.locations].join(' ').toLowerCase())));
  return byPosted ? found.sort((a, b) => postedAt(b) - postedAt(a)) : found;  // ties stay in Discord's order
}
const isLink = () => /^https?:\/\/\S+$/i.test(words.trim());

function drawAlerts() {
  const find = h('input', { type: 'search', id: 'find', placeholder: 'Search, or paste a job link', 'aria-label': 'Search alerts or paste a job link', value: words,
    oninput: () => { words = find.value; limit = 120; listAlerts(true); } });
  const chip = (label, title, on, fn) => h('button', { className: 'chip', title, 'aria-pressed': String(on), onclick: () => { fn(); limit = 120; picked = null; drawAlerts(); } }, label);
  const sort = posted => () => { byPosted = posted; localStorage.sort = posted ? 'posted' : 'sent'; };
  main.replaceChildren(h('div', { className: 'split' + (picked ? ' open' : '') },
    h('div', { className: 'left' },
      h('div', { className: 'tools' }, find, h('div', { className: 'switches' },
        h('div', { className: 'switch', role: 'group', 'aria-label': 'Show' },
          chip('All', 'Every alert', show === 'all', () => { show = 'all'; }),
          chip('Today', `Only alerts ${byPosted ? 'posted' : 'sent'} today`, show === 'today', () => { show = 'today'; }),
          chip('Starred', 'Only starred alerts', show === 'starred', () => { show = 'starred'; })),
        h('div', { className: 'switch', role: 'group', 'aria-label': 'Sort by' },
          chip('Sent', 'Sort by when it was sent to Discord', !byPosted, sort(false)),
          chip('Posted', 'Sort by when the job was posted', byPosted, sort(true))))),
      h('div', { className: 'list' })),
    h('div', { className: 'detail' })));
  drawn = ''; listed = '';
  $('.list').addEventListener('scroll', e => { const l = e.target; if (l.scrollTop + l.clientHeight > l.scrollHeight - 600 && limit < hits().length) { limit += 120; listAlerts(true); } });
  firstAlert();
  listAlerts(true);
  detail(true).catch(() => {});
}
function firstAlert() {
  if (!picked && innerWidth > 860 && hits().length) { picked = keyOf(hits()[0]); $('.split').classList.add('open'); }
}
function listAlerts(force) {
  const box = $('.list');
  if (!box) return;
  const stamp = [new Date().toDateString(), show, byPosted, words, limit, picked, feed.v, jobs.map(j => j.id + j.status)].join();
  if (!force && stamp === listed) return;
  listed = stamp;
  const top = box.scrollTop, found = hits(), out = [];
  if (isLink()) {
    box.replaceChildren(h('div', { className: 'empty' }, h('button', { className: 'btn main', onclick: attempt(async () => {
      const r = await api('/api/add', { url: words.trim() }); words = ''; location.hash = (jobFor(r.id) || { status: 'opened' }).status === 'opened' ? 'saved/' + r.id : 'queue/' + r.id;
    }) }, 'Save this link')));
    return;
  }
  const counts = {};
  for (const r of found) counts[day(timeOf(r))] = (counts[day(timeOf(r))] || 0) + 1;
  let last = '';
  for (const r of found.slice(0, limit)) {
    if (day(timeOf(r)) !== last) { last = day(timeOf(r)); out.push(h('h2', {}, last, h('span', {}, counts[last]))); }
    out.push(row(r, keyOf(r), { time: byPosted && dateOnly(r) ? '' : clock(timeOf(r)), isNew: seen && r.at > seen }));
  }
  const span = show === 'today' ? 'today' : 'the last 2 days';
  if (found.length && found.length <= limit) out.push(h('p', { className: 'empty' }, `That\u2019s everything from ${span}.`));
  if (!found.length) out.push(h('p', { className: 'empty' }, words ? `Nothing from ${span} matches that.` : feed.roles.length ? (show === 'today' ? 'Nothing new today yet.' : 'Nothing new in the last 2 days.') : 'Loading alerts\u2026'));
  box.replaceChildren(...out);
  box.scrollTop = top;
}
async function loadFeed() {
  const d = await api('/api/alerts?v=' + feed.v);
  const first = !feed.roles.length;
  if (d.roles) feed = d; else feed.synced = d.synced;
  if (first && !seen && feed.roles.length) { seen = feed.roles[0].at; localStorage.seen = seen; }
  const fresh = recent().filter(r => r.at > seen).length;
  $('#n-alerts').textContent = fresh || ''; $('#n-alerts').className = 'hot';
  $('#sync').textContent = feed.synced ? `Updated ${ago(feed.synced)}` : '';
  if (tab === 'alerts') { if (first) firstAlert(); listAlerts(); if (first) detail(); }
}
// Alerts count as seen once you leave the page, not the moment they load.
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { if (tab === 'alerts' && feed.roles.length) localStorage.seen = feed.roles[0].at; }
  else { seen = +(localStorage.seen || seen); tick(); loadFeed().catch(() => {}); }
});

// --------------------------------------------------------- saved and queue
const GROUPS = [['Needs you', ['needs_you', 'login', 'error']], ['Ready to submit', ['ready']], ['Filling in', ['filling', 'queued']]];
const groups = () => tab === 'saved' ? [['Saved', ['opened']]] : GROUPS;
const isList = () => tab === 'saved' || tab === 'queue';
const ordered = () => groups().flatMap(([, st]) => jobs.filter(j => st.includes(j.status)));
function drawQueue() {
  if (!picked && innerWidth > 860) picked = (ordered()[0] || {}).id || null;
  main.replaceChildren(h('div', { className: 'split' + (picked ? ' open' : '') },
    h('div', { className: 'left' }, h('div', { className: 'list' })), h('div', { className: 'detail' })));
  drawn = ''; listed = '';
  listQueue(); detail(true);
}
function listQueue() {
  const box = $('.list'), stamp = picked + jobs.map(j => j.id + j.status + j.message + j.title).join();
  if (!box || stamp === listed) return;
  listed = stamp;
  const out = groups().flatMap(([name, st]) => {
    const mine = jobs.filter(j => st.includes(j.status));
    return mine.length ? [h('h2', {}, name, h('span', {}, mine.length)), ...mine.map(j => row(j, j.id, { sub: tab === 'queue' && j.message, time: tab === 'saved' && shortDate(j.added), tag: false }))] : [];
  });
  box.replaceChildren(...(out.length ? out : [h('p', { className: 'empty' }, tab === 'saved' ? 'Nothing saved yet. Press Save on an alert to keep it here.' : 'Your queue is empty. Press Fill it in on an alert or a saved job.')]));
}

// ------------------------------------------------------------------ detail
function pick(id) {
  picked = id; dirty.clear();
  $('.split').classList.toggle('open', !!id);
  if (isList()) { history.replaceState(null, '', '#' + tab + (id ? '/' + id : '')); listQueue(); } else listAlerts();
  detail(true).catch(() => {});
}
async function detail(force) {
  const box = $('.detail');
  if (!box) return;
  const role = tab === 'alerts' ? recent().find(r => keyOf(r) === picked) || linkedRole() : null;
  const job = tab === 'alerts' ? role && jobFor(role.id) : jobs.find(j => j.id === picked);
  if (!job && !role) {
    if (picked && !jobs.length && !feed.roles.length) return;
    box.replaceChildren(h('p', { className: 'empty' }, tab === 'alerts' ? 'Pick an internship to read about it. Use the up and down arrow keys to move through the list.' : ''));
    drawn = ''; return;
  }
  const stamp = job ? job.id + job.updated + job.status : 'role' + picked + (role.at || '');
  if (!force && (stamp === drawn || dirty.size)) return;
  const here = picked, top = drawn.slice(0, 12) === stamp.slice(0, 12) ? box.scrollTop : 0;
  if (job) {
    const full = await api('/api/job/' + job.id);
    if (picked !== here) return;
    showJob(box, full);
  } else {
    showRole(box, role, previews.get(role.url));
    if (!previews.has(role.url)) {
      let p;
      try { p = await api('/api/preview?' + new URLSearchParams({ u: role.url, c: role.company, t: role.title })); if (p.description || p.closed) previews.set(role.url, p); } catch { p = { description: '', why: 'busy' }; }
      if (picked !== here || jobFor(role.id)) return;
      showRole(box, role, p);
    }
  }
  drawn = stamp; box.scrollTop = top;
}
const btn = (label, fn, cls, key) => h('button', { className: 'btn' + (cls ? ' ' + cls : ''), 'data-key': key, title: key && `Shortcut: ${key}`, onclick: attempt(fn) }, label);
const back = () => h('p', { className: 'back' }, h('button', { className: 'link', onclick: () => pick(null) }, 'Back to the list'));
const heading = o => h('div', { className: 'head' }, h('p', {}, o.company), h('h2', {}, o.title));
const SITES = { 'greenhouse.io': 'Greenhouse', 'ashbyhq.com': 'Ashby', 'lever.co': 'Lever', 'myworkdayjobs.com': 'Workday', 'myworkdaysite.com': 'Workday' };
const siteName = host => host && (SITES[host.split('.').slice(-2).join('.')] || host.replace(/^www\./, ''));
const facts = (...pairs) => h('dl', { className: 'facts' }, pairs.filter(([, v]) => v).map(([k, v]) => h('div', {}, h('dt', {}, k), h('dd', { title: v }, v))));
const posting = url => h('a', { className: 'btn', href: url, target: '_blank', rel: 'noopener noreferrer' }, 'Open posting');

const noText = why => h('p', { className: 'desc meta' }, why === 'blocked' ? 'This site doesn\u2019t let apps read its postings. Open the posting to read it.'
  : why === 'busy' ? 'This site isn\u2019t answering right now. It will be tried again later, or open the posting to read it.'
    : 'The description couldn\u2019t be found on this page. Open the posting to read it.');

async function take(role, start) {
  const r = await api('/api/add', { url: role.url, company: role.company, title: role.title, start });
  toast(start ? `Filling in ${role.company}. You can keep browsing` : `Saved ${role.company}`);
  await tick(true);
  return r;
}
function showRole(box, role, p) {
  box.replaceChildren(back(),
    heading(role),
    h('div', { className: 'acts' }, btn('Fill it in', () => take(role, true), 'main', 'F'), btn('Save', () => take(role, false), '', 'S'), posting((p && p.url) || role.url)),
    facts(['Location', role.locations.join(' / ')], ['Salary', p ? p.pay || 'N/A' : '\u2026'], ['Sent to Discord', role.at && `${day(role.at, 'short')}, ${clock(role.at)}`], ['Posted', role.posted && (dateOnly(role) ? day(postedAt(role), 'short') : `${day(role.posted, 'short')}, ${clock(role.posted)}`)], ['Apply on', p && siteName(p.host)]),
    role === linked ? h('p', { className: 'status' }, `This link isn\u2019t in your Discord alerts yet. It goes to ${new URL(role.url).host}. Only add it if you opened it from Discord.`) : '',
    p && p.closed && h('p', { className: 'status error' }, 'This posting looks closed.') || '',
    !p ? h('p', { className: 'desc meta' }, 'Loading the posting\u2026') : p.description ? prose(p.description) : p.closed ? '' : noText(p.why));
}
async function act(job, name) { await api(`/api/job/${job.id}/do/${name}`, {}); await tick(true); }
function pickNext(job) {
  if (!isList()) return;
  const l = ordered(), i = l.findIndex(j => j.id === job.id);
  picked = ((l[i + 1] || l[i - 1]) || {}).id || null;
  dirty.clear();
  history.replaceState(null, '', '#' + tab + (picked ? '/' + picked : ''));
}
async function remove(job) {
  pickNext(job);
  await act(job, 'remove');
  toast(`Removed ${job.company}`, 'Undo', attempt(async () => { await act(job, 'undo'); if (isList()) pick(job.id); }));
}
function showJob(box, job) {
  const s = job.status, live = job.tab_open, go = (label, name, cls, key) => btn(label, () => act(job, name), cls, key);
  const show = live && go(s === 'login' ? 'Open sign-in tab' : 'Open filled form', 'show', 'main', 'O');
  const drop = (label = 'Remove') => btn(label, () => remove(job), '', 'R');
  const again = main => go('Fill again', 'refill', main && 'main'), sent = go('I submitted it', 'submitted');
  const acts = {
    opened: [btn('Fill it in', async () => {
      if (tab === 'saved') pickNext(job);
      await act(job, 'yes');
      toast(`Filling in ${job.company}`, 'Open queue', () => { location.hash = 'queue/' + job.id; });
    }, 'main', 'F'), drop(), posting(job.url)],
    queued: [drop('Stop and remove')], filling: [show, drop('Stop and remove')], login: [show, drop('Stop and remove')],
    needs_you: [show, live && go('Keep filling', 'continue'), !live && again(true), sent, drop()],
    ready: [show, !live && again(true), sent, drop()],
    error: [again(true), show, posting(job.url), drop()],
    submitted: [posting(job.url), go('Move back to Saved', 'reopen')],
  }[s];
  box.replaceChildren(back(), heading(job),
    h('div', { className: 'acts' }, acts),
    job.closed ? h('p', { className: 'status error' }, 'This posting looks closed.') : '',
    job.message || s === 'submitted' ? h('p', { className: 'status ' + s }, job.message || `Applied ${job.applied ? ago(job.applied) : ''}`) : '',
    job.fields.length && s !== 'submitted' ? '' : facts(['Location', (job.locations || []).join(' / ')], ['Salary', job.pay || (job.looked_up ? 'N/A' : '\u2026')], ['Apply on', siteName(job.host)]),
    ...(job.fields.length && s !== 'submitted' ? sheet(job).filter(Boolean)
      : [job.description ? prose(job.description) : job.closed ? '' : job.looked_up ? noText(job.why) : h('p', { className: 'desc meta' }, 'Loading the posting\u2026')]));
}

const CHECK = { assumed: 'A best guess from who you are, so make sure it\u2019s right', drafted: 'Drafted for you, so read it before sending', inferred: 'Worked out from your resume', eligibility: 'Work eligibility, so make sure it\u2019s right',
  prefilled: 'The site filled this in by itself, sometimes wrongly', terms: 'Accepted because you turned that on in Profile' };
function sheet(job) {
  const need = [], check = [], fine = [], blank = [];
  for (const f of job.fields) (f.state === 'failed' || (f.required && f.state !== 'filled') ? need : f.state !== 'filled' ? blank : CHECK[f.basis] ? check : fine).push(f);
  const part = (title, why, list, isOpen, needs) => {
    if (!list.length) return null;
    const rows = list.map(f => question(job, f, needs));
    return isOpen ? h('section', { className: 'group' }, h('h3', {}, title), h('p', { className: 'meta' }, why), rows)
      : h('details', { className: 'group' }, h('summary', {}, `${title} (${list.length})`), rows);
  };
  return [part('Needs you', 'Answer here, or in the form itself.', need, true, true), part('Check these', 'Written or worked out for you.', check, true, false),
    part('Filled in', '', fine, false, false), part('Left blank', '', blank, false, false)];
}
function question(job, f, needs) {
  const id = 'q-' + f.uid, answer = f.answer || [];
  let read, input;
  if (f.kind === 'checkboxes') {
    const boxes = f.options.map(o => h('input', { type: 'checkbox', value: o, checked: answer.includes(o) }));
    input = h('div', { className: 'checks', id }, boxes.map((b, i) => h('label', {}, b, ' ', f.options[i])));
    read = () => boxes.filter(b => b.checked).map(b => b.value);
  } else if (f.kind === 'checkbox') {
    const b = h('input', { type: 'checkbox', id, checked: answer[0] === 'Yes' });
    input = h('div', { className: 'checks' }, h('label', {}, b, ' Ticked'));
    read = () => [b.checked ? 'Yes' : ''];
  } else if (f.options && f.options.length && f.options.length < 80) {
    input = h('select', { id }, h('option', { value: '' }, 'Choose\u2026'), f.options.map(o => h('option', { value: o, selected: answer[0] === o }, o)));
    read = () => [input.value];
  } else if (f.kind === 'file' && f.category !== 'cover_letter') {
    input = h('p', { id }, answer[0] || 'Attach this in the form itself');
  } else {
    const long = f.kind === 'textarea' || f.kind === 'file' || (answer[0] || '').length > 90;
    input = long ? h('textarea', { id, value: answer.join('\n'), rows: 3 }) : h('input', { type: 'text', id, value: answer.join('; ') });
    read = () => [input.value];
  }
  const keep = h('input', { type: 'checkbox' });
  const canKeep = read && f.kind !== 'file' && (needs || (f.basis !== 'drafted' && f.kind !== 'textarea'));
  const note = f.note || (f.state === 'filled' && CHECK[f.basis]) || '';
  const save = read && h('button', { className: 'btn', onclick: attempt(async ev => {
    ev.target.disabled = true;
    try {
      const r = await api(`/api/job/${job.id}/field`, { uid: f.uid, values: read(), remember: keep.checked });
      toast(r.ok ? 'Updated in the form' : r.note);
      dirty.delete(f.uid); drawn = '';
      await tick(true);
    } finally { ev.target.disabled = false; }
  }) }, 'Put in form');
  const line = h('div', { className: 'do', hidden: !needs && f.state !== 'failed' }, save, canKeep && h('label', {}, keep, ' Remember for next time'));
  const box = h('div', { className: 'q' + (needs ? ' needs' : '') },
    h('label', { className: 'name', htmlFor: id }, f.label || 'Untitled question', needs && f.required && h('span', { className: 'req' }, ' required')),
    input, note && h('p', { className: 'note' + (f.state === 'failed' ? ' bad' : '') }, note), read && line);
  box.addEventListener('input', e => { if (e.target !== keep) { dirty.add(f.uid); line.hidden = false; } });
  return box;
}

// ----------------------------------------------------------------- applied
const OUTCOMES = ['Submitted', 'Interviewing', 'Offer', 'Rejected'];
const shortDate = t => new Date(t * 1000).toLocaleDateString('en-US', { month: 'numeric', day: 'numeric', year: '2-digit' });
function outcome(j) {
  const now = j.outcome || OUTCOMES[0];
  const box = h('select', { className: now.toLowerCase(), 'aria-label': `Status of ${j.company}`, onchange: async () => {
    try { await api(`/api/job/${j.id}/outcome`, { outcome: box.value }); } catch (e) { toast(e.message); box.value = now; }
    await tick();
  } }, OUTCOMES.map(o => h('option', { value: o, selected: o === now }, o)));
  return box;
}
function drawApplied() {
  const done = jobs.filter(j => j.status === 'submitted').sort((a, b) => (b.applied || b.updated) - (a.applied || a.updated));
  const stamp = 'applied' + JSON.stringify(done.map(j => [j.id, j.company, j.title, j.locations, j.applied, j.outcome]));
  if (stamp === drawn) return;
  drawn = stamp;
  const week = done.filter(j => (j.applied || j.updated) > Date.now() / 1000 - 7 * 86400).length;
  main.replaceChildren(h('div', { className: 'page' }, h('div', {}, h('h2', {}, 'Applied'),
    done.length ? h('div', { className: 'count' }, h('div', {}, h('b', {}, done.length), h('span', {}, 'in total')), h('div', {}, h('b', {}, week), h('span', {}, 'in the last 7 days')))
      : h('p', { className: 'sub' }, 'Applications you submit show up here.'),
    done.length ? h('div', { className: 'sheet' }, h('table', {},
      h('thead', {}, h('tr', {}, ['Company', 'Position', 'Date Applied', 'Location', 'Application Status'].map(t => h('th', { scope: 'col' }, t)), h('td', {}))),
      h('tbody', {}, done.map(j => h('tr', {},
        h('td', {}, h('b', {}, j.company)),
        h('td', {}, h('a', { href: j.url, target: '_blank', rel: 'noopener noreferrer' }, j.title)),
        h('td', {}, shortDate(j.applied || j.updated)),
        h('td', {}, (j.locations || []).join(' / ')),
        h('td', {}, outcome(j)),
        h('td', {}, h('button', { className: 'link', onclick: attempt(() => remove(j)) }, 'Remove'))))))) : '')));
}

// ----------------------------------------------------------------- profile
async function drawProfile() {
  const p = await api('/api/profile');
  if (tab !== 'profile') return;
  const inputs = {}, groups = [...new Set(p.fields.map(f => f.group))], at = ($('.page') || {}).scrollTop || 0;
  const one = f => {
    const v = p.values[f.key] || '';
    inputs[f.key] = f.choices ? h('select', {}, f.choices.map(c => h('option', { value: c, selected: c === v }, c || (p.worked_out[f.key] ? `Worked out: ${p.worked_out[f.key]}` : 'Leave for me'))))
      : h('input', { type: 'text', value: v, placeholder: p.worked_out[f.key] ? `Worked out: ${p.worked_out[f.key]}` : f.group === 'Voluntary questions' ? 'Leave for me' : '' });
    return h('label', {}, f.label, inputs[f.key]);
  };
  inputs.about = h('textarea', { rows: 5, value: p.values.about });
  inputs.cover_letter = h('select', {}, [['when_offered', 'Whenever a form has a spot for one'], ['when_required', 'Only when required'], ['never', 'Never']]
    .map(([v, t]) => h('option', { value: v, selected: p.values.cover_letter === v }, t)));
  const terms = h('input', { type: 'checkbox', checked: p.values.accept_terms });
  const sign = h('input', { type: 'checkbox', checked: p.values.sign_name });
  const tick3 = Object.fromEntries(['sign_in', 'use_google', 'read_codes'].map(k => [k, h('input', { type: 'checkbox', checked: p.values[k] })]));
  const usual = h('input', { type: 'password', autocomplete: 'off', placeholder: p.shared_password ? 'Saved. Type here to change it' : '' });
  const save = () => api('/api/profile', Object.fromEntries([...Object.entries(inputs).map(([k, el]) => [k, el.value]), ['accept_terms', terms.checked], ['sign_name', sign.checked], ...Object.entries(tick3).map(([k, el]) => [k, el.checked])]));
  const WHY = {
    'Voluntary questions': 'Used only when a form asks. Write "Decline to answer" to always decline.',
    'Background': 'Asked on most Workday forms. Answer once and they\u2019re filled from then on.',
    'Preferences': 'For "How did you hear about us?", it picks the company\u2019s careers page, or else a job board, \u201cOther\u201d or LinkedIn. Never a referral, school, club or event.' };
  const left = g => p.fields.filter(f => f.group === g && !p.values[f.key] && !p.worked_out[f.key]).length;
  const why = g => [WHY[g], left(g) && `${left(g)} blank, so ${left(g) === 1 ? 'that one is' : 'those are'} left for you on each form.`].filter(Boolean).join(' ');
  const file = h('input', { type: 'file', accept: '.pdf,.doc,.docx', hidden: true, onchange: attempt(async () => {
    const f = new FormData(); f.append('file', file.files[0]);
    await save(); await api('/api/resume', f); toast('Resume saved'); drawProfile(); tick();
  }) });
  const scan = h('button', { className: 'btn', onclick: attempt(async () => {
    scan.disabled = true; scan.textContent = 'Reading\u2026';
    try { await save(); const r = await api('/api/resume/read', {}); toast(r.found.length ? `Filled ${r.found.length} blanks. Check them below` : 'Nothing new found'); } finally { drawProfile(); tick(); }
  }) }, 'Fill blanks from resume');
  const set = (title, why, ...body) => h('section', { className: 'set' }, h('div', {}, h('h3', {}, title), why && h('p', { className: 'sub' }, why)), h('div', {}, body));
  const token = h('input', { type: 'password', placeholder: 'Paste the token here', autocomplete: 'off', ariaLabel: 'Extension token' });
  const connect = h('button', { className: 'btn main', onclick: attempt(async () => {
    if (!token.value.trim()) throw new Error('Paste the token first');
    connect.disabled = true; connect.textContent = 'Connecting\u2026';
    try { const r = await api('/api/chrome', { token: token.value }); await save(); toast(`Connected to ${r.account}`); drawProfile(); }
    finally { connect.disabled = false; connect.textContent = 'Connect'; }
  }) }, 'Connect');
  const browser = p.chrome.on
    ? set('Browser', 'Forms open as tabs in your own Chrome.', h('p', { className: 'file' }, `Using ${p.chrome.account}`),
      h('div', { className: 'acts' }, btn('Use a separate window instead', async () => { await save(); await api('/api/chrome', { token: '' }); drawProfile(); })))
    : set('Browser', 'Forms open in a separate Chrome window. Connect your own Chrome to open them as tabs there, already signed in.',
      p.chrome.account ? h('div', { className: 'stack' }, h('label', {}, `In the ${p.chrome.account} Chrome window, click the Playwright Extension icon and copy its token`, token), h('div', { className: 'acts' }, connect))
        : h('p', { className: 'sub' }, 'First install the ', h('a', { href: 'https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm', target: '_blank', rel: 'noopener noreferrer' }, 'Playwright Extension'), ' in the Chrome window you want to use, then reload this page.'));
  main.replaceChildren(h('div', { className: 'page' }, h('div', {},
    h('h2', {}, 'Profile'), h('p', { className: 'sub' }, 'Forms are filled in from what you put here. It\u2019s saved only on this Mac.'),
    set('Resume', 'Attached to every application.', p.resume && h('p', { className: 'file' }, p.resume),
      h('div', { className: 'acts' }, file, h('button', { className: p.resume ? 'btn' : 'btn main', onclick: () => file.click() }, p.resume ? 'Replace' : 'Upload resume'),
        /\.pdf$/i.test(p.resume || '') && h('a', { className: 'btn', href: '/api/resume', target: '_blank', rel: 'noopener noreferrer' }, 'Preview resume'), p.resume && scan)),
    groups.map(g => set(g, why(g), h('div', { className: 'grid' }, p.fields.filter(f => f.group === g).map(one)))),
    set('Written answers', 'You approve every draft before it\u2019s sent.', h('div', { className: 'stack' },
      h('label', {}, 'Notes for drafts: what you like working on, projects you would mention, how you want to sound', inputs.about),
      h('label', {}, 'Draft a cover letter', inputs.cover_letter),
      h('label', { className: 'tick' }, terms, h('span', {}, 'Accept privacy, terms and "I certify" statements for me. Off means those are left for you to read. You are still the one who submits.')),
      h('label', { className: 'tick' }, sign, h('span', {}, 'Type my name where a form asks for a signature.')))),
    browser,
    set('Sign-ins', 'When a site wants an account, the app signs in or makes one with a new random password. Passwords are kept in your Mac\u2019s Keychain.', h('div', { className: 'stack' },
      h('label', { className: 'tick' }, tick3.sign_in, h('span', {}, 'Sign in and make accounts for me. This accepts the site\u2019s terms.')),
      h('label', { className: 'tick' }, tick3.use_google, h('span', {}, 'Use \u201cContinue with Google\u201d when a site has it. Only your name and email are shared.')),
      h('label', { className: 'tick' }, tick3.read_codes, h('span', {}, 'When a new account has to be confirmed, find that one email in my Gmail and use its code or link.')),
      h('label', {}, 'A password you already use on job sites, tried once where you have an account (optional)', usual),
      h('div', { className: 'acts' }, btn('Save password', async () => {
        if (!usual.value) throw new Error('Type the password first');
        await save(); await api('/api/password', { password: usual.value }); toast('Saved in your Keychain'); drawProfile();
      }), p.shared_password && btn('Remove password', async () => { await save(); await api('/api/password', { password: '' }); drawProfile(); }))),
      p.accounts.filter(a => a.how !== 'trying').map(a => h('div', { className: 'mem' }, h('div', {}, h('span', {}, a.site), h('div', {}, `${a.company}, ${{ google: 'with Google', chrome: 'password saved in Chrome', saved: 'your password', made: 'account made for you' }[a.how]}`)),
        ['made', 'saved'].includes(a.how) && h('button', { className: 'link', onclick: attempt(async () => { await api('/api/account/copy', { site: a.site }); toast('Password copied'); }) }, 'Copy password'))),
      !p.chrome.on && h('div', { className: 'acts' }, btn('Open the autofill browser', () => api('/api/browser', {})))),
    p.answers.length ? set('Remembered answers', 'Reused whenever a form asks the same question.', p.answers.map(a => h('div', { className: 'mem' }, h('div', {}, h('span', {}, a.label), h('div', {}, a.answer)),
      h('button', { className: 'link', onclick: attempt(async () => { await api('/api/forget', { question: a.question }); drawProfile(); }) }, 'Forget')))) : '',
    h('div', { className: 'save' }, btn('Save profile', async () => { await save(); toast('Saved'); tick(); }, 'main')))));
  $('.page').scrollTop = at;
}

// ----------------------------------------------------------------- running
async function tick(force) {
  const before = new Map(jobs.map(j => [j.id, j.status]));
  try { const st = await api('/api/state'); jobs = st.jobs; missing = st.missing; down = false; } catch { down = true; }
  const banner = $('#banner');
  banner.hidden = !down && !missing.length;
  banner.replaceChildren(...(down ? ['The autofill app isn\u2019t running. Open autofill/install.command to turn it on, then reload this page.']
    : [`Before the first fill, add your ${missing.join(', ')} in `, h('a', { href: '#profile' }, 'Profile'), '.']));
  if (down) return;
  for (const j of jobs) if (j.status === 'submitted' && ['ready', 'needs_you'].includes(before.get(j.id))) toast(`${j.company} moved to Applied`);
  const saved = jobs.filter(j => j.status === 'opened').length, done = jobs.filter(j => j.status === 'submitted').length;
  const q = jobs.length - saved - done, hot = jobs.filter(j => ['needs_you', 'login', 'ready', 'error'].includes(j.status)).length;
  $('#n-queue').textContent = q || ''; $('#n-queue').className = hot ? 'hot' : '';
  $('#n-saved').textContent = saved || '';
  $('#n-applied').textContent = done || '';
  document.title = hot ? `(${hot}) Internships` : 'Internships';
  if (tab === 'alerts') listAlerts();
  if (isList()) {
    if (picked && !ordered().some(j => j.id === picked)) { picked = null; dirty.clear(); }
    if (!picked && innerWidth > 860) picked = (ordered()[0] || {}).id || null;
    $('.split').classList.toggle('open', !!picked);
    listQueue();
  }
  if (tab === 'applied') drawApplied(); else if (tab !== 'profile') await detail(force === true && !dirty.size);
}
function route() {
  const [name, id] = location.hash.slice(1).split('/');
  dirty.clear(); drawn = ''; listed = '';
  linked = readLink(location.hash);
  if (tab === 'alerts' && !['alerts', 'new'].includes(name) && feed.roles.length) localStorage.seen = feed.roles[0].at;
  tab = ['saved', 'queue', 'applied', 'profile'].includes(name) ? name : 'alerts';
  picked = isList() && id ? id : linked && linked.id;
  document.querySelectorAll('.top a').forEach(a => a.dataset.tab === tab ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
  ({ alerts: drawAlerts, saved: drawQueue, queue: drawQueue, applied: drawApplied, profile: attempt(drawProfile) })[tab]();
}
function step(by) {
  const ids = tab === 'alerts' ? hits().map(keyOf) : ordered().map(j => j.id);
  const i = ids.indexOf(picked), next = ids[i < 0 ? 0 : Math.min(ids.length - 1, Math.max(0, i + by))];
  if (!next || next === picked) return;
  if (tab === 'alerts' && ids.indexOf(next) >= limit) limit += 120;
  pick(next);
  const el = $('.row[aria-current]');
  if (el) el.scrollIntoView({ block: 'nearest' });
}
addEventListener('keydown', e => {
  if (e.metaKey || e.ctrlKey || e.altKey || !['alerts', 'saved', 'queue'].includes(tab)) return;
  const typing = /INPUT|TEXTAREA|SELECT/.test(e.target.tagName);
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { if (typing && e.target.id !== 'find') return; e.preventDefault(); if (typing) e.target.blur(); return step(e.key === 'ArrowDown' ? 1 : -1); }
  if (typing) return;
  if (e.key === '/' && $('#find')) { e.preventDefault(); return $('#find').focus(); }
  const key = { y: 'f', n: 'r' }[e.key] || e.key;
  const b = [...document.querySelectorAll('.acts [data-key]')].find(x => x.dataset.key.toLowerCase() === key);
  if (b) b.click();
});
addEventListener('hashchange', () => { route(); tick(true); });
route();
tick(true).then(loadFeed).then(() => tick()).catch(() => {});
setInterval(() => { if (!document.hidden) tick(); }, 2000);
setInterval(() => { if (!document.hidden) loadFeed().catch(() => {}); }, 15000);
