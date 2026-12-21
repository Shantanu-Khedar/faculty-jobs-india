/* Faculty Jobs India: code shared by every page (no libraries, no tracking). */
(function () {
  'use strict';
  const FJ = window.FJ = {};
  FJ.REPO = 'Shantanu-Khedar/faculty-jobs-india';
  FJ.REPO_URL = 'https://github.com/' + FJ.REPO;
  FJ.RECENT_DAYS = 45;   // a notice with no last date counts as probably open for this many days after its date

  // ------------------------------------------------------------ helpers
  const $ = FJ.$ = (s, r) => (r || document).querySelector(s);
  FJ.$$ = (s, r) => [...(r || document).querySelectorAll(s)];
  const el = FJ.el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  };
  const safeUrl = FJ.safeUrl = (u) => (typeof u === 'string' && /^https?:\/\//i.test(u)) ? u : '';
  FJ.link = (label, url, cls) => {
    const u = safeUrl(url);
    if (!u) return null;
    const a = el('a', cls || '', label);
    a.href = u; a.target = '_blank'; a.rel = 'noopener noreferrer';
    return a;
  };
  FJ.todayIST = () => new Intl.DateTimeFormat('en-CA', {timeZone: 'Asia/Kolkata'}).format(new Date());
  const dnum = FJ.dnum = (s) => Date.parse(String(s).slice(0, 10) + 'T00:00:00Z') / 86400000;
  const asDate = (s) => new Date(String(s).slice(0, 10) + 'T00:00:00Z');
  const fmt = FJ.fmt = (s) => {
    if (!s) return '';
    const d = asDate(s);
    return isNaN(d) ? String(s) : d.toLocaleDateString('en-IN', {day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC'});
  };
  FJ.fmtDay = (s) => {
    const d = asDate(s);
    return isNaN(d) ? String(s) : d.toLocaleDateString('en-IN', {weekday: 'short', day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC'});
  };
  FJ.fmtMonth = (s) => {
    const d = asDate(s);
    return isNaN(d) ? String(s) : d.toLocaleDateString('en-IN', {month: 'short', year: 'numeric', timeZone: 'UTC'});
  };
  const plural = FJ.plural = (n, one, many) => n + ' ' + (n === 1 ? one : (many || one + 's'));
  FJ.toast = (msg) => {
    const t = el('div', 'toast', msg);
    t.setAttribute('role', 'status');
    document.body.append(t);
    setTimeout(() => t.remove(), 2600);
  };
  FJ.store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* private mode */ } },
  };

  // ------------------------------------------------------------ header & footer
  const PAGES = [['./', 'Home', 'index'], ['jobs.html', 'Jobs', 'jobs'], ['closing.html', 'Closing soon', 'closing'],
    ['institutions.html', 'Colleges', 'institutions'], ['saved.html', 'My list', 'saved'], ['status.html', 'Status', 'status'], ['about.html', 'About', 'about']];
  FJ.chrome = (active) => {
    const head = $('#site-header');
    if (head) {
      head.className = 'site-header';
      const bar = el('div', 'bar');
      const brand = el('a', 'brand');
      brand.href = './';
      const mark = el('span', 'mark', 'F');
      mark.setAttribute('aria-hidden', 'true');
      const name = el('span', '', 'Faculty Jobs India');
      name.append(el('small', '', 'Govt universities & colleges · checked daily'));
      brand.append(mark, name);
      const nav = el('nav', 'nav');
      nav.setAttribute('aria-label', 'Main');
      PAGES.forEach(([href, label, key]) => {
        const a = el('a', '', label);
        a.href = href;
        if (key === active) a.setAttribute('aria-current', 'page');
        if (key === 'saved') {
          const n = FJ.mine.count();
          if (n) a.append(el('span', 'count', String(n)));
        }
        nav.append(a);
      });
      const btn = el('button', 'menu-btn', 'Menu');
      btn.type = 'button';
      btn.setAttribute('aria-expanded', 'false');
      btn.addEventListener('click', () => { const o = nav.classList.toggle('open'); btn.setAttribute('aria-expanded', String(o)); });
      bar.append(brand, btn, nav);
      head.replaceChildren(bar);
    }
    const foot = $('#site-footer');
    if (foot) {
      foot.className = 'site-footer';
      const inner = el('div', 'inner');
      const p1 = el('span', '', 'Read every day from official university, college and commission websites. Always confirm details in the official notice before applying.');
      const links = el('span');
      [['Data', 'data/jobs.json'], ['RSS feed', 'feed.xml'], ['Calendar of last dates', 'deadlines.ics'], ['How it works', 'about.html'],
        ['Source on GitHub', FJ.REPO_URL]].forEach(([t, h], i) => {
        if (i) links.append(' · ');
        const a = el('a', '', t); a.href = h; links.append(a);
      });
      inner.append(p1, links);
      foot.replaceChildren(inner);
    }
  };

  // ------------------------------------------------------------ data
  const getJSON = (f) => fetch(f).then((r) => { if (!r.ok) throw new Error(f + ': ' + r.status); return r.json(); });
  let jobsP = null, archiveP = null, statusP = null;
  FJ.load = () => jobsP || (jobsP = getJSON('data/jobs.json').then((d) => {
    FJ.data = d;
    if (d.recentDays) FJ.RECENT_DAYS = d.recentDays;
    d.items.forEach(prep);
    return d;
  }));
  FJ.loadArchive = () => archiveP || (archiveP = getJSON('data/archive.json').then((d) => { d.items.forEach(prep); return d.items; }).catch(() => []));
  FJ.loadStatus = () => statusP || (statusP = getJSON('data/status.json'));
  FJ.loadSources = () => getJSON('sources.json').then((d) => d.sources || []);
  function prep(it) {
    it._st = FJ.statusOf(it);
    it._hay = [it.title, it.source, it.state, it.district, it.type, FUND[it.fund] || '', (it.subjects || []).join(' '), (it.posts || []).join(' '),
      it.excerpt || '', it.facts ? (it.facts.advt || '') : '', it.row ? (it.row.advt || '') + ' ' + (it.row.notes || '') : ''].join(' ').toLowerCase();
  }

  // ------------------------------------------------------------ open or closed, and for how long
  const FROM = {notice: 'read from the notice', title: 'from the notice title', list: 'shown beside the notice on the website',
    checked: 'checked by hand', interview: 'walk-in date', within: 'estimated'};
  const NOTICE_FROM = {notice: 'in the notice', title: 'in the title', file: 'from the file name', list: 'shown on the website',
    pdf: 'from the PDF file', web: 'from the website file date', checked: 'checked by hand'};
  FJ.noticeDateText = (it) => !it.noticeDate ? '' : it.noticeDatePrec === 'month' ? FJ.fmtMonth(it.noticeDate) : fmt(it.noticeDate);
  FJ.FROM = FROM; FJ.NOTICE_FROM = NOTICE_FROM;
  const endOfMonth = (s) => { const d = asDate(s); const e = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0)); return e.toISOString().slice(0, 10); };

  FJ.statusOf = (it, todayStr) => {
    const t = todayStr || FJ.todayIST();
    const out = {key: 'unknown', open: false, headline: '', sub: '', days: null};
    if (it.stage === 'update') {
      return {...out, key: 'update', headline: 'Update for applicants', sub: 'Interview call, list, result or change of date: not a new opening'};
    }
    const walk = it.lastDateFrom === 'interview';
    if (it.lastDate) {
      const d = Math.round(dnum(it.lastDate) - dnum(t));
      out.days = d;
      const when = FJ.fmtDay(it.lastDate);
      if (d < 0) return {...out, key: 'closed', headline: walk ? 'Walk-in is over' : 'Closed', sub: (walk ? 'walk-in was on ' : 'last date was ') + fmt(it.lastDate)};
      if (d === 0) return {...out, key: 'today', open: true, headline: walk ? 'Walk-in interview today' : 'Last day today', sub: when};
      const about = it.lastDateEst ? 'about ' : '';
      if (walk) out.headline = 'Walk-in interview in ' + about + plural(d, 'day');
      else if (d <= 7) out.headline = 'Closing soon: ' + about + plural(d, 'day') + ' left';
      else out.headline = 'Open for ' + about + plural(d, 'more day', 'more days');
      out.sub = it.lastDateEst ? 'apply within ' + it.lastDateEst + ' days of the notice dated ' + fmt(it.noticeDate) + ' (about ' + fmt(it.lastDate) + ')'
        : (walk ? 'walk-in on ' : 'last date ') + when;
      return {...out, key: d <= 7 ? 'soon' : 'open', open: true};
    }
    const nd = it.noticeDate;
    if (nd) {
      const ndEnd = it.noticeDatePrec === 'month' ? endOfMonth(nd) : nd;
      const age = Math.max(0, Math.round(dnum(t) - dnum(ndEnd)));
      const dated = (it.noticeDatePrec === 'month' ? 'notice from ' : 'notice dated ') + FJ.noticeDateText(it);
      if (it.rolling && age <= 365) return {...out, key: 'rolling', open: true, headline: 'Open: rolling advertisement', sub: dated + ' · no fixed last date'};
      if (age <= FJ.RECENT_DAYS) return {...out, key: 'recent', open: true, headline: 'Probably open', sub: 'no last date found · ' + dated + (it.noticeDatePrec === 'month' ? '' : ' (' + plural(age, 'day') + ' ago)')};
      return {...out, key: 'old', headline: 'Probably closed', sub: dated + ' · no last date found'};
    }
    if (it.rolling) return {...out, key: 'rolling', open: true, headline: 'Open: rolling advertisement', sub: 'no fixed last date'};
    if (it.yearHint && it.yearHint < Number(t.slice(0, 4))) return {...out, key: 'old', headline: 'Probably closed', sub: 'notice from ' + it.yearHint + ' · no last date found'};
    if (!it.baseline && it.firstSeen && dnum(t) - dnum(it.firstSeen) <= 30) {
      return {...out, key: 'unknown-new', open: true, headline: 'Last date not found', sub: 'appeared on the official page on ' + fmt(it.firstSeen) + ' · open the notice to check'};
    }
    return {...out, key: 'unknown', headline: 'Date not known', sub: 'no date found in the notice · open it to check'};
  };
  // "Open now": a last date still ahead; or recent / rolling and still listed on the official page.
  FJ.isOpen = (it) => ['open', 'soon', 'today'].includes(it._st.key) || (it._st.open && it.listed !== false && !!it.listed);
  FJ.isNew = (it, days) => {
    const t = FJ.todayIST();
    if (it.noticeDate && it.noticeDatePrec !== 'month') return dnum(t) - dnum(it.noticeDate) <= (days || 7) && dnum(t) - dnum(it.noticeDate) >= -3;
    return !it.noticeDate && !it.baseline && !!it.firstSeen && dnum(t) - dnum(it.firstSeen) <= (days || 7);
  };
  FJ.sortDate = (it) => it.noticeDate || (it.baseline ? '' : it.firstSeen || '');

  // ------------------------------------------------------------ my list (saved in this browser)
  const MKEY = 'fjt-mine-v2';
  let mine = FJ.store.get(MKEY, null);
  if (!mine) {
    mine = {};
    const old = FJ.store.get('faculty-tracker-status-v1', {});
    Object.entries(old || {}).forEach(([id, s]) => { mine[id] = {s: s, at: FJ.todayIST()}; });
    FJ.store.set(MKEY, mine);
  }
  FJ.MINE_STATES = ['Interested', 'Applied', 'Interview', 'Not eligible', 'Not for me'];
  FJ.mine = {
    get: (id) => mine[id] || null,
    all: () => mine,
    count: (s) => Object.values(mine).filter((m) => (s ? m.s === s : m.s && m.s !== 'Not for me')).length,
    set(it, patch) {
      const cur = mine[it.id] || {at: FJ.todayIST()};
      const next = {...cur, ...patch, t: it.title, src: it.source, u: it.url, d: it.lastDate || '', st: it.state};
      if (!next.s && !next.n) delete mine[it.id]; else mine[it.id] = next;
      FJ.store.set(MKEY, mine);
      document.dispatchEvent(new CustomEvent('fj:mine'));
    },
    replace(obj) { mine = obj || {}; FJ.store.set(MKEY, mine); document.dispatchEvent(new CustomEvent('fj:mine')); },
  };

  // ------------------------------------------------------------ who runs it
  const FUND = FJ.FUND = {govt: 'Government', aided: 'Govt-aided', private: 'Private', unknown: 'Govt/aided/private not stated'};
  const SELF_FIN = /self[\s-]*financ|un-?aided|self[\s-]*supporting/i;
  FJ.selfFinancing = (it) => SELF_FIN.test([it.title, it.excerpt || '', (it.basis || []).join(' ')].join(' '));

  // ------------------------------------------------------------ links that open a GitHub issue to report a problem
  FJ.reportUrl = (title, body) => FJ.REPO_URL + '/issues/new?title=' + encodeURIComponent(title) + '&body=' + encodeURIComponent(body);

  // ------------------------------------------------------------ one notice as a card
  FJ.statusLine = (it, cls) => {
    const st = it._st;
    const p = el('p', 'status s-' + st.key + (cls ? ' ' + cls : ''));
    const dot = el('span', 'dot'); dot.setAttribute('aria-hidden', 'true');
    p.append(dot, el('b', '', st.headline));
    if (st.sub) p.append(el('span', 'sub', st.sub));
    return p;
  };
  function fact(dl, k, v) {
    if (!v) return;
    const w = el('div');
    w.append(el('dt', '', k));
    const dd = el('dd');
    if (v instanceof Node) dd.append(v); else dd.textContent = v;
    w.append(dd);
    dl.append(w);
  }
  FJ.card = (it, opts) => {
    opts = opts || {};
    const st = it._st;
    const c = el('article', 'job s-' + st.key);
    const head = el('div', 'head');
    const chips = el('div', 'chips');
    if (FJ.isNew(it, 7) && st.key !== 'closed' && st.key !== 'old') chips.append(el('span', 'chip new', 'NEW'));
    if (it.verified) chips.append(el('span', 'chip ver', 'Checked by hand'));
    if (it.fund) chips.append(el('span', 'chip ' + it.fund, FUND[it.fund]));
    if (it.type) chips.append(el('span', 'chip out', it.type));
    (it.basis || []).filter((b) => b !== 'Self-financing' && b !== 'Aided post').slice(0, 2).forEach((b) => chips.append(el('span', 'chip out', b)));
    if (FJ.selfFinancing(it)) chips.append(el('span', 'chip sf', 'Self-financing post'));
    head.append(chips);
    c.append(head);
    const h = el('h3', 'title');
    const ta = FJ.link(it.title, it.url);
    if (ta) ta.title = it.title;
    h.append(ta || it.title);
    c.append(h);
    const inst = el('p', 'inst');
    inst.append(el('span', '', it.source || ''), el('span', 'where', ' · ' + [it.district, it.state].filter(Boolean).join(', ')));
    c.append(inst);
    c.append(FJ.statusLine(it));
    const tags = el('div', 'chips');
    (it.posts || []).forEach((p) => tags.append(el('span', 'chip post', p)));
    const subj = it.subjects || [];
    subj.slice(0, 8).forEach((s) => tags.append(el('span', 'chip subj', s)));
    if (subj.length > 8) tags.append(el('span', 'chip out', '+' + (subj.length - 8) + ' more subjects'));
    if (!subj.length) tags.append(el('span', 'chip out', !it.analysed ? 'Subjects: not read yet' : it.textRead ? 'Subjects: not named' : it.kind === 'html' ? 'Subjects: see notice' : 'Subjects: couldn’t read notice'));
    if (tags.childElementCount) c.append(tags);
    const dl = el('dl', 'facts');
    const f = it.facts || {};
    const r = it.row || {};
    fact(dl, 'Last date', it.lastDate && it.lastDateFrom !== 'interview' ? fmt(it.lastDate) + (it.lastDateEst ? ' (estimate)' : '') : '');
    fact(dl, 'Walk-in / interview', it.interview ? fmt(it.interview) : r.interview ? fmt(r.interview) : '');
    fact(dl, 'Notice dated', FJ.noticeDateText(it));
    fact(dl, 'Advt. no.', f.advt || r.advt || '');
    fact(dl, 'Pay', f.pay || r.pay || '');
    fact(dl, 'Posts', f.nPosts ? String(f.nPosts) : (r.posts !== undefined && r.posts !== null ? String(r.posts) : ''));
    fact(dl, 'How to apply', (f.apply || []).join(', '));
    fact(dl, 'Hard copy by', r.hardCopy ? fmt(r.hardCopy) : '');
    if (dl.childElementCount) c.append(dl);
    // more details
    const det = el('details');
    det.append(el('summary', '', 'More details'));
    if (it.excerpt) det.append(el('p', '', '“' + it.excerpt + (it.excerpt.length >= 320 ? '…' : '') + '”'));
    if (r.notes) det.append(el('p', '', r.notes));
    if (f.categories) det.append(el('p', '', 'Categories mentioned: ' + f.categories.join(', ')));
    const how = [];
    if (it.lastDate) how.push('Last date ' + (FROM[it.lastDateFrom] || 'read from the notice') + '.');
    if (it.noticeDate) how.push('Notice date ' + (NOTICE_FROM[it.noticeDateFrom] || '') + '.');
    if (it.firstSeen) how.push('Our daily check first saw it on the official page on ' + fmt(it.firstSeen) + (it.baseline ? ' (it was already there when checks of that page began).' : '.'));
    if (it.ocr) how.push('The notice is a scan; its text was read by OCR.');
    if (how.length) det.append(el('p', '', how.join(' ')));
    if (it.also && it.also.length) {
      const p = el('p', '', 'Also listed at: ');
      it.also.forEach((a, i) => { if (i) p.append(' · '); p.append(FJ.link(a.source || 'link', a.url) || a.source); });
      det.append(p);
    }
    const rep = el('p');
    const ra = FJ.link('Report a wrong date or detail', FJ.reportUrl('Wrong detail: ' + (it.title || '').slice(0, 70),
      'Notice: ' + it.url + '\nInstitution: ' + it.source + '\nShown on the site: ' + st.headline + ' (' + st.sub + ')\n\nWhat is wrong:\n'));
    if (ra) rep.append(ra);
    det.append(rep);
    c.append(det);
    // actions
    const act = el('div', 'actions');
    const a1 = FJ.link('Open notice', it.url, 'btn primary small'); if (a1) act.append(a1);
    const a2 = it.doc ? FJ.link('Advertisement PDF', it.doc, 'btn small') : null; if (a2) act.append(a2);
    const a3 = it.page && it.page !== it.url ? FJ.link('Recruitment page', it.page, 'btn small') : null; if (a3) act.append(a3);
    if (f.applyUrl && f.applyUrl !== it.url) { const a4 = FJ.link('Apply link', f.applyUrl, 'btn small'); if (a4) act.append(a4); }
    if (st.open && it.lastDate) {
      const cal = el('button', 'btn small ghost', 'Add to calendar');
      cal.type = 'button';
      cal.addEventListener('click', () => FJ.downloadICS([it], 'last-date-' + it.id + '.ics'));
      act.append(cal);
    }
    act.append(el('span', 'spacer'));
    act.append(FJ.mineSelect(it));
    c.append(act);
    return c;
  };
  FJ.mineSelect = (it) => {
    const sel = el('select', 'mine');
    sel.append(new Option('☆ Add to my list', ''));
    FJ.MINE_STATES.forEach((s) => sel.append(new Option((s === 'Interested' ? '★ ' : '') + s, s)));
    const m = FJ.mine.get(it.id);
    sel.value = m && m.s ? m.s : '';
    sel.setAttribute('aria-label', 'My list status for ' + it.title);
    sel.addEventListener('change', () => { FJ.mine.set(it, {s: sel.value}); FJ.toast(sel.value ? 'Saved to My list: ' + sel.value : 'Removed from My list'); });
    return sel;
  };
  // a short row: date box, title, days left
  FJ.row = (it) => {
    const st = it._st;
    const r = el('div', 'row');
    const box = el('div', 'date s-' + st.key);
    if (it.lastDate) {
      const d = asDate(it.lastDate);
      box.append(el('b', '', String(d.getUTCDate())), el('span', '', d.toLocaleDateString('en-IN', {month: 'short', timeZone: 'UTC'})));
    } else box.append(el('span', '', '–'));
    const what = el('div', 'what');
    const a = FJ.link(it.title, it.url);
    what.append(a || el('span', '', it.title));
    what.append(el('p', '', [it.source, it.state].filter(Boolean).join(' · ') + ((it.subjects || []).length ? ' · ' + it.subjects.slice(0, 4).join(', ') : '')));
    const left = el('div', 'left');
    left.append(el('b', '', st.headline), el('span', 'muted', st.sub.split(' · ')[0]));
    r.append(box, what, left);
    return r;
  };

  // ------------------------------------------------------------ calendar file
  const icsEsc = (s) => String(s || '').replace(/\\/g, '\\\\').replace(/;/g, '\\;').replace(/,/g, '\\,').replace(/\n/g, '\\n');
  FJ.downloadICS = (items, name) => {
    const stamp = new Date().toISOString().replace(/[-:]/g, '').slice(0, 15) + 'Z';
    const lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//faculty-jobs-india//EN', 'CALSCALE:GREGORIAN'];
    let n = 0;
    items.forEach((it) => {
      if (!it.lastDate) return;
      const d = it.lastDate.replace(/-/g, '');
      const e = new Date(dnum(it.lastDate) * 86400000 + 86400000).toISOString().slice(0, 10).replace(/-/g, '');
      const what = it.lastDateFrom === 'interview' ? 'Walk-in' : 'Last date';
      lines.push('BEGIN:VEVENT', 'UID:' + it.id + '@faculty-jobs-india', 'DTSTAMP:' + stamp, 'DTSTART;VALUE=DATE:' + d, 'DTEND;VALUE=DATE:' + e,
        'SUMMARY:' + icsEsc(what + ': ' + (it.title || '').slice(0, 110) + ' (' + (it.source || '') + ')'),
        'DESCRIPTION:' + icsEsc(it.url), 'URL:' + icsEsc(it.url),
        'BEGIN:VALARM', 'TRIGGER:-P3D', 'ACTION:DISPLAY', 'DESCRIPTION:' + icsEsc(what + ' in 3 days'), 'END:VALARM', 'END:VEVENT');
      n++;
    });
    lines.push('END:VCALENDAR');
    if (!n) { FJ.toast('No last dates to add'); return; }
    const blob = new Blob([lines.join('\r\n') + '\r\n'], {type: 'text/calendar'});
    const a = el('a');
    a.href = URL.createObjectURL(blob); a.download = name || 'faculty-job-last-dates.ics';
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
    FJ.toast(plural(n, 'last date') + ' saved as a calendar file');
  };

  // ------------------------------------------------------------ filtering and sorting
  FJ.matches = (it, f) => {
    const m = FJ.mine.get(it.id);
    if (f.show === 'mine') { if (!m || !m.s) return false; }
    else if (!f.updates && it.stage === 'update') return false;
    if (f.states && f.states.length && !f.states.includes(it.state) && it.state !== 'All India') return false;
    if (f.district && it.district !== f.district) return false;
    if (f.src && it.source !== f.src) return false;
    if (f.type && it.type !== f.type) return false;
    if (f.fund && it.fund !== f.fund) return false;
    if (f.post && !(it.posts || []).includes(f.post) && !(f.unread && !it.textRead && !(it.posts || []).length)) return false;
    if (f.subjects && f.subjects.length) {
      const have = it.subjects || [];
      if (!f.subjects.some((s) => have.includes(s)) && !(f.unread && (!it.analysed || !it.textRead || !have.length))) return false;
    }
    const k = it._st.key;
    if (f.show === 'open' && !FJ.isOpen(it)) return false;
    if (f.show === 'soon' && !(['soon', 'today'].includes(k))) return false;
    if (f.show === 'dated' && !(['open', 'soon', 'today'].includes(k))) return false;
    if (f.show === 'new' && !(FJ.isNew(it, 7) && FJ.isOpen(it))) return false;
    if (f.show === 'closed' && !(['closed', 'old', 'unknown'].includes(k))) return false;
    if (f.q) {
      const words = f.q.toLowerCase().split(/\s+/).filter(Boolean);
      if (!words.every((w) => it._hay.includes(w))) return false;
    }
    return true;
  };
  FJ.sort = (rows, how) => {
    const byNew = (a, b) => FJ.sortDate(b).localeCompare(FJ.sortDate(a)) || (b.firstSeen || '').localeCompare(a.firstSeen || '') || (a.source || '').localeCompare(b.source || '');
    if (how === 'deadline') {
      const key = (it) => (it._st.days !== null && it._st.days >= 0 ? it._st.days : 1e6);
      return rows.sort((a, b) => key(a) - key(b) || byNew(a, b));
    }
    if (how === 'left') {
      const key = (it) => (it._st.days !== null && it._st.days >= 0 ? -it._st.days : 1e6);
      return rows.sort((a, b) => key(a) - key(b) || byNew(a, b));
    }
    if (how === 'name') return rows.sort((a, b) => (a.source || '').localeCompare(b.source || '') || byNew(a, b));
    return rows.sort(byNew);
  };

  // ------------------------------------------------------------ a dropdown with tick boxes
  FJ.multiSelect = (host, values, selected, placeholder, onChange) => {
    host.classList.add('multi');
    const btn = el('button');
    btn.type = 'button';
    btn.setAttribute('aria-haspopup', 'true');
    btn.setAttribute('aria-expanded', 'false');
    const pop = el('div', 'pop');
    pop.hidden = true;
    let chosen = new Set(selected || []);
    const search = values.length > 10 ? el('input') : null;
    if (search) { search.type = 'search'; search.placeholder = 'Find…'; search.setAttribute('aria-label', 'Find in ' + placeholder); pop.append(search); }
    const box = el('div');
    pop.append(box);
    const acts = el('div', 'acts');
    const clear = el('button', 'btn small ghost', 'Clear'); clear.type = 'button';
    const done = el('button', 'btn small primary', 'Done'); done.type = 'button';
    acts.append(clear, done);
    pop.append(acts);
    host.replaceChildren(btn, pop);
    const label = () => {
      const a = [...chosen];
      btn.textContent = !a.length ? placeholder : a.length <= 2 ? a.join(', ') : a.slice(0, 2).join(', ') + ' +' + (a.length - 2);
    };
    const draw = () => {
      const q = search ? search.value.trim().toLowerCase() : '';
      box.replaceChildren(...values.filter((v) => !q || v.toLowerCase().includes(q)).map((v) => {
        const l = el('label');
        const cb = el('input'); cb.type = 'checkbox'; cb.checked = chosen.has(v);
        cb.addEventListener('change', () => { if (cb.checked) chosen.add(v); else chosen.delete(v); label(); onChange([...chosen]); });
        l.append(cb, document.createTextNode(v));
        return l;
      }));
    };
    const open = (o) => { pop.hidden = !o; btn.setAttribute('aria-expanded', String(o)); if (o) { draw(); if (search) search.focus(); } };
    btn.addEventListener('click', () => open(pop.hidden));
    if (search) search.addEventListener('input', draw);
    clear.addEventListener('click', () => { chosen = new Set(); label(); draw(); onChange([]); });
    done.addEventListener('click', () => open(false));
    document.addEventListener('click', (e) => { if (!host.contains(e.target)) open(false); });
    host.addEventListener('keydown', (e) => { if (e.key === 'Escape') { open(false); btn.focus(); } });
    label();
    return {set(v) { chosen = new Set(v || []); label(); if (!pop.hidden) draw(); }, get: () => [...chosen]};
  };

  // the view chosen in site-config.json (shown on the Home page), as a link to the Jobs page
  FJ.viewUrl = (v, extra) => {
    const p = new URLSearchParams();
    if (v.states && v.states.length) p.set('state', v.states.join(','));
    if (v.subjects && v.subjects.length) p.set('subject', v.subjects.join(','));
    if (v.includeUnread !== false && v.subjects && v.subjects.length) p.set('unread', '1');
    Object.entries(extra || {}).forEach(([k, val]) => p.set(k, val));
    return 'jobs.html?' + p.toString();
  };
  FJ.checkedText = (checks) => {
    const parts = [];
    if (checks && checks.main) parts.push('GitHub check ' + fmt(checks.main.checkedDate));
    if (checks && checks.india) parts.push('India check ' + fmt(checks.india.checkedDate));
    return parts.length ? 'Last checked: ' + parts.join(' · ') : '';
  };
  FJ.fail = (host, err) => {
    host.replaceChildren(el('div', 'callout warn', 'The list could not be loaded (' + (err && err.message ? err.message : err) +
      '). If the site was just updated, the data is being rebuilt: try again in a few minutes.'));
  };
})();
