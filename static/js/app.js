/* ==========================================================================
   BookQuest front-end
   No framework, no build step. Progressive enhancement: every page works
   without JS, and these handlers make it feel instant.
   ========================================================================== */
(function () {
  'use strict';

  // ---------------------------------------------------------------- helpers

  const $  = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  /** Toast notification. Auto-dismisses. */
  function toast(message, kind = 'success') {
    const stack = $('#flash-stack');
    if (!stack) return;
    const el = document.createElement('div');
    el.className = `flash flash-${kind}`;
    el.textContent = message;
    stack.appendChild(el);
    setTimeout(() => {
      el.classList.add('is-leaving');
      el.addEventListener('animationend', () => el.remove());
    }, 3200);
  }

  /** POST/DELETE JSON, with unified error handling. */
  async function api(url, { method = 'POST', body } = {}) {
    const res = await fetch(url, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : undefined,
    });
    let data = {};
    try { data = await res.json(); } catch (_) { /* empty body */ }

    if (!res.ok) {
      if (res.status === 401) {
        toast(data.error || 'Sign in to do that.', 'error');
        setTimeout(() => { window.location.href = '/login'; }, 900);
      } else {
        toast(data.error || 'Something went wrong.', 'error');
      }
      throw new Error(data.error || res.statusText);
    }
    return data;
  }

  /** Close every open dropdown except the one passed in. */
  function closeDropdowns(except) {
    $$('.shelf-menu').forEach((menu) => {
      if (menu !== except) {
        menu.hidden = true;
        const trigger = menu.parentElement.querySelector('.shelf-trigger');
        if (trigger) trigger.setAttribute('aria-expanded', 'false');
      }
    });
    const userPanel = $('.usermenu-panel');
    if (userPanel && userPanel !== except) {
      userPanel.hidden = true;
      const btn = $('[data-usermenu]');
      if (btn) btn.setAttribute('aria-expanded', 'false');
    }
    // The language panel used to close only by pressing its own button
    // again, which on a phone reads as a stuck menu: you tap the page, the
    // panel stays, and it overlaps whatever you were aiming at.
    $$('.langmenu-panel').forEach((panel) => {
      if (panel === except) return;
      panel.hidden = true;
      const trigger = panel.parentElement.querySelector('[data-langmenu]');
      if (trigger) trigger.setAttribute('aria-expanded', 'false');
    });
  }

  document.addEventListener('click', (e) => {
    if (!e.target.closest('.shelf-picker') &&
        !e.target.closest('.usermenu') &&
        !e.target.closest('.langmenu')) {
      closeDropdowns();
    }
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { closeDropdowns(); closeModal(); clearSuggest(); }
  });

  // --------------------------------------------------------- search typeahead
  //
  // Two bugs made the old dropdown unclickable:
  //
  //   1. `blur` on the input fired on MOUSEDOWN, before the click completed.
  //      The handler ran hideSuggest(), which did `innerHTML = ''` and destroyed
  //      the anchor. mouseup then landed on nothing, so no click event was ever
  //      synthesised. A 160ms setTimeout masked it for fast clicks and failed
  //      for slow ones - the worst kind of bug, intermittent by mouse speed.
  //
  //   2. Responses were applied in arrival order, so a slow request for
  //      "the alch" could overwrite the results for "the alchemist".
  //
  // Fixes: commit the selection on `mousedown` with preventDefault() so the
  // input never loses focus, and stamp every request with a sequence number.

  const searchForm  = $('.searchbar');
  const searchInput = $('#global-search');
  const suggestList = $('#suggest-list');

  const SUGGEST_DEBOUNCE = 300;   // ms
  const SUGGEST_MIN_CHARS = 2;

  let suggestIndex = -1;          // -1 = nothing highlighted
  let suggestTimer = null;
  let suggestAbort = null;
  let requestSeq = 0;             // monotonic; guards against out-of-order
  let appliedSeq = 0;             // highest seq whose response we rendered
  let suggestItems = [];
  let composing = false;          // IME composition in progress

  function hideSuggest() {
    if (!suggestList) return;
    suggestList.hidden = true;
    suggestIndex = -1;
    if (searchInput) {
      searchInput.setAttribute('aria-expanded', 'false');
      searchInput.removeAttribute('aria-activedescendant');
    }
  }

  function clearSuggest() {
    hideSuggest();
    if (suggestList) suggestList.innerHTML = '';
    suggestItems = [];
  }

  function highlight(next) {
    const options = $$('li', suggestList);
    if (!options.length) return;

    options.forEach((li) => {
      li.classList.remove('is-active');
      li.setAttribute('aria-selected', 'false');
    });

    suggestIndex = ((next % options.length) + options.length) % options.length;
    const active = options[suggestIndex];
    active.classList.add('is-active');
    active.setAttribute('aria-selected', 'true');
    // aria-activedescendant is how a screen reader follows the highlight
    // without focus ever leaving the input.
    searchInput.setAttribute('aria-activedescendant', active.id);
    active.scrollIntoView({ block: 'nearest' });
  }

  /** Commit a suggestion: fill the input and run the search immediately. */
  function commit(index) {
    const item = suggestItems[index];
    if (!item) return;
    searchInput.value = item.title;
    clearSuggest();
    searchForm.submit();
  }

  function renderSuggestions(items) {
    suggestItems = items;
    if (!items.length) { clearSuggest(); return; }

    suggestList.innerHTML = '';
    items.forEach((book, i) => {
      // Built with DOM APIs, not innerHTML: titles are third-party text.
      const li = document.createElement('li');
      li.id = 'suggest-opt-' + i;
      li.setAttribute('role', 'option');
      li.setAttribute('aria-selected', 'false');
      li.dataset.index = String(i);

      const img = document.createElement('img');
      img.src = book.thumbnail;
      img.alt = '';
      img.loading = 'lazy';

      const wrap = document.createElement('div');
      const title = document.createElement('div');
      title.className = 'suggest-title';
      title.textContent = book.title;

      const meta = document.createElement('div');
      meta.className = 'suggest-meta';
      meta.textContent = [book.authors, book.year].filter(Boolean).join(' · ');

      wrap.append(title, meta);
      li.append(img, wrap);
      suggestList.append(li);
    });

    suggestList.hidden = false;
    suggestIndex = -1;
    searchInput.setAttribute('aria-expanded', 'true');
    searchInput.removeAttribute('aria-activedescendant');
  }

  async function fetchSuggestions(query, seq) {
    if (suggestAbort) suggestAbort.abort();
    suggestAbort = new AbortController();
    try {
      const res = await fetch('/api/suggest?q=' + encodeURIComponent(query),
                              { signal: suggestAbort.signal });
      const data = await res.json();
      // Discard a stale response: a slower earlier request must never
      // overwrite the results of a newer one.
      if (seq < appliedSeq) return;
      appliedSeq = seq;
      renderSuggestions(data.suggestions || []);
    } catch (_) {
      /* aborted, offline, or malformed: leave the dropdown as it is */
    }
  }

  if (searchInput && suggestList && searchForm) {
    // IME composition. Typing Devanagari on an Android/Windows IME fires
    // `input` for every intermediate keystroke while the candidate is still
    // being composed - "क" then "को" then "कोई" - and each of those was a
    // wasted request whose results flashed and vanished. Worse, on some IMEs
    // the intermediate buffer is not valid text to search at all.
    //
    // So: suppress requests between compositionstart and compositionend, then
    // fire once with the committed string.
    searchInput.addEventListener('compositionstart', () => {
      composing = true;
      clearTimeout(suggestTimer);
    });

    searchInput.addEventListener('compositionend', () => {
      composing = false;
      queueSuggest();
    });

    function queueSuggest() {
      clearTimeout(suggestTimer);
      const query = searchInput.value.trim();
      // Devanagari is information-dense: two characters is often a whole word,
      // so the Latin minimum would delay Hindi suggestions unnecessarily.
      const min = /[\u0900-\u097F]/.test(query) ? 1 : SUGGEST_MIN_CHARS;
      if (query.length < min) { clearSuggest(); return; }
      const seq = ++requestSeq;
      suggestTimer = setTimeout(() => fetchSuggestions(query, seq),
                                SUGGEST_DEBOUNCE);
    }

    searchInput.addEventListener('input', (e) => {
      // `isComposing` covers browsers that fire input during composition
      // without having fired compositionstart first.
      if (composing || (e && e.isComposing)) return;
      queueSuggest();
    });

    // mousedown + preventDefault: the input keeps focus, so `blur` never fires
    // and nothing can tear the list down before we read the selection.
    suggestList.addEventListener('mousedown', (e) => {
      const li = e.target.closest('li');
      if (!li) return;
      e.preventDefault();
      commit(Number(li.dataset.index));
    });

    // Pointer highlight tracks the mouse, for consistency with the keyboard.
    suggestList.addEventListener('mouseover', (e) => {
      const li = e.target.closest('li');
      if (li) highlight(Number(li.dataset.index));
    });

    searchInput.addEventListener('keydown', (e) => {
      // While an IME candidate window is open, Enter and the arrow keys belong
      // to the IME, not to us. Intercepting them would eat the user's
      // character selection.
      if (composing || e.isComposing) return;
      const open = !suggestList.hidden && suggestItems.length > 0;

      if (e.key === 'ArrowDown') {
        if (!open) return;
        e.preventDefault();
        highlight(suggestIndex + 1);
      } else if (e.key === 'ArrowUp') {
        if (!open) return;
        e.preventDefault();
        highlight(suggestIndex - 1);
      } else if (e.key === 'Enter') {
        // Only intercept Enter when something is highlighted; otherwise let
        // the form submit the raw query as usual.
        if (open && suggestIndex >= 0) {
          e.preventDefault();
          commit(suggestIndex);
        } else {
          clearSuggest();
        }
      } else if (e.key === 'Escape') {
        if (open) e.stopPropagation();
        clearSuggest();
      } else if (e.key === 'Tab') {
        clearSuggest();
      }
    });

    // Genuine focus loss (tab away, click elsewhere) still closes the list.
    // Safe now: selection commits on mousedown, so this cannot race it.
    searchInput.addEventListener('blur', () => clearSuggest());

    document.addEventListener('mousedown', (e) => {
      if (!e.target.closest('.searchbar')) clearSuggest();
    });
  }

  // "/" focuses search, the way a reader would expect.
  document.addEventListener('keydown', (e) => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
    if (e.key === '/' && !typing && searchInput) {
      e.preventDefault();
      searchInput.focus();
    }
  });

  // ------------------------------------------------------------ shelf picker

  document.addEventListener('click', async (e) => {
    const trigger = e.target.closest('.shelf-trigger');
    if (trigger) {
      const menu = trigger.parentElement.querySelector('.shelf-menu');
      const willOpen = menu.hidden;
      closeDropdowns(willOpen ? menu : null);
      menu.hidden = !willOpen;
      trigger.setAttribute('aria-expanded', String(willOpen));
      return;
    }

    const option = e.target.closest('.shelf-menu button');
    if (!option) return;

    const picker = option.closest('.shelf-picker');
    const volumeId = picker.dataset.volume;
    const shelf = option.dataset.shelf;
    const label = picker.querySelector('.shelf-trigger');

    option.disabled = true;
    try {
      if (shelf === 'remove') {
        await api(`/api/shelf/${encodeURIComponent(volumeId)}`, { method: 'DELETE' });
        toast('Removed from your shelves.');
        const row = picker.closest('.lib-row');
        if (row) { row.style.opacity = '0'; setTimeout(() => row.remove(), 200); }
        else { label.textContent = 'Add to shelf'; }
      } else {
        const data = await api('/api/shelf', { body: { volume_id: volumeId, shelf } });
        toast(data.message);
        label.textContent = data.label;
        markShelved(picker, data.shelf, data.label);
      }
      picker.querySelector('.shelf-menu').hidden = true;
      label.setAttribute('aria-expanded', 'false');
    } finally {
      option.disabled = false;
    }
  });

  /** Reflect the new shelf on the card without a page reload. */
  function markShelved(picker, shelf, label) {
    picker.querySelectorAll('.shelf-menu button').forEach((b) => {
      b.classList.toggle('is-current', b.dataset.shelf === shelf);
    });

    const card = picker.closest('.card');
    if (!card) return;
    const cover = card.querySelector('.card-cover');
    if (!cover) return;

    let badge = cover.querySelector('.shelf-badge');
    if (!badge) {
      badge = document.createElement('span');
      cover.appendChild(badge);
    }
    badge.className = `shelf-badge shelf-${shelf}`;
    badge.textContent = label;
  }

  // ---------------------------------------------------------- reading progress

  document.addEventListener('submit', async (e) => {
    const form = e.target.closest('.progress-form');
    if (!form) return;
    e.preventDefault();

    const volumeId = form.dataset.volume;
    const input = form.querySelector('input[name="current_page"]');
    const data = await api('/api/progress', {
      body: { volume_id: volumeId, current_page: input.value },
    });

    const scope = form.closest('.lib-row, .progress-panel, .detail-info') || document;
    const fill = scope.querySelector('.progress-fill');
    if (fill) fill.style.width = `${data.percent}%`;
    const pct = scope.querySelector('.pct');
    if (pct) pct.textContent = `${data.percent}%`;
    input.value = data.current_page;

    if (data.finished) {
      toast('Finished! Rate it to sharpen your recommendations.');
      setTimeout(() => window.location.reload(), 1200);
    } else {
      toast(`Saved — ${data.percent}% through.`);
    }
  });

  // ------------------------------------------------------------ star ratings

  $$('.star-input').forEach((group) => {
    const buttons = $$('button', group);
    const container = group.closest('[data-volume]');

    const paint = (upto, className) => {
      buttons.forEach((b, i) => b.classList.toggle(className, i < upto));
    };

    buttons.forEach((btn, i) => {
      btn.addEventListener('mouseenter', () => paint(i + 1, 'is-preview'));
      btn.addEventListener('click', async () => {
        const rating = Number(btn.dataset.value);
        await api('/api/review', {
          body: { volume_id: container.dataset.volume, rating },
        });
        buttons.forEach((b, j) => {
          b.classList.toggle('is-on', j < rating);
          b.setAttribute('aria-checked', String(j === rating - 1));
        });
        toast(`Rated ${rating}/5 — recommendations updated.`);
      });
    });

    group.addEventListener('mouseleave', () => paint(0, 'is-preview'));
  });

  // ------------------------------------------------------------ save review

  const saveReview = $('[data-save-review]');
  if (saveReview) {
    saveReview.addEventListener('click', async () => {
      const panel = saveReview.closest('.review-panel');
      const active = $$('.star-input button.is-on', panel).length;
      await api('/api/review', {
        body: {
          volume_id: panel.dataset.volume,
          rating: active || null,
          review: panel.querySelector('.review-text').value,
        },
      });
      toast('Review saved.');
    });
  }

  // -------------------------------------------------------------- yearly goal

  const goalForm = $('.goal-form');
  if (goalForm) {
    goalForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const value = goalForm.querySelector('input').value;
      await api('/api/goal', { body: { goal: value } });
      toast('Goal updated.');
      setTimeout(() => window.location.reload(), 600);
    });
  }

  // ------------------------------------------------------- "why this?" modal

  const modal = $('#why-modal');
  const whyBody = $('#why-body');
  const whyTitle = $('#why-title');

  function closeModal() { if (modal) modal.hidden = true; }

  if (modal) {
    modal.addEventListener('click', (e) => {
      if (e.target === modal || e.target.closest('[data-close-modal]')) closeModal();
    });
  }

  document.addEventListener('click', async (e) => {
    const btn = e.target.closest('[data-why]');
    if (!btn || !modal) return;

    whyBody.textContent = 'Working it out…';
    modal.hidden = false;

    let data;
    try {
      const res = await fetch(`/api/why/${encodeURIComponent(btn.dataset.why)}`);
      if (res.status === 401) {
        whyBody.textContent = 'Sign in to see your personal score breakdown.';
        return;
      }
      data = await res.json();
    } catch (_) {
      whyBody.textContent = 'Could not load the breakdown right now.';
      return;
    }

    whyTitle.textContent = `${data.match}% match`;
    whyBody.innerHTML = '';

    const intro = document.createElement('p');
    intro.className = 'muted';
    intro.textContent = `How "${data.title}" scored against your taste profile.`;
    whyBody.appendChild(intro);

    (data.signals || []).forEach((sig) => {
      const row = document.createElement('div');
      row.className = 'signal-row';

      const name = document.createElement('div');
      name.className = 'signal-name';
      name.textContent = sig.name;
      const weight = document.createElement('div');
      weight.className = 'signal-weight';
      weight.textContent = `${sig.weight}% of score`;
      name.appendChild(weight);

      const track = document.createElement('div');
      track.className = 'bar-track';
      const fill = document.createElement('div');
      fill.className = 'bar-fill';
      fill.style.width = `${sig.score}%`;
      track.appendChild(fill);

      const value = document.createElement('div');
      value.className = 'muted';
      value.textContent = `${sig.score}`;

      row.append(name, track, value);
      whyBody.appendChild(row);
    });
  });

  // ------------------------------------------------------------ misc toggles

  const userBtn = $('[data-usermenu]');
  if (userBtn) {
    userBtn.addEventListener('click', () => {
      const panel = $('.usermenu-panel');
      const willOpen = panel.hidden;
      closeDropdowns(willOpen ? panel : null);
      panel.hidden = !willOpen;
      userBtn.setAttribute('aria-expanded', String(willOpen));
    });
  }

  $$('[data-expand]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = document.getElementById(btn.dataset.expand);
      const open = target.classList.toggle('is-open');
      target.classList.toggle('clamped', !open);
      btn.textContent = open ? 'Show less' : 'Read more';
    });
  });

  // ------------------------------------------------- readable alternatives
  //
  // A metadata-only record does not mean no copy exists. "History in Fiction"
  // (1907) reports viewability=NO_PAGES on Google, yet the Internet Archive
  // holds a complete scan. Loaded on demand because it runs a second federated
  // search and most visitors never ask for it.

  const findBtn = $('[data-find-alternatives]');
  if (findBtn) {
    findBtn.addEventListener('click', async () => {
      const panel = findBtn.closest('.avail-panel');
      const out = $('.avail-results', panel);
      const volumeId = panel.dataset.volume;

      findBtn.disabled = true;
      findBtn.textContent = 'Searching other sources…';
      out.hidden = false;
      out.textContent = '';

      let data;
      try {
        const res = await fetch('/api/alternatives/' + encodeURIComponent(volumeId));
        data = await res.json();
      } catch (_) {
        out.textContent = 'Could not reach the other sources just now.';
        findBtn.disabled = false;
        findBtn.textContent = 'Try again';
        return;
      }

      const items = (data && data.alternatives) || [];
      findBtn.hidden = true;

      if (!items.length) {
        out.textContent =
          'No readable or borrowable copy found on any source we searched.';
        return;
      }

      const list = document.createElement('ul');
      list.className = 'avail-list';

      items.forEach((alt) => {
        const li = document.createElement('li');

        const link = document.createElement('a');
        // Readable copies go straight to the reader; borrowable ones to the
        // detail page, where the link out to the lender lives.
        link.href = alt.is_readable ? alt.read_path : alt.detail_path;
        link.textContent = alt.title;
        li.appendChild(link);

        const meta = document.createElement('span');
        meta.className = 'avail-meta muted';
        meta.textContent = [alt.authors, alt.year].filter(Boolean).join(' · ');
        li.appendChild(meta);

        const tag = document.createElement('span');
        tag.className = 'src-chip access-' + alt.access_level;
        tag.textContent = alt.access_label;
        li.appendChild(tag);

        list.appendChild(li);
      });

      out.appendChild(list);
    });
  }

  // ------------------------------------------------------------------ reader

  const readerBody = $('#reader-body');

  // Font size persists across pages and books; a reader who sized up once
  // should not have to do it again on page two.
  const FONT_STEPS = ['0.95rem', '1.075rem', '1.2rem', '1.35rem', '1.5rem'];
  let fontIndex = Number(localStorage.getItem('bq-reader-font'));
  if (!Number.isInteger(fontIndex) || fontIndex < 0 || fontIndex >= FONT_STEPS.length) {
    fontIndex = 1;
  }

  function applyFont() {
    document.documentElement.style.setProperty('--reader-font', FONT_STEPS[fontIndex]);
    localStorage.setItem('bq-reader-font', String(fontIndex));
  }
  if ($('[data-font-step]')) applyFont();

  $$('[data-font-step]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const step = Number(btn.dataset.fontStep);
      fontIndex = Math.min(FONT_STEPS.length - 1, Math.max(0, fontIndex + step));
      applyFont();
    });
  });

  if (readerBody) {
    // Report position once, on arrival. Doing it on scroll would mean a write
    // per frame, and page granularity is all the progress table stores anyway.
    const page = Number(readerBody.dataset.page);
    const pageCount = Number(readerBody.dataset.pageCount);
    if (pageCount > 0) {
      fetch('/api/read-progress', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          volume_id: readerBody.dataset.volume,
          page: page,
          page_count: pageCount,
        }),
      }).catch(() => { /* not shelved, or signed out: nothing to record */ });
    }

    // Left/right arrows page through, matching the on-screen buttons.
    document.addEventListener('keydown', (e) => {
      const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
      if (typing) return;
      if (e.key === 'ArrowRight') {
        const next = $('a[rel="next"]');
        if (next) next.click();
      } else if (e.key === 'ArrowLeft') {
        const prev = $('a[rel="prev"]');
        if (prev) prev.click();
      }
    });
  }


  // ==========================================================================
  // Theme toggle
  // --------------------------------------------------------------------------
  // The palette already had a full dark theme, but it followed the OS and
  // nothing else - a reader on a light laptop at midnight had no way to dim
  // it. `data-theme` on <html> overrides the media query; base.html applies
  // the saved value before first paint so there is no flash.
  // ==========================================================================

  const THEME_KEY = 'bq-theme';

  function currentTheme() {
    const explicit = document.documentElement.getAttribute('data-theme');
    if (explicit) return explicit;
    return window.matchMedia('(prefers-color-scheme: dark)').matches
      ? 'dark' : 'light';
  }

  $$('[data-theme-toggle]').forEach((btn) => {
    btn.setAttribute('aria-pressed', currentTheme() === 'dark' ? 'true' : 'false');
    btn.addEventListener('click', () => {
      const next = currentTheme() === 'dark' ? 'light' : 'dark';
      document.documentElement.setAttribute('data-theme', next);
      try { localStorage.setItem(THEME_KEY, next); } catch (e) { /* private mode */ }
      btn.setAttribute('aria-pressed', next === 'dark' ? 'true' : 'false');
    });
  });

  // If the reader never chose, keep following the OS as it changes.
  try {
    window.matchMedia('(prefers-color-scheme: dark)')
      .addEventListener('change', () => {
        let saved = null;
        try { saved = localStorage.getItem(THEME_KEY); } catch (e) { /* ignore */ }
        if (!saved) document.documentElement.removeAttribute('data-theme');
      });
  } catch (e) { /* older browsers: no listener, no problem */ }

  // ==========================================================================
  // Language menu
  // ==========================================================================

  $$('[data-langmenu]').forEach((btn) => {
    const panel = btn.nextElementSibling;
    if (!panel) return;
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const open = !panel.hidden;
      closeDropdowns(open ? null : panel);
      panel.hidden = open;
      btn.setAttribute('aria-expanded', open ? 'false' : 'true');
    });
  });

  // ==========================================================================
  // Sticky-bar height
  // --------------------------------------------------------------------------
  // The bar is one row wide and two rows tall on a phone, and the second row
  // grows if the font scales up, so the offset cannot be a constant. The
  // reader toolbar, in-page anchors and the drawer's top padding all read
  // --topbar-h; this keeps it honest.
  // ==========================================================================

  const topbar = $('.topbar');

  function measureTopbar() {
    if (!topbar) return;
    const h = Math.round(topbar.getBoundingClientRect().height);
    if (h > 0) document.documentElement.style.setProperty('--topbar-h', h + 'px');
  }

  measureTopbar();
  window.addEventListener('resize', measureTopbar);
  window.addEventListener('orientationchange', measureTopbar);
  // Webfonts land after first paint and can add a pixel or two to the bar.
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(measureTopbar).catch(() => { /* ignore */ });
  }

  // ==========================================================================
  // Mobile navigation drawer
  // --------------------------------------------------------------------------
  // The hamburger has been in base.html since the first version with no
  // handler and `display:none` at every width, so on a phone it did nothing
  // at all while the nav links stayed inline and crowded the header. This is
  // the behaviour that markup always implied.
  // ==========================================================================

  const menuToggle = $('[data-mobilenav]');
  const scrim = $('[data-navclose]');

  function setNav(open) {
    document.body.classList.toggle('nav-open', open);
    if (menuToggle) menuToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (scrim) scrim.hidden = !open;
    // Stop the page scrolling behind the drawer, which otherwise looks
    // broken on iOS when you swipe.
    document.body.style.overflow = open ? 'hidden' : '';
  }

  if (menuToggle) {
    menuToggle.addEventListener('click', () => {
      setNav(!document.body.classList.contains('nav-open'));
    });
  }
  if (scrim) scrim.addEventListener('click', () => setNav(false));

  // Following a link inside the drawer should close it, otherwise it stays
  // open over the page that just loaded on a back-navigation.
  $$('.topnav a').forEach((a) => a.addEventListener('click', () => setNav(false)));

  // Opening any bar dropdown while the drawer is up would stack two overlays
  // on a 360px screen, so the drawer yields.
  $$('[data-theme-toggle], [data-langmenu], [data-usermenu]').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (document.body.classList.contains('nav-open')) setNav(false);
    });
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && document.body.classList.contains('nav-open')) {
      setNav(false);
      if (menuToggle) menuToggle.focus();
    }
  });

  // A resize past the breakpoint must clear the locked scroll, or a phone
  // rotated to landscape ends up with an unscrollable page.
  window.addEventListener('resize', () => {
    if (window.innerWidth > 720 && document.body.classList.contains('nav-open')) {
      setNav(false);
    }
  });

  // ==========================================================================
  // Navigation progress
  // --------------------------------------------------------------------------
  // Measured cold: /free ~3.4s, a book detail ~5.6s, because both wait on
  // remote sources. Nothing acknowledged the click, so the page looked
  // frozen and people clicked again. This only ever *indicates* progress -
  // it never blocks input and never claims a percentage it does not know.
  // ==========================================================================

  const progress = $('#route-progress');

  function startProgress() {
    if (!progress) return;
    progress.classList.remove('is-done');
    // Force a reflow so re-triggering the animation actually restarts it.
    void progress.offsetWidth;
    progress.classList.add('is-active');
  }

  function endProgress() {
    if (!progress) return;
    progress.classList.remove('is-active');
    progress.classList.add('is-done');
  }

  if (progress) {
    document.addEventListener('click', (e) => {
      const link = e.target.closest('a');
      if (!link) return;
      const href = link.getAttribute('href') || '';
      // Only same-document navigations that will actually replace the page.
      if (link.target === '_blank' || link.hasAttribute('download')) return;
      if (!href || href.startsWith('#') || href.startsWith('mailto:')
          || href.startsWith('tel:') || href.startsWith('javascript:')) return;
      if (link.origin && link.origin !== window.location.origin) return;
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
      startProgress();
    });

    $$('form').forEach((form) => {
      form.addEventListener('submit', () => {
        // The typeahead form submits normally; async forms handled elsewhere
        // call preventDefault, and a stray bar is cleared on pageshow anyway.
        startProgress();
      });
    });

    // Covers the back/forward cache: returning to a page must not leave the
    // bar mid-creep from the navigation that took you away.
    window.addEventListener('pageshow', endProgress);
    window.addEventListener('pagehide', endProgress);
  }

  // Auto-dismiss flashes rendered by Flask on page load.
  $$('#flash-stack .flash').forEach((el) => {
    setTimeout(() => {
      el.classList.add('is-leaving');
      el.addEventListener('animationend', () => el.remove());
    }, 4000);
  });
})();
