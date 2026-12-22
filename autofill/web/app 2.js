'use strict';
const $ = s => document.querySelector(s);
const main = $('#main');
let jobs = [], current = null, shownStamp = '', tab = 'queue', roles = null, roleFilter = '';

// Everything is built with textContent, so page text can never become markup.
function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k in el && k !== 'list') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  el.append(...kids.flat().filter(x => x !== null && x !== undefined && x !== false));
  return el;
}
async function api(path, body) {
  const opt = body === undefined ? {} : body instanceof FormData
    ? { method: 'POST', headers: { 'X-Autofill': '1' }, body }
    : { method: 'POST', headers: { 'X-Autofill': '1', 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  const text = await r.text();
  let data = {};
  try { data = JSON.parse(text); } catch { data = { error: text }; }
  if (!r.ok) throw new Error(data.error || 'Request failed');
  return data;
}
let toastTimer;
function toast(msg) {
  const t = $('#toast');
  t.textContent = msg; t.classList.add('on');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove('on'), 3500);
}
const attempt = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message); } };
const ago = t => {
  const s = Date.now() / 1000 - t;
  return s < 3600 ? `${Math.max(1, Math.round(s / 60))} min ago` : s < 86400 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} d ago`;
};

// ------------------------------------------------------------------ queue
const GROUPS = [
  ['Needs you', ['needs_you', 'login', 'error']],
  ['Ready to review', ['ready']],
  ['Filling in', ['filling', 'queued']],
  ['Yes or no?', ['opened']],
  ['Submitted', ['submitted']],
  ['Said no', ['skipped']],
];
const ordered = () => GROUPS.flatMap(([, st]) => jobs.filter(j => st.includes(j.status)));

function drawList() {
  const box = $('.list');
  if (!box) return;
  const top = box.scrollTop;
  box.replaceChildren(...GROUPS.flatMap(([name, st]) => {
    const mine = jobs.filter(j => st.includes(j.status));
    if (!mine.length) return [];
    return [h('h2', {}, `${name} (${mine.length})`), ...mine.map(j =>
      h('button', { className: 'item', 'aria-current': j.id === current ? 'true' : null, onclick: () => { location.hash = 'job=' + j.id; } },
        h('b', {}, j.company), h('span', {}, j.title)))];
  }));
  if (!jobs.length) box.append(h('p', { className: 'empty' }, 'Nothing here yet. Press "Review & autofill" on a Discord alert, or pick a role in Browse.'));
  box.scrollTop = top;
}

const act = (id, name) => attempt(async () => { await api(`/api/job/${id}/do/${name}`, {}); await poll(true); });
async function decide(yes) {
  const list = ordered().filter(j => j.status === 'opened'), i = list.findIndex(j => j.id === current);
  if (i < 0) return;
  const next = list[i + 1] || list[i - 1];
  await api(`/api/job/${current}/do/${yes ? 'yes' : 'no'}`, {});
  toast(yes ? 'Filling it in. You can keep going' : 'Removed');
  if (next) location.hash = 'job=' + next.id;
  await poll(true);
}

const CHECK = { drafted: 'Drafted for you, so read it before sending', inferred: 'Worked out from your resume', eligibility: 'Work eligibility, so make sure it is right',
  prefilled: 'The site filled this in by itself, sometimes wrongly', terms: 'Accepted because you turned that on in Profile' };

function question(job, f, needs) {
  const id = 'q-' + f.uid;
  let read, input;
  const answer = f.answer || [];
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
  const remember = h('input', { type: 'checkbox' });
  const canRemember = read && f.kind !== 'file' && !['drafted'].includes(f.basis) && f.kind !== 'textarea' || (read && needs && f.kind !== 'file');
  const note = f.note || (f.state === 'filled' && CHECK[f.basis]) || '';
  const save = read && h('button', { className: 'btn', onclick: attempt(async ev => {
    ev.target.disabled = true;
    try {
      const r = await api(`/api/job/${job.id}/field`, { uid: f.uid, values: read(), remember: remember.checked });
      toast(r.ok ? 'Updated in the form' : r.note);
      dirty.delete(f.uid);
      await poll(true);
    } finally { ev.target.disabled = false; }
  }) }, 'Put in form');
  const row = h('div', { className: 'row', hidden: !needs && f.state !== 'failed' }, save, canRemember && h('label', {}, remember, ' Remember for next time'));
  const box = h('div', { className: 'q' + (needs ? ' needs' : '') },
    h('label', { className: 'name', htmlFor: id }, f.label || 'Untitled question', needs && f.required ? h('span', { className: 'req' }, ' required') : null),
    input, note && h('p', { className: 'note' + (f.state === 'failed' ? ' bad' : '') }, note), read && row);
  box.addEventListener('input', e => { if (e.target !== remember) { dirty.add(f.uid); row.hidden = false; } });
  return box;
}
const dirty = new Set();

function sheet(job) {
  const need = [], check = [], fine = [], blank = [];
  for (const f of job.fields) {
    if (f.state === 'failed' || (f.required && f.state !== 'filled')) need.push(f);
    else if (f.state !== 'filled') blank.push(f);
    else if (CHECK[f.basis]) check.push(f);
    else fine.push(f);
  }
  const part = (title, why, list, open, needs) => {
    if (!list.length) return null;
    const rows = list.map(f => question(job, f, needs));
    return open ? h('section', { className: 'group' }, h('h3', {}, title), h('p', { className: 'why' }, why), rows)
      : h('details', { className: 'group' }, h('summary', {}, `${title} (${list.length})`), rows);
  };
  return [part('Needs you', 'Answer here and press Put in form, or answer in the form itself.', need, true, true),
    part('Check these', 'Written or worked out for you. Edit anything, then press Put in form.', check, true, false),
    part('Filled in', '', fine, false, false),
    part('Left blank', '', blank, false, false)];
}

function drawDetail(job) {
  const box = $('.detail');
  if (!box) return;
  const b = (label, name, cls, key) => h('button', { className: 'btn' + (cls ? ' ' + cls : ''), onclick: act(job.id, name) }, label, key && h('kbd', {}, key));
  const s = job.status, live = job.tab_open;
  const show = live && h('button', { className: 'btn main', onclick: act(job.id, 'show') }, s === 'login' ? 'Open sign-in tab' : 'Open filled form');
  const buttons = {
    opened: [],
    queued: [b('Stop', 'stop')], filling: [show, b('Stop', 'stop')], login: [show, b('Stop', 'stop')],
    needs_you: [show, live && b('Keep filling', 'continue'), b('Fill again', 'refill'), b('I submitted it', 'submitted'), b('No, remove it', 'no')],
    ready: [show, b('I submitted it', 'submitted'), !live && b('Fill again', 'refill', 'main'), b('No, remove it', 'no')],
    error: [b('Fill again', 'refill', 'main'), show, b('No, remove it', 'no')],
    submitted: [b('Move back to queue', 'reopen')], skipped: [b('Move back to queue', 'reopen')],
  }[s];
  const top = shownFor === job.id ? box.scrollTop : 0;
  shownFor = job.id;
  box.replaceChildren(
    h('p', { className: 'back' }, h('a', { href: '#queue' }, 'Back to queue')),
    h('h2', {}, job.title),
    h('p', { className: 'meta' }, [job.company, (job.locations || []).join(' / ')].filter(Boolean).join(', ')),
    h('p', { className: 'meta' }, h('a', { href: job.url, target: '_blank', rel: 'noopener noreferrer' }, `See it on ${job.host}`)),
    job.closed ? h('p', { className: 'status error' }, 'This posting looks closed.') : '',
    job.message ? h('p', { className: 'status ' + s }, job.message) : '',
    buttons.length ? h('div', { className: 'actions' }, buttons) : '',
    ...(job.fields.length ? sheet(job).filter(Boolean) : []),
    !job.fields.length ? h('div', { className: 'desc' }, job.description || (job.looked_up ? 'No preview for this site. Use the link above to read the posting.' : 'Loading the posting\u2026')) : '',
    s === 'opened' ? h('div', { className: 'actions bar' },
      h('button', { className: 'btn main', onclick: attempt(() => decide(true)) }, 'Yes, fill it in', h('kbd', {}, 'Y')),
      h('button', { className: 'btn', onclick: attempt(() => decide(false)) }, 'No, remove it', h('kbd', {}, 'N'))) : '');
  box.scrollTop = top;
}
let shownFor = null;

function drawQueue() {
  main.replaceChildren(h('div', { className: 'split' + (current ? ' open' : '') }, h('div', { className: 'list' }), h('div', { className: 'detail' })));
  shownStamp = ''; shownFor = null;
  drawList();
}

async function poll(force) {
  let st;
  try { st = await api('/api/state'); } catch { $('#banner').hidden = false; $('#banner').textContent = 'The autofill app isn\u2019t running. Open autofill/start.command, then reload this page.'; return; }
  jobs = st.jobs;
  const banner = $('#banner');
  banner.hidden = !st.missing.length;
  banner.replaceChildren(`Before the first fill, add your ${st.missing.join(', ')} in `, h('a', { href: '#profile' }, 'Profile'), '.');
  if (tab !== 'queue') return;
  drawList();
  if (!current) {
    const first = ordered()[0];
    if (first && innerWidth > 760) { current = first.id; drawList(); }
    else { const d = $('.detail'); if (d) d.replaceChildren(); return; }
  }
  const j = jobs.find(x => x.id === current);
  if (!j) { current = null; return; }
  const stamp = j.id + j.updated + j.status;
  if (!force && (stamp === shownStamp || dirty.size)) return;
  if (dirty.size && stamp === shownStamp) return;
  const full = await api('/api/job/' + j.id);
  if (full.id !== current) return;
  shownStamp = stamp;
  drawDetail(full);
}

// ----------------------------------------------------------------- browse
async function drawBrowse() {
  const data = roles && Date.now() - roles.when < 60000 ? roles : Object.assign(await api('/api/browse'), { when: Date.now() });
  roles = data;
  if (tab !== 'browse') return;
  const list = h('div', {});
  const fill = () => {
    if (/^https?:\/\/\S+$/i.test(roleFilter.trim())) {
      const url = roleFilter.trim();
      list.replaceChildren(h('div', { className: 'actions' }, h('button', { className: 'btn main', onclick: attempt(async () => {
        const r = await api('/api/browse/add', { url }); roleFilter = ''; location.hash = 'job=' + r.id;
      }) }, 'Add this link to the queue')));
      return;
    }
    const words = roleFilter.toLowerCase().split(/\s+/).filter(Boolean);
    const hits = data.roles.filter(r => { const t = [r.company, r.title, ...r.locations].join(' ').toLowerCase(); return words.every(w => t.includes(w)); });
    list.replaceChildren(h('p', { className: 'meta' }, `${hits.length} open roles` + (hits.length > 200 ? ', newest 200 shown' : '') + (data.at ? `, checked ${ago(data.at)}` : '')),
      ...hits.slice(0, 200).map(r => {
        const add = h('button', { className: 'btn', disabled: !!r.status, onclick: attempt(async () => {
          await api('/api/browse/add', r); r.status = 'opened'; add.disabled = true; add.textContent = 'In queue';
        }) }, r.status ? (r.status === 'submitted' ? 'Submitted' : 'In queue') : 'Add to queue');
        return h('div', { className: 'role' }, h('div', {}, h('b', {}, r.company), ' ', h('a', { href: r.url, target: '_blank', rel: 'noopener noreferrer' }, r.title),
          h('div', { className: 'sub' }, [r.locations.join(' / '), r.posted && ago(r.posted)].filter(Boolean).join(', '))), add);
      }));
  };
  const box = h('input', { type: 'text', className: 'search', placeholder: 'Filter by company, role or city, or paste a job link', 'aria-label': 'Filter roles', value: roleFilter,
    oninput: () => { roleFilter = box.value; fill(); } });
  main.replaceChildren(h('div', { className: 'page' }, box, list, !data.roles.length && h('p', { className: 'empty' }, 'Checking every career board. The first time takes about a minute.')));
  fill();
  if (data.busy) setTimeout(() => { if (tab === 'browse' && document.activeElement !== box) { roles = null; drawBrowse(); } }, 5000);
}

// ---------------------------------------------------------------- profile
async function drawProfile() {
  const p = await api('/api/profile');
  if (tab !== 'profile') return;
  const inputs = {};
  const groups = [...new Set(p.fields.map(f => f.group))];
  const one = f => {
    const v = p.values[f.key] || '';
    inputs[f.key] = f.choices ? h('select', {}, f.choices.map(c => h('option', { value: c, selected: c === v }, c || 'Leave for me')))
      : h('input', { type: 'text', value: v, placeholder: f.group === 'Voluntary questions' ? 'Leave for me' : '' });
    return h('label', {}, f.label, inputs[f.key]);
  };
  inputs.about = h('textarea', { rows: 5, value: p.values.about });
  inputs.cover_letter = h('select', {}, [['when_offered', 'Whenever a form has a spot for one'], ['when_required', 'Only when required'], ['never', 'Never']]
    .map(([v, t]) => h('option', { value: v, selected: p.values.cover_letter === v }, t)));
  const terms = h('input', { type: 'checkbox', checked: p.values.accept_terms });
  const save = async () => { await api('/api/profile', Object.fromEntries([...Object.entries(inputs).map(([k, el]) => [k, el.value]), ['accept_terms', terms.checked]])); };
  const file = h('input', { type: 'file', accept: '.pdf,.doc,.docx', onchange: attempt(async () => {
    const f = new FormData(); f.append('file', file.files[0]);
    await save(); await api('/api/resume', f); toast('Resume saved'); drawProfile(); poll();
  }) });
  const scan = h('button', { className: 'btn', onclick: attempt(async () => {
    scan.disabled = true; scan.textContent = 'Reading\u2026';
    try { await save(); const r = await api('/api/resume/read', {}); toast(r.found.length ? `Filled ${r.found.length} blanks. Check them below` : 'Nothing new found'); } finally { drawProfile(); poll(); }
  }) }, 'Fill blanks from resume');
  main.replaceChildren(h('div', { className: 'page' },
    h('h2', {}, 'Resume'),
    h('p', { className: 'meta' }, p.resume ? `Using ${p.resume}` : 'This is attached to every application.'),
    h('div', { className: 'actions' }, file, p.resume && scan),
    ...groups.flatMap(g => [h('h2', {}, g), g === 'Voluntary questions' ? h('p', { className: 'meta' }, 'Used only when a form asks. Write "Decline to answer" to always decline.') : '',
      h('div', { className: 'grid' }, p.fields.filter(f => f.group === g).map(one))]),
    h('h2', {}, 'Sign-ins'),
    h('p', { className: 'meta' }, 'Greenhouse, Ashby and Lever need no account. Each company\u2019s Workday has its own, so the first time you apply to one, sign in or create the account in the autofill browser and let Chrome save the password. It stays signed in after that.'),
    h('div', { className: 'actions' }, h('button', { className: 'btn', onclick: attempt(() => api('/api/browser', {})) }, 'Open the autofill browser')),
    h('h2', {}, 'Written answers'),
    h('div', { className: 'stack' },
      h('label', {}, 'Notes for drafts: what you like working on, projects you would mention, how you want to sound', inputs.about),
      h('label', {}, 'Draft a cover letter', inputs.cover_letter),
      h('label', { className: 'tick' }, terms, h('span', {}, 'Accept privacy, terms and "I certify" statements for me. Off means those are left for you to read. You are still the one who submits.'))),
    h('div', { className: 'savebar' }, h('button', { className: 'btn main', onclick: attempt(async () => { await save(); toast('Saved'); poll(); }) }, 'Save profile')),
    p.answers.length ? h('h2', {}, 'Remembered answers') : '',
    ...p.answers.map(a => h('div', { className: 'memory' }, h('div', {}, h('div', {}, a.label), h('div', { className: 'a' }, a.answer)),
      h('button', { className: 'link', onclick: attempt(async () => { await api('/api/forget', { question: a.question }); drawProfile(); }) }, 'Forget')))));
}

// ---------------------------------------------------------------- routing
function route() {
  const hash = location.hash.slice(1);
  dirty.clear();
  if (hash.startsWith('job=')) { tab = 'queue'; current = hash.slice(4); }
  else { tab = ['browse', 'profile'].includes(hash) ? hash : 'queue'; if (hash === 'queue' && innerWidth <= 760) current = null; }
  document.querySelectorAll('nav a').forEach(a => a.dataset.tab === tab ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
  if (tab === 'queue') { drawQueue(); poll(true); }
  if (tab === 'browse') { main.replaceChildren(h('div', { className: 'page' }, h('p', { className: 'meta' }, 'Loading\u2026'))); attempt(drawBrowse)(); }
  if (tab === 'profile') attempt(drawProfile)();
}
addEventListener('hashchange', route);
addEventListener('keydown', e => {
  if (e.metaKey || e.ctrlKey || e.altKey || /INPUT|TEXTAREA|SELECT/.test(e.target.tagName) || tab !== 'queue') return;
  if (e.key === 'y' || e.key === 'n') attempt(() => decide(e.key === 'y'))();
});
route();
poll();
setInterval(() => { if (!document.hidden) poll(); }, 2000);
