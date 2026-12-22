/* ==========================================================================
   SignCounter — kiosk frontend (vanilla ES2020, no build step, no libraries)
   ========================================================================== */
'use strict';

(function () {
  const SVG_NS = 'http://www.w3.org/2000/svg';

  // Tiny DOM helpers
  const $ = (id) => document.getElementById(id);

  function h(tag, attrs, ...children) {
    const el = document.createElement(tag);
    if (attrs) {
      for (const [key, value] of Object.entries(attrs)) {
        if (value === null || value === undefined || value === false) continue;
        if (key === 'class') el.className = value;
        else if (key === 'text') el.textContent = value;
        else if (key === 'dataset') Object.assign(el.dataset, value);
        else if (key.startsWith('on') && typeof value === 'function') el.addEventListener(key.slice(2), value);
        else if (value === true) el.setAttribute(key, '');
        else el.setAttribute(key, String(value));
      }
    }
    for (const child of children.flat()) {
      if (child === null || child === undefined || child === false) continue;
      el.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return el;
  }

  function icon(name, className) {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('class', className || 'ico');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    const use = document.createElementNS(SVG_NS, 'use');
    use.setAttribute('href', '#i-' + name);
    svg.append(use);
    return svg;
  }

  function pad2(n) {
    return String(n).padStart(2, '0');
  }

  function formatTimeLabel(date) {
    try {
      return new Intl.DateTimeFormat('en-US', { hour: 'numeric', minute: '2-digit' }).format(date);
    } catch (err) {
      return `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
    }
  }

  function makeVisitId() {
    const now = new Date();
    const stamp = `${now.getFullYear()}${pad2(now.getMonth() + 1)}${pad2(now.getDate())}`;
    const rand = Math.random().toString(36).slice(2, 6).toUpperCase().padEnd(4, 'X');
    return `SC-${stamp}-${rand}`;
  }

  function pct(score) {
    return Math.round(Math.max(0, Math.min(1, Number(score))) * 100);
  }

  function confidenceBadgeText(level, score) {
    if (score === null || score === undefined) return 'Confidence unavailable';
    if (level === 'high') return `High confidence · Score ${pct(score)}/100 (relative)`;
    if (level === 'medium') return `Medium confidence · Score ${pct(score)}/100 (relative)`;
    if (level === 'low') return `Low confidence · Score ${pct(score)}/100 (relative)`;
    return `Confidence · Score ${pct(score)}/100 (relative)`;
  }

  function shortConfidence(level, score) {
    if (score === null || score === undefined) return 'score n/a';
    return `Score ${pct(score)}/100 (relative)`;
  }

  const CONFIDENCE_HELP = 'Relative score from Sign-Speak (not a probability that the caption is correct).';

  function secondsLabel(ms) {
    return `${(Number(ms || 0) / 1000).toFixed(1)} s`;
  }

  function thresholds() {
    const t = (state.config && state.config.confidence_thresholds) || {};
    return {
      high: typeof t.high === 'number' ? t.high : 0.75,
      medium: typeof t.medium === 'number' ? t.medium : 0.6,
    };
  }

  function levelOf(score) {
    if (typeof score !== 'number' || Number.isNaN(score)) return 'unknown';
    const t = thresholds();
    if (score >= t.high) return 'high';
    if (score >= t.medium) return 'medium';
    return 'low';
  }

  // Offline DEMO re-check pairs measured from the live Gaze runs.
  // Used only when the re-check response is simulated and the source is a bundled sample.
  const DEMO_GAZE = {
    'clip-1': {
      text: "Hey, I'm confused. Can you help me?",
      confidence: 0.5823483142658843,
      segments: [
        { start: 0.30, end: 1.2, text: "Hey, I'm confused." },
        { start: 2.033, end: 2.133, text: 'Can you help me?' },
      ],
      processing_ms: 12000,
    },
    'clip-4': {
      text: 'My phone is dead. I need to charge it before I leave.',
      confidence: 0.9750163265744576,
      segments: [
        { start: 0.30, end: 1.867, text: 'My phone is dead.' },
        { start: 2.033, end: 3.867, text: 'I need to charge it before I leave.' },
      ],
      processing_ms: 13000,
    },
  };

  const MORE_WORDS_LOWER_SCORE_NOTE =
    "More words, lower score: Sign-Speak's confidence is a relative score over segments, not a probability. Compare the words, not only the number.";

  // Badge for summary / JSON export turns that went through a Gaze re-check.
  const GAZE_RECHECK_BADGE = 'Double-checked with Gaze (×2.4)';

  const MODEL_NOTES = {
    'iris.5.glance': 'Balanced · 0.5 credits/min',
    'iris.5.gaze': 'Most detailed · 1.2 credits/min (2.4×)',
  };

  // Mode-aware wait copy. The live range matches the recorded live runs
  // (first translation 14.5–21.3 s, Gaze re-check 14.5–23.6 s).
  const LIVE_ETA_GAZE = 'about 15–25 s in our live tests';
  const LIVE_ETA_FIRST = '15–25 s in our live tests';

  function isLiveMode() {
    return Boolean(state.config && state.config.live);
  }

  function firstTranslateEtaLine() {
    return isLiveMode()
      ? `Usually ${LIVE_ETA_FIRST} for a short clip. The caption appears here and stays until you ask again.`
      : 'DEMO PREVIEW — simulated on this device. No audio or video leaves your browser.';
  }

  function gazeBusyLine() {
    return isLiveMode()
      ? `Re-checking with Gaze… ${LIVE_ETA_GAZE}. Your first caption stays on screen.`
      : 'Re-checking with Gaze… simulated on this device. Your first caption stays on screen.';
  }

  function gazeOfferHintLine() {
    return isLiveMode()
      ? `One tap, once per capture · ${LIVE_ETA_GAZE} — your first caption stays on screen.`
      : 'One tap, once per capture · DEMO PREVIEW simulates the re-check on this device — your first caption stays on screen.';
  }

  // State
  const state = {
    config: null,
    theme: 'dark',
    model: 'iris.5.glance',
    entries: [],
    checkedIds: new Set(),
    visitId: makeVisitId(),
    lastPatient: null,
    lastPatientSource: null, // patientSource of the capture that produced lastPatient (binds the Gaze offer)
    lastStaff: null,
    busy: { translate: false, generate: false, repeatSign: false, escalate: false },
    patientSource: null, // {kind:'sample', clipId, title} | {kind:'file', file, name}
    escalation: null, // {phase:'busy'|'done'|'error', first:r1, second:r2|null, error?}
    translateToken: 0, // stale responses from an older capture are ignored
    summary: null,
    summaryToken: 0,
    selectedClipId: null,
    previewUrl: null,
    ttsSupported: false,
    offline: false, // offline / server-unreachable banner state
    camera: { stream: null, recorder: null, chunks: [], timer: null, autoStop: null, startedAt: 0 },
  };

  const PLACEHOLDER_PATIENT = 'Your caption will appear here in large text.';
  const PLACEHOLDER_STAFF = 'The signed reply and its large caption will appear here for the patient.';
  const DEFAULT_EMPTY_PATIENT =
    'Choose a sample clip, upload a video, or record a sign. The English caption appears here — big and high-contrast.';

  let avatarTemplate = null;
  let toastTimer = null;
  let mirrorTimer = null;
  // Control that started the request in flight. Disabling a focused control drops
  // focus to <body>, so this is put back when the busy state ends.
  let focusReturnTarget = null;

  // API wrapper
  async function api(path, options) {
    let res;
    try {
      res = await fetch(path, options || {});
    } catch (err) {
      // The request never reached the server (offline or server down).
      setOfflineUi(true);
      const error = new Error('Could not reach the SignCounter server. Check your connection and try again.');
      error.code = 'network_error';
      throw error;
    }
    let data = null;
    try {
      data = await res.json();
    } catch (err) {
      data = null;
    }
    if (!res.ok || !data || data.ok === false) {
      const detail = (data && data.error) || {};
      const error = new Error(detail.message || `Request failed (HTTP ${res.status}).`);
      error.code = detail.code || `http_${res.status}`;
      error.hint = detail.hint || '';
      throw error;
    }
    if (state.offline) setOfflineUi(false);
    return data;
  }

  // Offline banner and recovery
  function setOfflineUi(offline) {
    const next = Boolean(offline);
    if (state.offline === next) return;
    state.offline = next;
    const banner = $('offlineNotice');
    if (banner) banner.hidden = !next;
    const badge = $('modeBadge');
    if (badge) {
      const live = Boolean(state.config && state.config.live);
      if (next) {
        badge.dataset.mode = 'offline';
        if ($('modeBadgeText')) $('modeBadgeText').textContent = 'OFFLINE';
      } else {
        badge.dataset.mode = state.config ? state.config.mode : live ? 'live' : 'demo';
        if ($('modeBadgeText')) {
          $('modeBadgeText').textContent = state.config ? state.config.badge : 'DEMO PREVIEW';
        }
      }
    }
  }

  // Toast
  function toast(message) {
    const el = $('toast');
    el.textContent = message;
    el.classList.add('is-visible');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('is-visible'), 3400);
  }

  // Theme
  function setTheme(theme) {
    const next = theme === 'light' ? 'light' : 'dark';
    state.theme = next;
    document.documentElement.dataset.theme = next;
    const isLight = next === 'light';
    $('themeToggle').setAttribute('aria-pressed', String(isLight));
    $('themeToggle').setAttribute('aria-label', isLight ? 'Switch to dark theme' : 'Switch to light theme');
    $('themeLabel').textContent = isLight ? 'Dark' : 'Light';
    $('themeIconUse').setAttribute('href', isLight ? '#i-moon' : '#i-sun');
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', isLight ? '#F5F5F7' : '#07080B');
    try {
      localStorage.setItem('signcounter.theme', next);
    } catch (err) {
      /* storage can be blocked — theme still applies for this tab */
    }
  }

  function initTheme() {
    let saved = null;
    try {
      saved = localStorage.getItem('signcounter.theme');
    } catch (err) {
      saved = null;
    }
    let prefersLight = false;
    try {
      prefersLight = window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches;
    } catch (err) {
      prefersLight = false;
    }
    setTheme(saved || (prefersLight ? 'light' : 'dark'));
  }

  // Config-driven rendering
  function modelLabel(id) {
    const models = (state.config && state.config.translation_models) || [];
    const found = models.find((m) => m.id === id);
    return found ? found.label : id;
  }

  function applyConfig(cfg) {
    // mode badge + ribbon
    const badge = $('modeBadge');
    badge.dataset.mode = cfg.mode;
    $('modeBadgeText').textContent = cfg.badge;
    const notice = $('modeNotice');
    notice.dataset.mode = cfg.mode;
    $('modeNoticeText').textContent = cfg.notice;

    // avatar aside
    $('avatarAside').textContent = cfg.live
      ? `Sign-Speak avatar · ${cfg.slg_model}`
      : 'Simulated avatar · DEMO PREVIEW';

    // model selector
    const modelDefault = cfg.default_model || 'iris.5.glance';
    state.model = modelDefault;
    document.querySelectorAll('.segmented__btn').forEach((btn) => {
      const isActive = btn.dataset.model === state.model;
      btn.setAttribute('aria-pressed', String(isActive));
    });
    updateModelNote();

    // composer limit
    const input = $('staffInput');
    input.maxLength = cfg.max_text_chars || 500;
    updateComposer();

    // clips + phrases
    renderClips(cfg.samples || []);
    renderPhrases(cfg.quick_phrases || []);
    if (cfg.sample_attribution) $('clipsAttr').textContent = cfg.sample_attribution;

    // sample clips work in Demo Preview and in Live mode (uploaded for real recognition)
    // so nothing to disable here.

    const repeatHint = $('repeatSignHint');
    if (repeatHint) {
      // The signed repeat switch is ON by default for a Low caption.
      // Checking it makes no API call; the avatar is requested only when staff
      // actually tap "Please repeat slowly".
      repeatHint.textContent = cfg.live
        ? `On by default — asks the Sign-Speak avatar (${cfg.slg_model}) to sign it back`
        : 'On by default — DEMO PREVIEW shows a simulated signing avatar reply';
    }
  }

  function updateModelNote(shownModel) {
    // When the caption on screen came from a one-tap Gaze re-check, say so
    // under the model selector so it never looks like the selector is out of date.
    const shown = shownModel || state.model;
    if (shown !== state.model) {
      $('modelNote').textContent = `This caption used ${modelLabel(shown)} · the next capture starts on ${modelLabel(state.model)}`;
      return;
    }
    if (MODEL_NOTES[state.model]) {
      $('modelNote').textContent = MODEL_NOTES[state.model];
      return;
    }
    const models = (state.config && state.config.translation_models) || [];
    const found = models.find((m) => m.id === state.model);
    $('modelNote').textContent = found ? found.note : '';
  }

  function renderClips(samples) {
    const list = $('clipList');
    list.textContent = '';
    for (const clip of samples) {
      const btn = h(
        'button',
        {
          type: 'button',
          class: 'clip',
          'data-clip': clip.id,
          'aria-pressed': 'false',
          'aria-label': `Translate ${clip.title} — ${clip.caption_hint}`,
        },
        h(
          'span',
          { class: 'clip__thumb' },
          h('img', { src: clip.poster, alt: '', width: '320', height: '220', loading: 'lazy' }),
          h('span', { class: 'clip__play', 'aria-hidden': 'true' }, icon('play'))
        ),
        h(
          'span',
          { class: 'clip__meta' },
          h('span', { class: 'clip__title' }, clip.title),
          h('span', { class: 'clip__hint' }, clip.caption_hint)
        )
      );
      btn.addEventListener('click', () => onClipClick(clip, btn));
      list.append(btn);
    }
  }

  function renderPhrases(phrases) {
    const list = $('phraseList');
    list.textContent = '';
    for (const phrase of phrases) {
      const btn = h(
        'button',
        { type: 'button', class: 'phrase', 'data-phrase': phrase.id },
        h('span', { class: 'phrase__cat' }, `${phrase.category} · ${phrase.label}`),
        h('span', { class: 'phrase__text' }, phrase.text)
      );
      btn.addEventListener('click', () => onPhraseClick(phrase));
      list.append(btn);
    }
  }

  // Patient side — stage helpers
  function showPatientError(message) {
    $('patientErrorText').textContent = message;
    $('patientError').hidden = false;
  }

  function hidePatientError() {
    $('patientError').hidden = true;
  }

  function showStaffError(message) {
    $('staffErrorText').textContent = message;
    $('staffError').hidden = false;
  }

  function hideStaffError() {
    $('staffError').hidden = true;
  }

  function setPatientControlsDisabled(disabled) {
    document.querySelectorAll('#clipList .clip').forEach((btn) => {
      btn.disabled = disabled;
    });
    $('uploadBtn').disabled = disabled;
    $('recordBtn').disabled = disabled;
  }

  // Keyboard and switch users keep their place across a request: remember the
  // control that started it and restore focus once the controls are enabled
  // again, unless the flow has already moved focus somewhere on purpose.
  function rememberFocus(target) {
    focusReturnTarget = target && target.focus && !target.disabled ? target : null;
  }

  function restoreFocusAfterBusy() {
    const target = focusReturnTarget;
    focusReturnTarget = null;
    if (!target || !target.isConnected || target.disabled) return;
    const active = document.activeElement;
    if (active && active !== document.body && active !== document.documentElement) return;
    try {
      target.focus({ preventScroll: true });
    } catch (err) {
      /* focus is best effort */
    }
  }

  function focusTargetForSource(src) {
    if (!src) return null;
    if (src.kind === 'sample') {
      return document.querySelector(`#clipList .clip[data-clip="${src.clipId}"]`);
    }
    if (src.kind === 'file') {
      return /^recorded-sign-/.test(src.name || '') ? $('recordBtn') : $('uploadBtn');
    }
    return null;
  }

  function startPatientBusy(title, sub, eta) {
    $('patientBusyTitle').textContent = title;
    $('patientBusySub').textContent = sub;
    const etaEl = $('patientBusyEta');
    if (etaEl) {
      etaEl.textContent = eta || '';
      etaEl.hidden = !eta;
    }
    $('patientBusy').hidden = false;
    $('patientEmpty').hidden = true;
    $('patientStage').setAttribute('aria-busy', 'true');
  }

  function stopPatientBusy() {
    $('patientBusy').hidden = true;
    $('patientStage').setAttribute('aria-busy', 'false');
  }

  // A Low caption opens with "Also sign it for the patient" switched on, so the
  // signed "Please repeat slowly." reply is the default path for a patient whose
  // first language is ASL. Toggling the switch is local only (no API call); the
  // signing avatar is created when staff tap "Please repeat slowly".
  function resetRepeatSignDefault() {
    const toggle = $('repeatSignToggle');
    if (toggle) toggle.checked = true;
  }

  function resetPatientStage() {
    focusReturnTarget = null;
    state.lastPatient = null;
    state.lastPatientSource = null;
    state.patientSource = null;
    state.escalation = null;
    state.translateToken += 1;
    state.busy.escalate = false;
    state.busy.repeatSign = false;
    resetEscalationUi();
    // An in-flight Gaze re-check is cancelled by the token bump above, so its
    // finally block skips the re-enable; restore the capture controls here.
    setPatientControlsDisabled(false);
    $('patientStage').dataset.state = 'empty';
    $('patientStage').setAttribute('aria-busy', 'false');
    $('patientBusy').hidden = true;
    $('patientResultTop').hidden = true;
    $('patientMeta').hidden = true;
    $('patientJobChip').hidden = true;
    $('lowCallout').hidden = true;
    $('patientSimNote').hidden = true;
    $('patientError').hidden = true;
    if ($('patientRetryBtn')) $('patientRetryBtn').hidden = true;
    if ($('patientBusyEta')) $('patientBusyEta').hidden = true;
    updateModelNote();
    $('patientEmpty').hidden = false;
    $('patientEmptyText').textContent = DEFAULT_EMPTY_PATIENT;
    const caption = $('patientCaption');
    caption.textContent = PLACEHOLDER_PATIENT;
    caption.classList.add('is-placeholder');
    applyCaptionFit(caption, PLACEHOLDER_PATIENT);
    hidePatientPreview();
    hideRepeatSign();
    resetRepeatSignDefault();
    state.selectedClipId = null;
    document.querySelectorAll('#clipList .clip').forEach((btn) => btn.setAttribute('aria-pressed', 'false'));
  }

  function releasePreviewUrl(url) {
    if (!url) return;
    // Revoke after the media element has let go of the blob, so the browser
    // does not log an aborted blob request while tearing down the preview.
    setTimeout(() => {
      try {
        URL.revokeObjectURL(url);
      } catch (err) {
        /* object URL already revoked or invalid */
      }
    }, 400);
  }

  function hidePatientPreview() {
    const video = $('patientVideo');
    try {
      video.pause();
    } catch (err) {
      /* preview video not ready */
    }
    const hadBlob = Boolean(state.previewUrl);
    video.removeAttribute('src');
    video.removeAttribute('poster');
    video.hidden = true;
    video.muted = true;
    if (!hadBlob) {
      try {
        video.load();
      } catch (err) {
        /* preview reset is best effort */
      }
    }
    $('camPreview').hidden = true;
    $('camPreview').srcObject = null;
    $('patientPreview').hidden = true;
    if (state.previewUrl) {
      releasePreviewUrl(state.previewUrl);
      state.previewUrl = null;
    }
  }

  function showSamplePreview(clip) {
    const video = $('patientVideo');
    $('camPreview').hidden = true;
    $('camPreview').srcObject = null;
    // Pick a source the current browser can decode (H.264 mp4 on Safari, VP9 webm on Chromium).
    let canMp4 = '';
    try {
      canMp4 = video.canPlayType('video/mp4');
    } catch (err) {
      canMp4 = '';
    }
    video.poster = clip.poster;
    video.src = canMp4 ? clip.src_mp4 : clip.src_webm || clip.src_mp4;
    video.muted = true;
    video.hidden = false;
    $('patientPreviewTag').textContent = `${clip.title} · ${clip.caption_hint}`;
    $('patientPreview').hidden = false;
    try {
      const played = video.play();
      if (played && played.catch) played.catch(() => {});
    } catch (err) {
      /* preview is optional */
    }
  }

  function showUploadPreview(file) {
    const video = $('patientVideo');
    $('camPreview').hidden = true;
    if (state.previewUrl) {
      releasePreviewUrl(state.previewUrl);
    }
    state.previewUrl = URL.createObjectURL(file);
    video.removeAttribute('poster');
    video.src = state.previewUrl;
    video.muted = true;
    video.hidden = false;
    $('patientPreviewTag').textContent = `${file.name} · ${(file.size / (1024 * 1024)).toFixed(2)} MB`;
    $('patientPreview').hidden = false;
  }

  // Patient side — translation
  async function onClipClick(clip, btn) {
    if (state.busy.translate || state.busy.escalate) return;
    document.querySelectorAll('#clipList .clip').forEach((b) => b.setAttribute('aria-pressed', 'false'));
    btn.setAttribute('aria-pressed', 'true');
    state.selectedClipId = clip.id;
    state.patientSource = { kind: 'sample', clipId: clip.id, title: clip.title };
    state.escalation = null;
    hidePatientError();
    showSamplePreview(clip);
    await translateSample(clip);
  }

  async function translateSample(clip) {
    rememberFocus(focusTargetForSource(state.patientSource));
    const token = ++state.translateToken;
    state.escalation = null;
    $('escalateCard').hidden = true;
    state.busy.translate = true;
    setPatientControlsDisabled(true);
    startPatientBusy(
      `Translating ASL with ${modelLabel(state.model)}…`,
      'Uploading clip → reading signs → writing caption',
      firstTranslateEtaLine()
    );
    try {
      const resp = await api('/api/translate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ clip_id: clip.id, model: state.model }),
      });
      if (token !== state.translateToken) return;
      handleTranslateSuccess(resp);
    } catch (err) {
      if (token === state.translateToken) handleTranslateError(err);
    } finally {
      state.busy.translate = false;
      setPatientControlsDisabled(false);
      stopPatientBusy();
      if (token === state.translateToken) {
        if (state.lastPatient && !state.busy.escalate) renderEscalateOffer(state.lastPatient);
        restoreFocusAfterBusy();
      }
    }
  }

  async function translateUpload(file) {
    const token = ++state.translateToken;
    state.escalation = null;
    $('escalateCard').hidden = true;
    state.busy.translate = true;
    setPatientControlsDisabled(true);
    startPatientBusy(
      `Translating ASL with ${modelLabel(state.model)}…`,
      'Reading your clip → writing caption',
      firstTranslateEtaLine()
    );
    try {
      const form = new FormData();
      form.append('model', state.model);
      form.append('file', file, file.name);
      const resp = await api('/api/translate', { method: 'POST', body: form });
      if (token !== state.translateToken) return;
      handleTranslateSuccess(resp);
    } catch (err) {
      if (token === state.translateToken) handleTranslateError(err);
    } finally {
      state.busy.translate = false;
      setPatientControlsDisabled(false);
      stopPatientBusy();
      if (token === state.translateToken) {
        if (state.lastPatient && !state.busy.escalate) renderEscalateOffer(state.lastPatient);
        restoreFocusAfterBusy();
      }
    }
  }

  function handleFile(file, trigger) {
    if (state.busy.translate || state.busy.escalate) return;
    if (!file) return;
    const maxMb = (state.config && state.config.max_upload_mb) || 50;
    if (file.size === 0) {
      showPatientError('That video file is empty. Choose another video or tap a sample clip.');
      return;
    }
    if (file.size > maxMb * 1024 * 1024) {
      showPatientError(
        `This video is ${(file.size / (1024 * 1024)).toFixed(1)} MB. The limit is ${maxMb} MB — record a shorter clip or choose a smaller file.`
      );
      return;
    }
    hidePatientError();
    state.selectedClipId = null;
    state.escalation = null;
    state.patientSource = { kind: 'file', file, name: file.name || 'recorded-clip.webm' };
    document.querySelectorAll('#clipList .clip').forEach((b) => b.setAttribute('aria-pressed', 'false'));
    showUploadPreview(file);
    rememberFocus(trigger || focusTargetForSource(state.patientSource));
    translateUpload(file);
  }

  function handleTranslateSuccess(resp) {
    const r = resp.result;
    if (!r || !r.text) {
      showPatientError('Sign-Speak returned an empty caption. Please try again.');
      return;
    }
    state.lastPatient = r;
    state.lastPatientSource = state.patientSource;
    state.escalation = null;
    const now = new Date();
    state.entries.push({
      id: r.id,
      job_id: r.id || null,
      speaker: 'patient',
      kind: 'message',
      text: r.text,
      confidence: typeof r.confidence === 'number' ? r.confidence : null,
      model: r.model_alias || r.model || state.model,
      time: now.toISOString(),
      time_label: formatTimeLabel(now),
    });
    renderPatientResult(r);
    renderTimeline();
    if ($('ttsToggle').checked) speak(r.text, false);
  }

  function handleTranslateError(err) {
    let message = err && err.message ? err.message : 'Translation failed. Please try again.';
    if (err && err.hint) message += ` ${err.hint}`;
    showPatientError(message);
    // One tap to re-run the same capture after a failed request.
    if ($('patientRetryBtn')) $('patientRetryBtn').hidden = !state.patientSource;
    if (!state.lastPatient) {
      $('patientStage').dataset.state = 'empty';
      $('patientEmpty').hidden = false;
    }
  }

  // Retry the capture that just failed (sample clip or uploaded / recorded file).
  function retryPatientTranslation() {
    if (state.busy.translate || state.busy.escalate) return;
    const src = state.patientSource;
    if (!src) return;
    hidePatientError();
    if (src.kind === 'sample') {
      const clip = ((state.config && state.config.samples) || []).find((c) => c.id === src.clipId);
      if (!clip) {
        showPatientError('That sample clip is not available right now. Choose a sample clip or upload a video.');
        return;
      }
      translateSample(clip);
    } else if (src.kind === 'file' && src.file) {
      rememberFocus(focusTargetForSource(src));
      translateUpload(src.file);
    }
  }

  // Long replies step the caption size down in two stages so a multi-sentence
  // message stays a readable card instead of a wall of text. Short captions
  // keep the full display size.
  function applyCaptionFit(el, text) {
    const length = String(text || '').trim().length;
    if (length > 240) el.dataset.fit = 'xlong';
    else if (length > 110) el.dataset.fit = 'long';
    else delete el.dataset.fit;
  }

  function renderPatientResult(r) {
    const stage = $('patientStage');
    const caption = $('patientCaption');
    caption.classList.remove('is-placeholder');
    caption.textContent = r.text;
    applyCaptionFit(caption, r.text);
    stage.dataset.state = 'result';
    $('patientEmpty').hidden = true;
    $('patientResultTop').hidden = false;
    $('patientMeta').hidden = false;

    const score = typeof r.confidence === 'number' ? r.confidence : null;
    const level = score === null ? r.confidence_level || 'unknown' : levelOf(score);
    const badge = $('patientConfidence');
    badge.dataset.level = level;
    badge.textContent = confidenceBadgeText(level, score);
    badge.title = CONFIDENCE_HELP;

    const alias = r.model_alias || r.model || state.model;
    const modelChip = $('patientModelChip');
    modelChip.textContent = `Model · ${modelLabel(alias)}`;
    modelChip.title = r.model ? `Sign-Speak model: ${r.model}` : 'Recognition model';

    $('patientTimeChip').textContent = `Translated in ${secondsLabel(r.processing_ms)}`;
    const jobChip = $('patientJobChip');
    if (r.id) {
      jobChip.hidden = false;
      jobChip.textContent = `Job ${r.id}`;
      jobChip.title = `Sign-Speak job id: ${r.id}`;
    } else {
      jobChip.hidden = true;
    }
    hideRepeatSign();
    resetLowCopy();
    if ($('patientRetryBtn')) $('patientRetryBtn').hidden = true;
    $('compareCard').hidden = true;
    $('patientSimNote').hidden = !r.simulated;
    $('lowCallout').hidden = level !== 'low';
    // Every Low caption (Glance < 60) opens with the signed repeat switch ON.
    if (level === 'low') resetRepeatSignDefault();
    updateModelNote(alias);
    $('replayVoiceBtn').disabled = !state.ttsSupported;
    if (!state.ttsSupported) $('replayVoiceBtn').title = 'Speech voices are not available in this browser';
    renderEscalateOffer(r);
  }

  // Smart Escalate — Glance → 1-tap Gaze re-check, compare, still-low
  function resetLowCopy() {
    $('lowTitle').textContent = 'Low confidence — please repeat slowly';
    $('lowBody').textContent = 'Face the camera, sign one short sentence, and keep both hands in frame.';
  }

  // Low-state action hierarchy. While the Gaze re-check offer is on screen,
  // "Re-check with Gaze" is the single filled accent primary CTA and "Please repeat
  // slowly" is a quieter outline-danger secondary. When no offer is shown (a still-low
  // re-check, or a Low result that cannot be escalated), the repeat button becomes the
  // only filled red primary action.
  function setRepeatButtonTier(isPrimary) {
    const btn = $('repeatBtn');
    if (!btn) return;
    btn.classList.toggle('btn--warn', Boolean(isPrimary));
    btn.classList.toggle('btn--low-secondary', !isPrimary);
  }

  function resetEscalationUi() {
    const card = $('escalateCard');
    if (card) card.hidden = true;
    const compare = $('compareCard');
    if (compare) compare.hidden = true;
    if ($('escalateAnnounce')) $('escalateAnnounce').textContent = '';
    setRepeatButtonTier(false);
    if ($('escalateStatus')) $('escalateStatus').textContent = '';
    if ($('compareDelta')) $('compareDelta').textContent = '';
    if ($('compareNote')) $('compareNote').textContent = '';
    if ($('compareGlanceText')) $('compareGlanceText').textContent = '';
    if ($('compareGazeText')) $('compareGazeText').textContent = '';
    resetLowCopy();
  }

  function gazeCostLine(seconds) {
    const s = Number(seconds) || 0;
    const credits = s * 0.02;
    return `Gaze · 2.4× cost · ≈ ${credits.toFixed(3)} credits ($${(credits * 0.25).toFixed(3)}) for this ${s.toFixed(1)} s clip`;
  }

  function canEscalate(r) {
    if (!r) return false;
    if ((r.model_alias || r.model) !== 'iris.5.glance') return false;
    if (typeof r.confidence !== 'number' || r.confidence >= thresholds().high) return false;
    if (!state.patientSource) return false;
    // The offer belongs to the capture on screen: a new source (even one whose
    // translation just failed) never inherits the previous caption's offer.
    if (state.lastPatientSource !== state.patientSource) return false;
    if (state.escalation && state.escalation.second) return false;
    const models = (state.config && state.config.translation_models) || [];
    if (!models.some((m) => m.id === 'iris.5.gaze')) return false;
    return true;
  }

  function renderEscalateOffer(r, opts) {
    opts = opts || {};
    const card = $('escalateCard');
    if (!canEscalate(r)) {
      card.hidden = true;
      setRepeatButtonTier(true);
      return;
    }
    const level = levelOf(r.confidence);
    const busy = Boolean(opts.busy);
    const errorMessage =
      opts.error || (state.escalation && state.escalation.phase === 'error' ? state.escalation.error || '' : '');
    $('escalateTitle').textContent =
      level === 'low' ? 'Low confidence — try a closer re-check first' : 'Want a closer read on this caption?';
    $('escalateSub').textContent = 'Gaze reads the same clip in more detail (1.2 vs 0.5 credits/min).';
    $('escalateCost').textContent = gazeCostLine(r.usage_seconds);
    const btn = $('escalateBtn');
    btn.disabled = busy || state.busy.translate || state.busy.escalate;
    $('escalateBtnLabel').textContent = errorMessage
      ? 'Try Gaze re-check again'
      : 'Re-check with Gaze (higher detail · 2.4×)';
    const status = $('escalateStatus');
    if (busy) {
      status.textContent = gazeBusyLine();
    } else if (errorMessage) {
      status.textContent = `Gaze re-check failed: ${String(errorMessage).replace(/\.\s*$/, '')}. The first caption is still shown.`;
    } else {
      // Show the expected wait + one-tap-once rule before staff tap.
      status.textContent = gazeOfferHintLine();
    }
    card.hidden = false;
    setRepeatButtonTier(false);
  }

  function applyDemoGazeOverride(r, src) {
    if (!r || r.simulated !== true || !src || src.kind !== 'sample') return r;
    const table = DEMO_GAZE[src.clipId];
    if (!table) return r;
    const merged = Object.assign({}, r, table);
    merged.id = `demo_gaze_${Math.random().toString(36).slice(2, 12)}`.padEnd(21, '0');
    merged.confidence_level = levelOf(merged.confidence);
    merged.model = r.model || 'iris.5.gaze';
    merged.model_alias = r.model_alias || 'iris.5.gaze';
    merged.simulated = true;
    return merged;
  }

  async function onEscalateClick() {
    if (state.busy.translate || state.busy.escalate) return;
    const asc = state.escalation;
    const first = (asc && asc.first) || state.lastPatient;
    const src = state.patientSource;
    if (!first || !src) return;
    if (state.lastPatientSource !== src) return;
    if (!asc && !canEscalate(first)) return;
    rememberFocus($('escalateBtn'));
    const token = state.translateToken;
    state.busy.escalate = true;
    state.escalation = { phase: 'busy', first, second: null };
    renderEscalateOffer(first, { busy: true });
    setPatientControlsDisabled(true);
    startPatientBusy('Re-checking with Gaze…', 'Your first caption stays on screen.', isLiveMode() ? `Usually ${LIVE_ETA_GAZE}.` : '');
    try {
      let resp;
      if (src.kind === 'sample') {
        resp = await api('/api/translate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ clip_id: src.clipId, model: 'iris.5.gaze' }),
        });
      } else {
        const form = new FormData();
        form.append('model', 'iris.5.gaze');
        form.append('file', src.file, src.name || 'clip.mp4');
        resp = await api('/api/translate', { method: 'POST', body: form });
      }
      if (token !== state.translateToken) return;
      const second = applyDemoGazeOverride(resp && resp.result, src);
      if (!second || !second.text) throw new Error('Gaze returned an empty caption.');
      handleEscalationSuccess(first, second);
    } catch (err) {
      if (token !== state.translateToken) return;
      const message = err && err.message ? err.message : 'Re-check failed.';
      state.escalation = { phase: 'error', first, second: null, error: message };
    } finally {
      state.busy.escalate = false;
      if (token === state.translateToken) {
        setPatientControlsDisabled(false);
        stopPatientBusy();
        if (state.escalation && state.escalation.phase === 'error') {
          renderEscalateOffer(state.escalation.first, { error: state.escalation.error });
        }
        restoreFocusAfterBusy();
      }
    }
  }

  function wordTokens(text) {
    return String(text || '')
      .trim()
      .split(/\s+/)
      .filter(Boolean);
  }

  function diffWords(oldText, newText) {
    const a = wordTokens(oldText);
    const b = wordTokens(newText);
    const n = a.length;
    const m = b.length;
    const dp = [];
    for (let i = 0; i <= n; i++) dp.push(new Array(m + 1).fill(0));
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    const ops = [];
    let i = 0;
    let j = 0;
    while (i < n && j < m) {
      if (a[i] === b[j]) {
        ops.push({ op: 'same', text: a[i] });
        i += 1;
        j += 1;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        ops.push({ op: 'del', text: a[i] });
        i += 1;
      } else {
        ops.push({ op: 'add', text: b[j] });
        j += 1;
      }
    }
    while (i < n) {
      ops.push({ op: 'del', text: a[i] });
      i += 1;
    }
    while (j < m) {
      ops.push({ op: 'add', text: b[j] });
      j += 1;
    }
    return ops;
  }

  function renderDiff(el, ops, side) {
    el.textContent = '';
    const nodes = [];
    for (const item of ops) {
      if (side === 'old' && item.op === 'add') continue;
      if (side === 'new' && item.op === 'del') continue;
      const cls = item.op === 'add' ? 'cmp__add' : item.op === 'del' ? 'cmp__del' : 'cmp__same';
      nodes.push(h('span', { class: cls, text: item.text }));
    }
    nodes.forEach((node, idx) => {
      if (idx) el.append(document.createTextNode(' '));
      el.append(node);
    });
  }

  function compareSummary(first, second) {
    const ops = diffWords(first.text, second.text);
    const added = ops.filter((o) => o.op === 'add').length;
    const removed = ops.filter((o) => o.op === 'del').length;
    const sameWording = added === 0 && removed === 0;
    const fScore = typeof first.confidence === 'number' ? first.confidence : null;
    const sScore = typeof second.confidence === 'number' ? second.confidence : null;
    const fWords = wordTokens(first.text).length;
    const sWords = wordTokens(second.text).length;
    const scoreLower = fScore !== null && sScore !== null && sScore < fScore;
    const scoreHigher = fScore !== null && sScore !== null && sScore > fScore;
    const scoreSame = fScore !== null && sScore !== null && sScore === fScore;
    const keepFirst = sWords < fWords && scoreLower;
    let delta;
    if (keepFirst) delta = 'Gaze returned fewer words — first caption kept';
    else if (sameWording) delta = 'Same wording — Gaze confirmed the first caption';
    else if (scoreHigher && added > 0) delta = `Gaze improved the score and recovered ${added} word${added === 1 ? '' : 's'}`;
    else if (added > 0) delta = `Re-check: ${added} word${added === 1 ? '' : 's'} recovered`;
    else delta = `Re-check: ${removed} word${removed === 1 ? '' : 's'} changed`;
    let note;
    if (keepFirst) {
      note = 'Gaze returned fewer words and a lower score, so the first caption is kept. Compare the words, not only the number.';
    } else if (sameWording && (scoreSame || !scoreHigher)) {
      note = 'Gaze confirmed the first caption.';
    } else if (added > 0 && scoreLower) {
      note = MORE_WORDS_LOWER_SCORE_NOTE;
    } else if (scoreHigher) {
      note = added > 0 ? `Gaze improved the score and recovered ${added} word${added === 1 ? '' : 's'}.` : 'Gaze improved the score.';
    } else {
      note = MORE_WORDS_LOWER_SCORE_NOTE;
    }
    return { ops, added, removed, sameWording, keepFirst, delta, note };
  }

  function renderCompareCard(first, second, info) {
    const setCol = (prefix, r) => {
      const level = levelOf(r.confidence);
      const badge = $(`${prefix}Badge`);
      badge.dataset.level = level;
      badge.textContent = confidenceBadgeText(level, r.confidence);
      badge.title = CONFIDENCE_HELP;
      const segs = Array.isArray(r.segments) ? r.segments.length : 0;
      $(`${prefix}Meta`).textContent = `${segs} segment${segs === 1 ? '' : 's'} · ${secondsLabel(r.processing_ms)}`;
      const job = $(`${prefix}Job`);
      job.textContent = r.id ? `Job ${r.id}` : 'Job —';
      if (r.id) job.title = `Sign-Speak job id: ${r.id}`;
    };
    $('compareDelta').textContent = info.delta;
    setCol('compareGlance', first);
    setCol('compareGaze', second);
    renderDiff($('compareGlanceText'), info.ops, 'old');
    renderDiff($('compareGazeText'), info.ops, 'new');
    $('compareNote').textContent = info.note;
    $('compareCard').hidden = false;
  }

  function handleEscalationSuccess(first, second) {
    const info = compareSummary(first, second);
    const primary = info.keepFirst ? first : second;
    state.escalation = { phase: 'done', first, second };
    state.lastPatient = primary;

    const entry = state.entries.find((e) => e.speaker === 'patient' && e.id === first.id);
    if (entry) {
      entry.escalation = { first, second };
      if (!info.keepFirst) {
        entry.id = second.id || entry.id;
        entry.job_id = second.id || entry.job_id;
        entry.text = second.text;
        entry.confidence = typeof second.confidence === 'number' ? second.confidence : null;
        entry.model = second.model_alias || second.model || 'iris.5.gaze';
      }
    }

    renderPatientResult(primary);
    renderCompareCard(first, second, info);
    renderTimeline();

    const primaryLevel = levelOf(primary.confidence);
    const announce = $('escalateAnnounce');
    if (primaryLevel === 'low') {
      enterStillLowState(info);
    } else {
      const levelWord = primaryLevel === 'high' ? 'High' : 'Medium';
      const deltaText = String(info.delta || '').replace(/^Gaze\s+/, '');
      const statusLine = `Gaze re-check finished — ${deltaText}. Score ${pct(primary.confidence)}/100 (${levelWord}).`;
      $('escalateStatus').textContent = statusLine;
      // The offer card is hidden now, so its status line is not in the accessibility
      // tree. Announce the completion in the global live region that always stays visible.
      if (announce) announce.textContent = statusLine;
    }
    if ($('ttsToggle').checked && String(primary.text) !== String(first.text)) speak(primary.text, false);
    try {
      $('compareTitle').focus();
    } catch (err) {
      /* focus is best effort */
    }
  }

  function enterStillLowState(info) {
    $('lowTitle').textContent = 'Still low confidence after Gaze — please repeat slowly';
    $('lowBody').textContent =
      'Gaze recovered more words, but the score is still Low. The avatar is signing “Please repeat slowly.” for the patient.';
    $('lowCallout').hidden = false;
    const added = info && typeof info.added === 'number' ? info.added : 0;
    const score = state.lastPatient && typeof state.lastPatient.confidence === 'number' ? pct(state.lastPatient.confidence) : 0;
    const statusLine = info && info.keepFirst
      ? `Gaze returned fewer words — first caption kept · Score ${score}/100 (Low).`
      : `Gaze re-check finished: ${added} word${added === 1 ? '' : 's'} recovered · Score ${score}/100 (Low).`;
    $('escalateStatus').textContent = statusLine;
    // Announce the still-low outcome + automatic signed repeat outside the hidden card.
    const announce = $('escalateAnnounce');
    if (announce) {
      announce.textContent =
        `${statusLine} Still low confidence after Gaze — please repeat slowly. The signing avatar is asking the patient to repeat slowly.`;
    }
    $('repeatSignToggle').checked = true;
    if (!state.busy.repeatSign) signRepeatRequest(null);
  }

  // Patient side — repeat request, TTS, copy
  function onRepeatRequest() {
    if (state.busy.translate || state.busy.escalate) return;
    const now = new Date();
    const promptEntry = {
      id: `prompt-${now.getTime()}`,
      job_id: null,
      speaker: 'staff',
      kind: 'prompt',
      text: 'Please repeat slowly.',
      time: now.toISOString(),
      time_label: formatTimeLabel(now),
    };
    state.entries.push(promptEntry);
    renderTimeline();
    speak('Please repeat slowly.', false);
    hideRepeatSign();
    state.patientSource = null;
    state.escalation = null;
    state.translateToken += 1;
    resetEscalationUi();

    // Reset the caption to a clear, patient-facing instruction
    state.lastPatient = null;
    state.lastPatientSource = null;
    const stage = $('patientStage');
    stage.dataset.state = 'empty';
    $('patientResultTop').hidden = true;
    $('patientMeta').hidden = true;
    $('patientJobChip').hidden = true;
    $('lowCallout').hidden = true;
    $('patientEmpty').hidden = true;
    if ($('patientRetryBtn')) $('patientRetryBtn').hidden = true;
    updateModelNote();
    $('patientEmptyText').textContent = DEFAULT_EMPTY_PATIENT;
    const caption = $('patientCaption');
    caption.textContent = 'Please sign again, slowly. Face the camera and keep both hands in frame.';
    caption.classList.add('is-placeholder');
    applyCaptionFit(caption, caption.textContent);
    hidePatientPreview();
    document.querySelectorAll('#clipList .clip').forEach((b) => b.setAttribute('aria-pressed', 'false'));
    state.selectedClipId = null;
    if ($('repeatSignToggle').checked) {
      signRepeatRequest(promptEntry);
    }
    toast('Asked the patient to sign again slowly.');
    try {
      $('recordBtn').focus();
    } catch (err) {
      /* focus is best effort */
    }
  }

  function hideRepeatSign() {
    const box = $('repeatSign');
    if (!box) return;
    box.hidden = true;
    $('repeatFrame').hidden = false;
    $('repeatSignBusy').hidden = true;
    $('repeatSignError').hidden = true;
    const video = $('repeatVideo');
    try {
      video.pause();
    } catch (err) {
      /* preview video not ready */
    }
    video.removeAttribute('src');
    video.hidden = true;
    try {
      video.load();
    } catch (err) {
      /* reset is best effort */
    }
    $('repeatSim').hidden = false;
    $('repeatSim').textContent = '';
  }

  function cloneSignerSvg(container, suffix) {
    if (!container || !avatarTemplate) return;
    const clone = avatarTemplate.cloneNode(true);
    const grad = clone.querySelector('radialGradient');
    if (grad) grad.id = `signerGlow-${suffix}`;
    const rect = clone.querySelector('rect[fill]');
    if (rect) rect.setAttribute('fill', `url(#signerGlow-${suffix})`);
    container.textContent = '';
    container.append(clone);
  }

  function renderRepeatSign(r) {
    const liveVideo = Boolean(state.config && state.config.live && r.video_url);
    $('repeatSign').hidden = false;
    $('repeatFrame').hidden = false;
    $('repeatSignBusy').hidden = true;
    $('repeatSignError').hidden = true;
    const video = $('repeatVideo');
    const sim = $('repeatSim');
    if (liveVideo) {
      sim.hidden = true;
      video.hidden = false;
      video.src = r.video_url;
      video.muted = true;
      $('repeatBadge').hidden = true;
      try {
        video.load();
        const played = video.play();
        if (played && played.catch) played.catch(() => {});
      } catch (err) {
        /* controls remain available */
      }
      $('repeatSignNote').textContent = 'Signing avatar — “Please repeat slowly.”';
    } else {
      video.hidden = true;
      video.removeAttribute('src');
      try {
        video.load();
      } catch (err) {
        /* reset is best effort */
      }
      sim.hidden = false;
      cloneSignerSvg(sim, 'repeat');
      $('repeatBadge').hidden = false;
      $('repeatBadge').textContent = 'Simulated avatar · DEMO PREVIEW';
      $('repeatSignNote').textContent = 'Simulated signing avatar — “Please repeat slowly.” (DEMO PREVIEW)';
    }
  }

  async function signRepeatRequest(promptEntry) {
    if (state.busy.repeatSign) return;
    const visit = state.visitId;
    state.busy.repeatSign = true;
    $('repeatSign').hidden = false;
    $('repeatFrame').hidden = false;
    $('repeatSignError').hidden = true;
    $('repeatSignBusy').hidden = false;
    $('repeatSignNote').textContent = 'Signing avatar — “Please repeat slowly.”';
    $('repeatSim').hidden = true;
    $('repeatVideo').hidden = true;
    $('repeatBadge').hidden = true;
    try {
      const resp = await api('/api/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: 'Please repeat slowly.' }),
      });
      const r = resp.result;
      if (!r || !r.text) throw new Error('The avatar service returned an empty reply.');
      if (visit !== state.visitId) return; // a new visit started while the avatar was generating
      if (promptEntry && r.id) {
        promptEntry.job_id = r.id;
        renderTimeline();
      }
      renderRepeatSign(r);
    } catch (err) {
      if (visit !== state.visitId) return; // stale failure from a previous visit
      $('repeatSignBusy').hidden = true;
      $('repeatFrame').hidden = true;
      $('repeatSignNote').textContent = 'The signed repeat request could not be played — the text and voice prompt above still apply.';
      $('repeatSignErrorText').textContent = err && err.message ? err.message : 'Could not create the signed repeat request.';
      $('repeatSignError').hidden = false;
    } finally {
      if (visit === state.visitId) state.busy.repeatSign = false;
    }
  }

  function speak(text, force) {
    if (!state.ttsSupported) return;
    if (!force && !$('ttsToggle').checked) return;
    try {
      const synth = window.speechSynthesis;
      synth.cancel();
      const utterance = new SpeechSynthesisUtterance(String(text));
      utterance.lang = 'en-US';
      utterance.rate = 0.96;
      utterance.pitch = 1;
      const voices = typeof synth.getVoices === 'function' ? synth.getVoices() : [];
      const voice = voices.find((v) => /^en[-_]US/i.test(v.lang)) || voices.find((v) => /^en/i.test(v.lang));
      if (voice) utterance.voice = voice;
      synth.speak(utterance);
    } catch (err) {
      /* TTS is optional */
    }
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (err) {
      /* fall through to legacy copy */
    }
    try {
      const area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', '');
      area.style.position = 'fixed';
      area.style.top = '-1000px';
      area.style.opacity = '0';
      document.body.append(area);
      area.select();
      const ok = document.execCommand('copy');
      area.remove();
      return ok;
    } catch (err) {
      return false;
    }
  }

  // Camera recording (getUserMedia + MediaRecorder)
  async function toggleRecording() {
    if (state.busy.translate || state.busy.escalate) return;
    const rec = state.camera.recorder;
    if (rec && rec.state !== 'inactive') {
      stopRecording();
      return;
    }
    await startRecording();
  }

  async function startRecording() {
    hidePatientError();
    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== 'function' || typeof MediaRecorder === 'undefined') {
      showPatientError('Camera recording is not available in this browser. Upload a video or tap a sample clip instead.');
      return;
    }
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: 'user', width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false,
      });
    } catch (err) {
      const name = err && err.name;
      if (name === 'NotAllowedError' || name === 'SecurityError') {
        showPatientError('Camera permission was blocked. Allow camera access in the browser, or upload a video / tap a sample clip instead.');
      } else if (name === 'NotFoundError' || name === 'OverconstrainedError') {
        showPatientError('No camera was found on this device. Upload a video or tap a sample clip instead.');
      } else {
        showPatientError('Could not start the camera. Upload a video or tap a sample clip instead.');
      }
      return;
    }

    const candidates = ['video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm', 'video/mp4'];
    let mime = '';
    for (const type of candidates) {
      try {
        if (MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(type)) {
          mime = type;
          break;
        }
      } catch (err) {
        /* keep trying */
      }
    }
    let recorder;
    try {
      recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    } catch (err) {
      try {
        recorder = new MediaRecorder(stream);
      } catch (err2) {
        stream.getTracks().forEach((t) => t.stop());
        showPatientError('This browser cannot record video. Upload a video or tap a sample clip instead.');
        return;
      }
    }

    state.camera.stream = stream;
    state.camera.recorder = recorder;
    state.camera.chunks = [];
    state.camera.startedAt = performance.now();
    recorder.addEventListener('dataavailable', (event) => {
      if (event.data && event.data.size) state.camera.chunks.push(event.data);
    });
    recorder.addEventListener('stop', onRecordingStopped);

    // live camera preview
    $('patientVideo').hidden = true;
    const cam = $('camPreview');
    cam.srcObject = stream;
    cam.hidden = false;
    $('patientPreviewTag').textContent = 'Camera · recording…';
    $('patientPreview').hidden = false;

    try {
      recorder.start(250);
    } catch (err) {
      stream.getTracks().forEach((t) => t.stop());
      cam.hidden = true;
      $('patientPreview').hidden = true;
      showPatientError('Could not start recording. Please try again.');
      return;
    }
    $('recordBtn').classList.add('is-recording');
    $('recordBtn').setAttribute('aria-pressed', 'true');
    $('recordLabel').textContent = 'Stop & translate · 0:00';
    state.camera.timer = setInterval(() => {
      const secs = Math.floor((performance.now() - state.camera.startedAt) / 1000);
      $('recordLabel').textContent = `Stop & translate · ${Math.floor(secs / 60)}:${pad2(secs % 60)}`;
    }, 250);
    state.camera.autoStop = setTimeout(() => {
      if (state.camera.recorder && state.camera.recorder.state === 'recording') stopRecording();
    }, 15000);
    toast('Recording — sign one short sentence, then tap Stop & translate.');
  }

  function stopRecording() {
    const rec = state.camera.recorder;
    if (rec && rec.state !== 'inactive') {
      try {
        rec.stop();
      } catch (err) {
        /* recorder already stopped */
      }
    }
  }

  function onRecordingStopped() {
    const { chunks, stream, recorder } = state.camera;
    if (state.camera.timer) clearInterval(state.camera.timer);
    if (state.camera.autoStop) clearTimeout(state.camera.autoStop);
    state.camera.timer = null;
    state.camera.autoStop = null;
    if (stream) stream.getTracks().forEach((t) => t.stop());
    const cam = $('camPreview');
    cam.srcObject = null;
    cam.hidden = true;
    $('recordBtn').classList.remove('is-recording');
    $('recordBtn').removeAttribute('aria-pressed');
    $('recordLabel').textContent = 'Record sign';
    const mime = (recorder && recorder.mimeType) || 'video/webm';
    const blob = new Blob(chunks, { type: mime.split(';')[0] || 'video/webm' });
    state.camera.recorder = null;
    state.camera.stream = null;
    state.camera.chunks = [];
    if (!blob.size) {
      $('patientPreview').hidden = true;
      toast('No video was recorded. Please try again.');
      return;
    }
    const ext = blob.type.includes('mp4') ? 'mp4' : 'webm';
    const now = new Date();
    const file = new File([blob], `recorded-sign-${pad2(now.getHours())}${pad2(now.getMinutes())}${pad2(now.getSeconds())}.${ext}`, {
      type: blob.type || 'video/webm',
    });
    handleFile(file, $('recordBtn'));
  }

  function stopCameraIfAny() {
    if (state.camera.recorder && state.camera.recorder.state !== 'inactive') {
      try {
        state.camera.recorder.stop();
      } catch (err) {
        /* recorder already stopped */
      }
    }
    if (state.camera.timer) clearInterval(state.camera.timer);
    if (state.camera.autoStop) clearTimeout(state.camera.autoStop);
    state.camera.timer = null;
    state.camera.autoStop = null;
    if (state.camera.stream) state.camera.stream.getTracks().forEach((t) => t.stop());
    state.camera.stream = null;
    state.camera.recorder = null;
    state.camera.chunks = [];
    $('camPreview').srcObject = null;
    $('camPreview').hidden = true;
    $('recordBtn').classList.remove('is-recording');
    $('recordBtn').removeAttribute('aria-pressed');
    $('recordLabel').textContent = 'Record sign';
  }

  // Staff side
  function updateComposer() {
    const input = $('staffInput');
    const max = (state.config && state.config.max_text_chars) || 500;
    const length = input.value.length;
    $('staffCounter').textContent = `${length} / ${max}`;
    $('signBtn').disabled = state.busy.generate || input.value.trim().length === 0;
    $('clearInputBtn').disabled = state.busy.generate || length === 0;
  }

  function setStaffControlsDisabled(disabled) {
    document.querySelectorAll('#phraseList .phrase').forEach((btn) => {
      btn.disabled = disabled;
    });
    $('staffInput').disabled = disabled;
    updateComposer();
    if (disabled) $('signBtn').disabled = true;
  }

  function onPhraseClick(phrase) {
    if (state.busy.generate) return;
    const input = $('staffInput');
    input.value = phrase.text;
    updateComposer();
    generateReply(phrase.text);
  }

  async function generateReply(text) {
    const trimmed = String(text || '').trim();
    if (!trimmed || state.busy.generate) return;
    const max = (state.config && state.config.max_text_chars) || 500;
    if (trimmed.length > max) {
      showStaffError(`Message is too long. Keep it under ${max} characters.`);
      return;
    }
    hideStaffError();
    rememberFocus(document.activeElement);
    state.busy.generate = true;
    setStaffControlsDisabled(true);
    const live = state.config && state.config.live;
    $('staffBusyTitle').textContent = live
      ? 'Signing with the Sign-Speak avatar…'
      : 'Signing with the simulated avatar…';
    $('staffBusySub').textContent = live
      ? `Text → ${state.config.slg_model} → avatar video`
      : 'DEMO PREVIEW — avatar video is simulated on this device';
    $('staffBusy').hidden = false;
    $('staffEmpty').hidden = true;
    $('staffStage').dataset.state = 'busy';
    $('staffStage').setAttribute('aria-busy', 'true');
    try {
      const resp = await api('/api/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: trimmed }),
      });
      handleGenerateSuccess(resp);
    } catch (err) {
      handleGenerateError(err);
    } finally {
      state.busy.generate = false;
      $('staffBusy').hidden = true;
      $('staffStage').setAttribute('aria-busy', 'false');
      setStaffControlsDisabled(false);
      updateComposer();
      restoreFocusAfterBusy();
    }
  }

  function handleGenerateSuccess(resp) {
    const r = resp.result;
    if (!r || !r.text) {
      showStaffError('The avatar service returned an empty reply. Please try again.');
      return;
    }
    state.lastStaff = r;
    const now = new Date();
    state.entries.push({
      id: r.id,
      job_id: r.id || null,
      speaker: 'staff',
      kind: 'message',
      text: r.text,
      model: r.model,
      time: now.toISOString(),
      time_label: formatTimeLabel(now),
    });
    renderStaffResult(r);
    renderTimeline();
  }

  function handleGenerateError(err) {
    let message = err && err.message ? err.message : 'Could not sign this reply. Please try again.';
    if (err && err.hint) message += ` ${err.hint}`;
    showStaffError(message);
    const hasResult = Boolean(state.lastStaff);
    $('staffStage').dataset.state = hasResult ? 'result' : 'empty';
    $('staffEmpty').hidden = hasResult;
  }

  function resetAvatarSim() {
    const container = $('avatarSim');
    if (!avatarTemplate) return;
    const old = container.querySelector('svg');
    if (old) old.replaceWith(avatarTemplate.cloneNode(true));
  }

  function renderStaffResult(r) {
    const stage = $('staffStage');
    const caption = $('staffCaption');
    caption.classList.remove('is-placeholder');
    caption.textContent = r.text;
    applyCaptionFit(caption, r.text);
    stage.dataset.state = 'result';
    $('staffEmpty').hidden = true;
    $('staffResultTop').hidden = false;
    $('staffMeta').hidden = false;
    $('staffSimNote').hidden = !r.simulated;
    $('avatarFrame').hidden = false;

    const video = $('avatarVideo');
    if (r.video_url) {
      // Live Sign-Speak avatar video (short-lived presigned URL)
      $('avatarSim').hidden = true;
      video.hidden = false;
      video.src = r.video_url;
      video.muted = true;
      $('avatarBadge').hidden = true;
      try {
        video.load();
        const played = video.play();
        if (played && played.catch) played.catch(() => {});
      } catch (err) {
        /* controls remain available for manual play */
      }
    } else {
      $('avatarSim').hidden = false;
      video.hidden = true;
      video.removeAttribute('src');
      try {
        video.load();
      } catch (err) {
        /* reset is best effort */
      }
      $('avatarBadge').hidden = false;
      $('avatarBadge').textContent = 'Simulated avatar · DEMO PREVIEW';
      resetAvatarSim();
    }

    $('staffModelChip').textContent = r.simulated ? 'Model · simulated avatar' : `Model · ${r.model}`;
    $('staffDurationChip').textContent = `Reply · ${Number(r.duration_sec || 0).toFixed(1)} s`;
    const jobChip = $('staffJobChip');
    if (r.id) {
      jobChip.hidden = false;
      jobChip.textContent = `Job ${r.id}`;
      jobChip.title = `Sign-Speak job id: ${r.id}`;
    } else {
      jobChip.hidden = true;
    }
    hideRepeatSign();
  }

  // Timeline
  function entryWho(entry) {
    if (entry.speaker === 'patient') return 'Patient · ASL → English';
    if (entry.kind === 'prompt') return 'Counter prompt · English';
    return 'Staff · English → ASL';
  }

  function renderTimeline() {
    const list = $('timelineList');
    list.textContent = '';
    const count = state.entries.length;
    $('turnCount').textContent = String(count);
    $('timelineMeta').textContent = count
      ? `${count} turn${count === 1 ? '' : 's'} · last ${state.entries[count - 1].time_label}`
      : 'No turns yet';
    $('timelineEmpty').hidden = count > 0;

    for (const entry of state.entries) {
      const avatar =
        entry.speaker === 'patient' ? 'P' : entry.kind === 'prompt' ? icon('repeat') : 'S';
      const head = h(
        'div',
        { class: 't-head' },
        h('span', { class: 't-who' }, entryWho(entry)),
        h('span', { class: 't-time' }, entry.time_label)
      );
      if (entry.speaker === 'patient' && typeof entry.confidence === 'number') {
        const level = levelOf(entry.confidence);
        head.append(
          h('span', {
            class: 'badge badge--sm',
            dataset: { level },
            title: CONFIDENCE_HELP,
            text: shortConfidence(level, entry.confidence),
          })
        );
      }
      if (entry.escalation && entry.escalation.first && entry.escalation.second) {
        const f = entry.escalation.first;
        const s = entry.escalation.second;
        head.append(
          h('span', {
            class: 't-esc',
            title: `Glance "${f.text}" ${pct(f.confidence)}/100 → Gaze "${s.text}" ${pct(s.confidence)}/100`,
            text: 'Re-checked · Gaze ×2.4',
          })
        );
      }
      if (entry.job_id) {
        head.append(
          h('span', {
            class: 't-job',
            title: `Sign-Speak job id: ${entry.job_id}`,
            text: entry.job_id,
          })
        );
      }
      list.append(
        h(
          'li',
          { class: 'timeline__item', dataset: { speaker: entry.speaker, kind: entry.kind || 'message' } },
          h('span', { class: 't-avatar', 'aria-hidden': 'true' }, avatar),
          h('div', null, head, h('p', { class: 't-text' }, entry.text))
        )
      );
    }
    if (count > 0) {
      try {
        list.scrollTop = list.scrollHeight;
      } catch (err) {
        /* timeline not scrollable yet */
      }
    }
    updateMirror();
  }

  // Sticky counter mirror (narrow screens): latest turn stays in view
  function updateMirror() {
    const bar = $('mirrorBar');
    if (!bar) return;
    const label = $('mirrorLabel');
    const cap = $('mirrorCaption');
    const last = state.entries[state.entries.length - 1];
    if (!last) {
      bar.dataset.direction = 'idle';
      label.textContent = 'Counter mirror';
      cap.textContent = 'Patient signs above · staff reply below.';
      bar.classList.remove('is-new');
      return;
    }
    if (last.speaker === 'patient') {
      bar.dataset.direction = 'patient';
      label.textContent = 'Patient caption · ASL → English';
    } else if (last.kind === 'prompt') {
      bar.dataset.direction = 'prompt';
      label.textContent = 'Counter prompt · shown to the patient';
    } else {
      bar.dataset.direction = 'staff';
      label.textContent = 'Staff reply · shown to the patient';
    }
    cap.textContent = last.text;
    bar.classList.remove('is-new');
    // restart the flash animation
    void bar.offsetWidth;
    bar.classList.add('is-new');
    if (mirrorTimer) clearTimeout(mirrorTimer);
    mirrorTimer = setTimeout(() => bar.classList.remove('is-new'), 1600);
  }

  function scrollToPanel(panel, focusEl) {
    if (!panel) return;
    if (focusEl) {
      try {
        focusEl.focus({ preventScroll: true });
      } catch (err) {
        /* focus is best effort */
      }
    }
    const topbar = document.querySelector('.topbar');
    const topbarH = topbar ? topbar.getBoundingClientRect().height : 0;
    const mirror = $('mirrorBar');
    const mirrorVisible = mirror && window.getComputedStyle(mirror).display !== 'none';
    const mirrorH = mirrorVisible ? mirror.getBoundingClientRect().height : 0;
    const rect = panel.getBoundingClientRect();
    const target = Math.max(0, window.scrollY + rect.top - topbarH - mirrorH - 14);
    try {
      window.scrollTo({ top: target, behavior: 'smooth' });
    } catch (err) {
      window.scrollTo(0, target);
    }
  }

  function trackTopbarHeight() {
    const topbar = document.querySelector('.topbar');
    if (!topbar) return;
    const apply = () => {
      const h = Math.round(topbar.getBoundingClientRect().height);
      if (h > 0) document.documentElement.style.setProperty('--topbar-h', `${h}px`);
    };
    apply();
    window.addEventListener('resize', apply);
    if (typeof ResizeObserver === 'function') {
      try {
        new ResizeObserver(apply).observe(topbar);
      } catch (err) {
        /* resize listener still tracks the topbar */
      }
    }
  }

  // Visit summary
  function summaryEntriesPayload() {
    return state.entries.map((entry) => ({
      speaker: entry.speaker,
      kind: entry.kind || 'message',
      text: entry.text,
      time: entry.time,
      time_label: entry.time_label,
      confidence: entry.speaker === 'patient' && typeof entry.confidence === 'number' ? entry.confidence : null,
      model: entry.model || null,
      job_id: entry.job_id || null,
    }));
  }

  // Every turn that went through a Gaze re-check gets a printable badge and both job ids
  // (Glance first pass + Gaze re-check), in the dialog, the copied text and JSON. The
  // stateless /api/summary response itself is unchanged.
  function escalationMetaForEntry(entry) {
    if (!entry || !entry.escalation) return null;
    const first = entry.escalation.first;
    const second = entry.escalation.second;
    if (!first || !second || !first.id || !second.id) return null;
    if (first.id === second.id) return null;
    return { first, second };
  }

  function augmentSummaryWithEscalations(summary) {
    if (!summary || !Array.isArray(summary.timeline)) return summary;
    const entries = state.entries || [];
    let cursor = 0;
    for (const turn of summary.timeline) {
      let found = null;
      for (let k = cursor; k < entries.length; k++) {
        const e = entries[k];
        if ((e.speaker || 'patient') !== turn.speaker) continue;
        if ((e.kind || 'message') !== (turn.kind || 'message')) continue;
        const jobMatch = turn.job_id && (e.job_id === turn.job_id || e.id === turn.job_id);
        const textMatch = String(e.text || '').trim() === String(turn.text || '').trim();
        if (!jobMatch && !textMatch) continue;
        found = { entry: e, index: k };
        break;
      }
      if (!found) continue;
      cursor = found.index + 1;
      const meta = escalationMetaForEntry(found.entry);
      if (!meta) continue;
      const glanceId = meta.first.id;
      const gazeId = meta.second.id;
      turn.double_checked = true;
      turn.gaze_recheck_badge = GAZE_RECHECK_BADGE;
      turn.glance_job_id = glanceId;
      turn.gaze_job_id = gazeId;
      turn.job_ids = [glanceId, gazeId];
      if (typeof summary.text === 'string' && turn.job_id) {
        const needle = ` · job ${turn.job_id}`;
        if (summary.text.includes(needle)) {
          summary.text = summary.text.replace(
            needle,
            ` · ${GAZE_RECHECK_BADGE} · glance job ${glanceId} · gaze job ${gazeId}`
          );
        }
      }
    }
    return summary;
  }

  async function refreshSummary() {
    const token = ++state.summaryToken;
    const resp = await api('/api/summary', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        entries: summaryEntriesPayload(),
        visit_id: state.visitId,
        checked_ids: Array.from(state.checkedIds),
      }),
    });
    if (token !== state.summaryToken) return null;
    state.summary = augmentSummaryWithEscalations(resp.summary);
    return state.summary;
  }

  async function openSummary() {
    let summary;
    try {
      summary = await refreshSummary();
    } catch (err) {
      toast(err.message || 'Could not build the visit summary.');
      return;
    }
    if (!summary) return;
    renderSummary(summary);
    const dialog = $('summaryDialog');
    if (typeof dialog.showModal === 'function') {
      if (!dialog.open) dialog.showModal();
    } else {
      dialog.setAttribute('open', '');
    }
  }

  function renderSummary(s) {
    const modeLabel = s.demo ? 'DEMO PREVIEW' : 'LIVE · Sign-Speak API';
    $('summaryMeta').textContent = `Visit ${s.visit_id} · ${s.turn_count} turn${s.turn_count === 1 ? '' : 's'} · ${modeLabel}`;
    $('summaryPrivacy').textContent = s.privacy;

    const timeline = $('summaryTimeline');
    timeline.textContent = '';
    $('summaryEmpty').hidden = s.timeline.length > 0;
    for (const turn of s.timeline) {
      const head = h(
        'div',
        { class: 't-head' },
        h('span', { class: 't-who' }, turn.role_label),
        h('span', { class: 't-time' }, turn.time_short)
      );
      if (turn.confidence !== null && turn.confidence !== undefined) {
        head.append(
          h('span', {
            class: 'badge badge--sm',
            dataset: { level: turn.confidence_level || 'unknown' },
            title: CONFIDENCE_HELP,
            text: shortConfidence(turn.confidence_level || 'unknown', turn.confidence),
          })
        );
      }
      if (turn.double_checked) {
        head.append(
          h('span', {
            class: 't-esc t-esc--summary',
            title: 'First pass on Glance, then re-checked on Gaze at 2.4× cost.',
            text: turn.gaze_recheck_badge || GAZE_RECHECK_BADGE,
          })
        );
        if (turn.glance_job_id) {
          head.append(
            h('span', {
              class: 't-job',
              title: `Sign-Speak job id (Glance first pass): ${turn.glance_job_id}`,
              text: `Glance job ${turn.glance_job_id}`,
            })
          );
        }
        if (turn.gaze_job_id) {
          head.append(
            h('span', {
              class: 't-job',
              title: `Sign-Speak job id (Gaze re-check): ${turn.gaze_job_id}`,
              text: `Gaze job ${turn.gaze_job_id}`,
            })
          );
        }
      } else if (turn.job_id) {
        head.append(
          h('span', {
            class: 't-job',
            title: `Sign-Speak job id: ${turn.job_id}`,
            text: turn.job_id,
          })
        );
      }
      timeline.append(
        h(
          'li',
          { class: 'sum-timeline__item' },
          h('span', { class: 'sum-num', 'aria-hidden': 'true' }, String(turn.index)),
          h('div', null, head, h('p', { class: 't-text' }, turn.text))
        )
      );
    }

    const checklist = $('summaryChecklist');
    checklist.textContent = '';
    for (const item of s.checklist) {
      const checkbox = h('input', {
        type: 'checkbox',
        'data-check': item.id,
      });
      checkbox.checked = Boolean(item.checked);
      const label = h('label', { class: `check${item.checked ? ' is-done' : ''}` });
      const sourceText = item.source_turn
        ? `From turn ${item.source_turn} · ${item.source_speaker === 'patient' ? 'Patient' : 'Staff'}`
        : 'Standard medication safety check';
      const body = h(
        'span',
        { class: 'check__body' },
        h('span', { class: 'check__cat' }, item.category),
        h('span', { class: 'check__text' }, item.text),
        item.detail ? h('span', { class: 'check__detail' }, `“${item.detail}”`) : null,
        h('span', { class: 'check__src' }, sourceText)
      );
      label.append(checkbox, body);
      checkbox.addEventListener('change', () => {
        if (checkbox.checked) state.checkedIds.add(item.id);
        else state.checkedIds.delete(item.id);
        label.classList.toggle('is-done', checkbox.checked);
        // Rebuild the stored text / JSON export in the background without re-rendering the list (keeps focus).
        refreshSummary().catch(() => {});
      });
      checklist.append(h('li', null, label));
    }

    const notesWrap = $('summaryNotesWrap');
    const notesList = $('summaryNotes');
    notesList.textContent = '';
    notesWrap.hidden = s.notes.length === 0;
    for (const note of s.notes) notesList.append(h('li', null, note));

    const empty = s.turn_count === 0;
    $('printBtn').disabled = empty;
    $('copySummaryBtn').disabled = empty;
    $('exportJsonBtn').disabled = empty;
  }

  function closeSummary() {
    const dialog = $('summaryDialog');
    if (typeof dialog.close === 'function' && dialog.open) dialog.close();
    else dialog.removeAttribute('open');
  }

  async function onCopySummary() {
    if (!state.summary || state.summary.turn_count === 0) return;
    const ok = await copyText(state.summary.text);
    toast(ok ? 'Visit summary text copied.' : 'Copy was blocked by the browser. Select the text and copy it manually.');
  }

  function onExportJson() {
    const s = state.summary;
    if (!s || s.turn_count === 0) return;
    const payload = {
      app: s.app,
      version: s.version,
      exported_at: new Date().toISOString(),
      visit_id: s.visit_id,
      generated_at: s.generated_at,
      mode: s.mode,
      demo: s.demo,
      turn_count: s.turn_count,
      timeline: s.timeline,
      checklist: s.checklist,
      notes: s.notes,
      text: s.text,
      privacy: s.privacy,
    };
    try {
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `signcounter-visit-${s.visit_id}.json`;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1500);
      toast('Visit JSON exported.');
    } catch (err) {
      toast('Could not export JSON in this browser.');
    }
  }

  // New visit
  function newVisit(confirmFirst) {
    if (confirmFirst && state.entries.length > 0) {
      const ok = window.confirm('Start a new visit? This clears the current conversation from this browser tab.');
      if (!ok) return;
    }
    stopCameraIfAny();
    state.entries = [];
    state.checkedIds = new Set();
    state.lastPatient = null;
    state.lastStaff = null;
    state.summary = null;
    state.summaryToken += 1;
    state.visitId = makeVisitId();
    hidePatientError();
    hideStaffError();
    resetPatientStage();

    // staff panel reset
    $('staffStage').dataset.state = 'empty';
    $('staffStage').setAttribute('aria-busy', 'false');
    $('staffBusy').hidden = true;
    $('staffResultTop').hidden = true;
    $('staffMeta').hidden = true;
    $('staffJobChip').hidden = true;
    $('staffSimNote').hidden = true;
    $('staffEmpty').hidden = false;
    $('avatarFrame').hidden = true;
    $('avatarSim').hidden = false;
    $('avatarBadge').hidden = false;
    const video = $('avatarVideo');
    video.pause();
    video.removeAttribute('src');
    video.hidden = true;
    try {
      video.load();
    } catch (err) {
      /* reset is best effort */
    }
    resetAvatarSim();
    const staffCaption = $('staffCaption');
    staffCaption.textContent = PLACEHOLDER_STAFF;
    staffCaption.classList.add('is-placeholder');
    applyCaptionFit(staffCaption, PLACEHOLDER_STAFF);
    $('staffInput').value = '';
    updateComposer();
    renderTimeline();

    if (confirmFirst) {
      toast('New visit started.');
      const firstClip = document.querySelector('#clipList .clip');
      if (firstClip) firstClip.focus();
    }
  }

  // Event wiring
  function bindEvents() {
    $('themeToggle').addEventListener('click', () => setTheme(state.theme === 'light' ? 'dark' : 'light'));
    $('newVisitBtn').addEventListener('click', () => newVisit(true));
    $('summaryBtn').addEventListener('click', openSummary);
    $('openSummaryLink').addEventListener('click', openSummary);

    // sticky counter mirror jump buttons (narrow screens)
    $('jumpPatientBtn').addEventListener('click', () => {
      scrollToPanel(document.querySelector('.panel--patient'), $('recordBtn'));
    });
    $('jumpStaffBtn').addEventListener('click', () => {
      scrollToPanel(document.querySelector('.panel--staff'), $('staffInput'));
    });
    $('repeatSignErrorClose').addEventListener('click', () => {
      $('repeatSignError').hidden = true;
      $('repeatSign').hidden = true;
    });

    // model segmented control
    document.querySelectorAll('.segmented__btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (state.busy.translate || state.busy.escalate) return;
        state.model = btn.dataset.model;
        document.querySelectorAll('.segmented__btn').forEach((b) => {
          b.setAttribute('aria-pressed', String(b === btn));
        });
        updateModelNote();
      });
    });

    // patient source controls
    $('recordBtn').addEventListener('click', toggleRecording);
    $('uploadBtn').addEventListener('click', () => $('fileInput').click());
    $('fileInput').addEventListener('change', (event) => {
      const file = event.target.files && event.target.files[0];
      if (file) handleFile(file, $('uploadBtn'));
      event.target.value = '';
    });
    $('repeatBtn').addEventListener('click', onRepeatRequest);
    $('escalateBtn').addEventListener('click', onEscalateClick);
    $('replayVoiceBtn').addEventListener('click', () => {
      if (state.lastPatient) speak(state.lastPatient.text, true);
    });
    $('copyCaptionBtn').addEventListener('click', async () => {
      if (!state.lastPatient) return;
      const ok = await copyText(state.lastPatient.text);
      toast(ok ? 'Caption copied.' : 'Copy was blocked by the browser.');
    });
    $('patientErrorClose').addEventListener('click', hidePatientError);
    if ($('patientRetryBtn')) $('patientRetryBtn').addEventListener('click', retryPatientTranslation);

    // Offline / back-online transitions.
    window.addEventListener('offline', () => {
      setOfflineUi(true);
      toast('You are offline — SignCounter will resume when the connection returns.');
    });
    window.addEventListener('online', () => {
      if (navigator.onLine === false) return;
      setOfflineUi(false);
      if (!state.config) {
        loadConfig()
          .then(() => {
            setPatientControlsDisabled(false);
            setStaffControlsDisabled(false);
            toast('Back online — SignCounter is ready.');
          })
          .catch(() => {
            /* server still unreachable — the banner stays up on the next failed request */
          });
      } else {
        toast('Back online — SignCounter can reach the server again.');
      }
    });
    // Guard against accidentally closing the tab and losing the visit.
    window.addEventListener('beforeunload', (event) => {
      if (state.entries.length > 0) {
        event.preventDefault();
        event.returnValue = '';
      }
    });

    // TTS toggle
    $('ttsToggle').addEventListener('change', () => {
      if ($('ttsToggle').checked) toast('Captions will be read aloud for staff.');
    });

    // staff composer
    const input = $('staffInput');
    input.addEventListener('input', updateComposer);
    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        generateReply(input.value);
      }
    });
    $('clearInputBtn').addEventListener('click', () => {
      if (state.busy.generate) return;
      input.value = '';
      updateComposer();
      input.focus();
    });
    $('signBtn').addEventListener('click', () => generateReply(input.value));
    $('replaySignBtn').addEventListener('click', () => {
      if (!state.lastStaff) return;
      const video = $('avatarVideo');
      if (state.lastStaff.video_url && !video.hidden) {
        try {
          video.currentTime = 0;
          const played = video.play();
          if (played && played.catch) played.catch(() => {});
        } catch (err) {
          /* manual controls remain available */
        }
      } else {
        resetAvatarSim();
      }
      toast('Replaying the signed reply.');
    });
    $('staffErrorClose').addEventListener('click', hideStaffError);

    // summary dialog
    $('summaryCloseBtn').addEventListener('click', closeSummary);
    $('printBtn').addEventListener('click', () => {
      try {
        window.print();
      } catch (err) {
        toast('Printing is not available in this browser.');
      }
    });
    $('copySummaryBtn').addEventListener('click', onCopySummary);
    $('exportJsonBtn').addEventListener('click', onExportJson);
    const dialog = $('summaryDialog');
    dialog.addEventListener('click', (event) => {
      if (event.target === dialog) closeSummary();
    });
    dialog.addEventListener('cancel', (event) => {
      event.preventDefault();
      closeSummary();
    });
  }

  async function loadConfig() {
    const cfg = await api('/api/config');
    state.config = cfg;
    applyConfig(cfg);
  }

  // Boot
  async function boot() {
    initTheme();
    bindEvents();
    trackTopbarHeight();
    if (navigator.onLine === false) setOfflineUi(true);

    state.ttsSupported =
      typeof window.speechSynthesis !== 'undefined' && typeof window.SpeechSynthesisUtterance !== 'undefined';
    if (!state.ttsSupported) {
      const toggle = $('ttsToggle');
      toggle.checked = false;
      toggle.disabled = true;
      const label = toggle.closest('label');
      if (label) {
        const small = label.querySelector('small');
        if (small) small.textContent = 'Voice playback is not available in this browser';
      }
      $('replayVoiceBtn').disabled = true;
    }

    const sim = $('avatarSim');
    const svg = sim ? sim.querySelector('svg') : null;
    if (svg) avatarTemplate = svg.cloneNode(true);

    newVisit(false);

    try {
      await loadConfig();
    } catch (err) {
      $('modeNoticeText').textContent =
        'SignCounter could not load its configuration. Reload the page — if this keeps happening, check the server logs.';
      $('modeBadgeText').textContent = 'OFFLINE';
      setPatientControlsDisabled(true);
      setStaffControlsDisabled(true);
      toast(err.message || 'Could not load configuration.');
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
