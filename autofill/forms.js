// Reads every question on the page. Returns [{uid, kind, label, ...}] and tags
// each control with data-af="<uid>" so filler.py can find it again.
() => {
  // "current value is 8/2026" is Workday reading a date box aloud, not its question.
  const clean = s => (s || '').replace(/\bcurrent value is\s+\S+/gi, '').replace(/[\u2731*]+\s*$/g, '').replace(/\s+/g, ' ').trim();
  const shown = e => {
    if (!e) return false;
    const r = e.getBoundingClientRect(), c = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && c.visibility !== 'hidden' && c.display !== 'none';
  };
  // Text of a node without the text of any controls or option lists inside it.
  const textOf = n => {
    if (!n) return '';
    const c = n.cloneNode(true);
    c.querySelectorAll('input,textarea,select,button,ul,[role=listbox],[role=option],script,style,svg,.application-field,[aria-live]')
      .forEach(x => x.remove());
    return clean(c.textContent);
  };
  const byIds = ids => clean((ids || '').split(/\s+/).map(i => i && document.getElementById(i))
    .filter(Boolean).map(textOf).join(' '));
  const GENERIC = /^(attach|upload|browse|choose)( a)?( files?)?$/i;  // button captions, not questions
  const LABELS = 'label,legend,.application-label,[class*="question-title"],[class*="questionTitle"],[data-automation-id="formLabel"],[data-automation-id="richText"]';

  // Nearest question text above/around a control, skipping its option labels.
  // Stops at the first ancestor that also holds someone else's controls, so a
  // question can't borrow its neighbour's label.
  const CONTROLS = 'input:not([type=hidden]),textarea,select,button[aria-haspopup="listbox"]';
  const around = (el, optionLabels, own) => {
    const mine = new Set(own || [el]);
    const foreign = n => [...n.querySelectorAll(CONTROLS)].some(x => !mine.has(x) && !el.contains(x) && x.name !== (el.name || '\u0000') && (shown(x) || x.type === 'file'));
    for (let n = el.parentElement, d = 0; n && d < 8 && n !== document.body; n = n.parentElement, d++) {
      if (foreign(n)) break;
      for (const l of n.querySelectorAll(LABELS)) {
        if (optionLabels.has(l) || l.contains(el) && !l.querySelector('.application-label')) continue;
        if (!(l.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) && !l.contains(el)) continue;
        const t = textOf(l.querySelector('.application-label') || l);
        if (t && !GENERIC.test(t)) return t;
      }
      const lb = n.getAttribute && (n.getAttribute('role') === 'group' || n.getAttribute('role') === 'radiogroup' || n.tagName === 'FIELDSET')
        && (byIds(n.getAttribute('aria-labelledby')) || clean(n.getAttribute('aria-label')));
      if (lb) return lb;
    }
    return '';
  };
  const labelOf = el => {
    const own = byIds(el.getAttribute('aria-labelledby'));
    if (own) return own;
    if (el.labels) for (const l of el.labels) {
      const t = textOf(l.querySelector('.application-label') || l);
      if (t && !GENERIC.test(t)) return t;
    }
    return around(el, new Set()) || clean(el.getAttribute('aria-label')) || clean(el.placeholder) || clean(el.name) || '';
  };
  const optionText = el => {
    for (const l of el.labels || []) { const t = textOf(l); if (t) return t; }
    return byIds(el.getAttribute('aria-labelledby')) || clean(el.getAttribute('aria-label')) ||
      clean(el.nextElementSibling && el.nextElementSibling.textContent) || clean(el.value);
  };
  const helpOf = el => {
    const t = byIds(el.getAttribute('aria-describedby'));
    if (t) return t.slice(0, 600);
    const box = el.closest('.field-wrapper,[class*="fieldEntry"],.application-question,[data-automation-id^="formField"],fieldset');
    const d = box && box.querySelector('[class*="description"],[class*="help"],.question-description');
    return d ? textOf(d).slice(0, 600) : '';
  };
  const starred = el => {
    const box = el.closest('.field-wrapper,[class*="fieldEntry"],.application-question,[data-automation-id^="formField"],fieldset');
    const l = box && box.querySelector(LABELS);
    return !!l && (/[*\u2731]\s*$/.test((l.textContent || '').trim()) || /required/i.test(l.className) || !!l.querySelector('[class*="required"],abbr[title="required"]'));
  };
  const isRequired = el => el.required || el.getAttribute('aria-required') === 'true' || starred(el);

  const out = [], count = {};
  const push = (els, f) => {
    f.label = (f.label || '').slice(0, 500);
    const base = [f.kind, f.name || '', f.label].join('|');
    count[base] = (count[base] || 0) + 1;
    let h = 5381;
    for (const ch of base + '#' + count[base]) h = ((h * 33) ^ ch.codePointAt(0)) >>> 0;
    f.uid = 'f' + h.toString(36);
    els.forEach((e, i) => { e.setAttribute('data-af', f.uid); e.setAttribute('data-af-i', i); });
    out.push(f);
  };

  const done = new Set();
  const all = [...document.querySelectorAll(
    'input,textarea,select,button[aria-haspopup="listbox"],[class*="yesno"],[class*="YesNo"]')];

  for (const el of all) {
    if (done.has(el)) continue;
    const type = (el.type || '').toLowerCase();

    // Ashby-style Yes/No button pair backed by a hidden checkbox.
    if (/yesno/i.test(el.className) && el.tagName !== 'INPUT') {
      const btns = [...el.querySelectorAll('button')].filter(shown);
      if (btns.length !== 2) continue;
      el.querySelectorAll('input').forEach(i => done.add(i));
      const on = btns.findIndex(b => /active|selected/i.test(b.className) || b.getAttribute('aria-pressed') === 'true');
      push(btns, { kind: 'yesno', name: (el.querySelector('input') || {}).name || '', label: around(el, new Set()),
        help: helpOf(el), required: starred(el), options: btns.map(b => clean(b.textContent)),
        value: on >= 0 ? clean(btns[on].textContent) : '' });
      continue;
    }
    if (el.tagName === 'INPUT' && ['hidden', 'submit', 'button', 'image', 'reset', 'password'].includes(type)) continue;
    if (el.disabled || el.closest('[aria-hidden="true"]') && type !== 'file') continue;
    if (el.closest('.g-recaptcha,.h-captcha,.iti__dropdown-content,.iti__country-container,header,nav,footer,[role="search"]')) continue;
    if (/captcha/i.test(el.name + el.id) || type === 'search') continue;

    if (type === 'radio' || type === 'checkbox') {
      let group;
      if (type === 'radio') {
        group = all.filter(x => x.type === 'radio' && x.name === el.name && x.form === el.form);
        if (!el.name) group = [...(el.closest('fieldset,[role=radiogroup]') || el.parentElement).querySelectorAll('input[type=radio]')];
      } else {
        const box = el.closest('fieldset,[role=group],.application-question,[class*="fieldEntry"],[data-automation-id^="formField"]');
        group = box ? [...box.querySelectorAll('input[type=checkbox]')] : [el];
        if (el.name && !/\[\]$/.test(el.name)) {
          const same = all.filter(x => x.type === 'checkbox' && x.name === el.name);
          if (same.length > 1) group = same;
        }
      }
      group = group.filter(x => !x.disabled && (shown(x) || [...(x.labels || [])].some(shown) || shown(x.parentElement)));
      if (!group.length) continue;
      group.forEach(x => done.add(x));
      const opts = group.map(optionText);
      const optLabels = new Set(group.flatMap(x => [...(x.labels || [])]));
      const single = type === 'checkbox' && group.length === 1;
      const q = around(el, optLabels, group);
      push(group, { kind: single ? 'checkbox' : type === 'radio' ? 'radio' : 'checkboxes', name: el.name || '',
        label: single ? (q && q !== opts[0] ? q + ' \u2014 ' + opts[0] : opts[0]) : (q || opts.join(' / ')),
        help: helpOf(el), required: group.some(isRequired), options: single ? [] : opts,
        value: single ? (el.checked ? 'Yes' : '') : group.map((x, i) => x.checked ? opts[i] : null).filter(Boolean).join('; ') });
      continue;
    }

    if (type === 'file') {
      const box = el.closest('.field-wrapper,.file-upload,[class*="fieldEntry"],.application-question,[data-automation-id^="formField"],[data-automation-id*="ileUpload"]') || el.parentElement;
      if (!shown(box) && !shown(el.parentElement)) continue;
      const manual = [...box.querySelectorAll('button')].some(b => /^enter manually$/i.test(clean(b.textContent)));
      push([el], { kind: 'file', name: el.name || el.id || '', label: labelOf(el) || 'File upload', help: helpOf(el),
        required: isRequired(el), accept: el.accept || '', manual, options: [],
        value: [...(el.files || [])].map(f => f.name).join(', ') });
      continue;
    }

    if (!shown(el)) continue;
    if (el.tagName === 'INPUT' && el.tabIndex === -1 && !el.id && !el.name) continue;  // react-select shims

    if (el.tagName === 'BUTTON') {  // Workday-style listbox button
      const v = clean(el.textContent);
      if (!el.closest('[data-automation-id^="formField"],form,fieldset')) continue;
      push([el], { kind: 'listbox', name: el.id || el.name || '', label: around(el, new Set()) || clean((el.getAttribute('aria-label') || '').replace(v, '')),
        help: helpOf(el), required: /required/i.test(el.getAttribute('aria-label') || '') || isRequired(el), options: [],
        value: /^select( one)?/i.test(v) ? '' : v });
      continue;
    }
    if (el.tagName === 'SELECT') {
      const opts = [...el.options].filter(o => o.value !== '' && !/^(select|choose|--|please)/i.test(clean(o.text))).map(o => clean(o.text));
      const cur = el.selectedOptions[0] ? clean(el.selectedOptions[0].text) : '';
      push([el], { kind: 'select', name: el.name || el.id, label: labelOf(el), help: helpOf(el), required: isRequired(el),
        options: opts, value: opts.includes(cur) ? cur : '' });
      continue;
    }
    const wd = el.closest('[data-automation-id="multiSelectContainer"]');
    if (el.getAttribute('role') === 'combobox' || wd || el.getAttribute('aria-autocomplete') === 'list' || el.id === 'location-input') {
      const ctl = wd || el.closest('.select__control,[class*="-control"]') || el.parentElement;
      const picked = [...ctl.querySelectorAll('.select__single-value,.select__multi-value__label,[class*="singleValue"],[data-automation-id="selectedItem"]')].map(x => clean(x.textContent));
      push([el], { kind: 'combobox', name: el.id || el.name || '', label: labelOf(el), help: helpOf(el), required: isRequired(el),
        options: [], multi: !!wd || !!ctl.querySelector('.select__value-container--is-multi'), enter: !!wd,
        value: picked.length ? picked.join('; ') : el.value });
      continue;
    }
    let label = labelOf(el);
    if (el.getAttribute('role') === 'spinbutton' || /dateSection/.test(el.getAttribute('data-automation-id') || '')) {
      const part = clean(el.getAttribute('aria-label')) || label, box = el.closest('fieldset,[role=group],[data-automation-id^="formField"]') || el.parentElement;
      const q = around(el, new Set(el.labels || []), box.querySelectorAll('input'));
      label = q && q !== part ? q + ' \u2014 ' + part : part;
    }
    push([el], { kind: el.tagName === 'TEXTAREA' ? 'textarea' : 'text', name: el.name || el.id || '', label, help: helpOf(el),
      required: isRequired(el), options: [], inputType: type, maxlength: el.maxLength > 0 ? el.maxLength : null, value: el.value });
  }
  return out;
}
