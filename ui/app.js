const BAR_COUNT = 24;
const METER_BARS = 16;

const DEFAULT_THEME = {
  accentColor: "#FFFFFF",
  textColor: "#F4F4F4",
  bgColor: "#080808",
  bgImage: "",
  bgBlur: 2,
  bgBrightness: 68,
  panelOpacity: 76,
  animationsEnabled: true,
};

const state = {
  masterVolume: 100,
  inputGain: 100,
  pitch: 0,
  tune: 0,
  indexRate: 50,
  protect: 33,
  selfMonitor: false,
  noiseGateEnabled: true,
  noiseGateLevel: 20,
  radioEnabled: false,
  radioMix: 70,
  highpassEnabled: true,
  sampleRate: 48000,
  f0Method: "rmvpe",
  pthPath: "",
  indexPath: "",
  inputDevice: "",
  outputDevice: "",
  bufferSize: 512,
  toggleHotkey: "F9",
  muteHotkey: "F10",
  muted: false,
  ...DEFAULT_THEME,
  running: false,
  presets: [],
};

const sliderRegistry = new Map();
const toggleRegistry = new Map();
let noticeTimer = null;
let bindingTarget = null;
let bootstrapped = false;

function notify(msg) {
  const el = document.getElementById("footerNotice");
  if (!el) return;
  el.textContent = msg;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => {
    el.textContent = "";
  }, 2600);
}

function callApi(name, ...args) {
  if (window.pywebview && window.pywebview.api && typeof window.pywebview.api[name] === "function") {
    return window.pywebview.api[name](...args);
  }
  return Promise.resolve(null);
}

function hexToInk(hex) {
  const clean = hex.replace("#", "");
  if (clean.length !== 6) return "#0a0a0a";
  const r = parseInt(clean.slice(0, 2), 16);
  const g = parseInt(clean.slice(2, 4), 16);
  const b = parseInt(clean.slice(4, 6), 16);
  const luma = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
  return luma > 0.55 ? "#0a0a0a" : "#f4f4f4";
}

function applyThemeVars() {
  const root = document.documentElement;
  root.style.setProperty("--accent", state.accentColor);
  root.style.setProperty("--accent-ink", hexToInk(state.accentColor));
  root.style.setProperty("--text-main", state.textColor);
  root.style.setProperty("--bg-black", state.bgColor);
  root.style.setProperty("--bg-blur", `${state.bgBlur}px`);
  root.style.setProperty("--bg-brightness", String(state.bgBrightness / 100));
  root.style.setProperty("--panel-opacity", String(state.panelOpacity / 100));

  const bgLayer = document.getElementById("bgLayer");
  if (bgLayer) {
    if (state.bgImage === "none") {
      bgLayer.style.backgroundImage = "none";
    } else {
      const legacyRemoved = ["bg2.jpg", "bg3.jpg", "bg4.jpg", "bg5.jpg"].includes(state.bgImage);
      const imgUrl = !state.bgImage || legacyRemoved ? "bg.jpg" : state.bgImage;
      bgLayer.style.backgroundImage = `url("${imgUrl}")`;
    }
  }

  const resetBgBtn = document.getElementById("resetBgBtn");
  const solidBgBtn = document.getElementById("solidBgBtn");
  if (resetBgBtn && solidBgBtn) {
    const isSolid = state.bgImage === "none";
    resetBgBtn.className = isSolid ? "btn-secondary" : "btn-primary";
    solidBgBtn.className = isSolid ? "btn-primary" : "btn-secondary";
  }

  document.body.classList.toggle("is-animated", Boolean(state.animationsEnabled));

  const accentHex = document.getElementById("accentHex");
  const textHex = document.getElementById("textHex");
  const bgHex = document.getElementById("bgHex");
  if (accentHex) accentHex.textContent = state.accentColor.toUpperCase();
  if (textHex) textHex.textContent = state.textColor.toUpperCase();
  if (bgHex) bgHex.textContent = state.bgColor.toUpperCase();

  const accentPicker = document.getElementById("accentColorPicker");
  const textPicker = document.getElementById("textColorPicker");
  const bgPicker = document.getElementById("bgColorPicker");
  if (accentPicker) accentPicker.value = state.accentColor;
  if (textPicker) textPicker.value = state.textColor;
  if (bgPicker) bgPicker.value = state.bgColor;
}

function updateHotkeyLabels() {
  const bindToggleBtn = document.getElementById("bindToggleBtn");
  const bindMuteBtn = document.getElementById("bindMuteBtn");
  const footerToggleKey = document.getElementById("footerToggleKey");
  const footerMuteKey = document.getElementById("footerMuteKey");

  if (bindToggleBtn && bindingTarget !== "toggleHotkey") {
    bindToggleBtn.textContent = state.toggleHotkey;
    bindToggleBtn.classList.remove("is-listening");
  }
  if (bindMuteBtn && bindingTarget !== "muteHotkey") {
    bindMuteBtn.textContent = state.muteHotkey;
    bindMuteBtn.classList.remove("is-listening");
  }
  if (footerToggleKey) footerToggleKey.textContent = state.toggleHotkey;
  if (footerMuteKey) footerMuteKey.textContent = state.muteHotkey;
}

function formatSliderValue(value, unit, signed) {
  const prefix = signed && value > 0 ? "+" : "";
  if (unit === "%") {
    return `${prefix}${value.toFixed(1).replace(".", ",")}%`;
  }
  return `${prefix}${value}${unit}`;
}

function renderBarSlider(host) {
  const key = host.dataset.barSlider;
  const min = Number(host.dataset.min);
  const max = Number(host.dataset.max);
  const step = Number(host.dataset.step);
  const unit = host.dataset.unit || "";
  const signed = host.dataset.signed === "true";

  const wrap = document.createElement("div");
  wrap.className = "bar-slider";

  const valEl = document.createElement("span");
  valEl.className = "bar-value";

  const prevBtn = document.createElement("button");
  prevBtn.type = "button";
  prevBtn.className = "arrow-btn";
  prevBtn.setAttribute("aria-label", "Уменьшить");
  prevBtn.textContent = "◄";

  const track = document.createElement("div");
  track.className = "bars-track";
  track.setAttribute("role", "slider");
  track.setAttribute("tabindex", "0");
  track.setAttribute("aria-valuemin", String(min));
  track.setAttribute("aria-valuemax", String(max));
  track.setAttribute("aria-label", key);

  const ticks = [];
  for (let i = 0; i < BAR_COUNT; i += 1) {
    const tick = document.createElement("span");
    tick.className = "bar-tick";
    track.appendChild(tick);
    ticks.push(tick);
  }

  const nextBtn = document.createElement("button");
  nextBtn.type = "button";
  nextBtn.className = "arrow-btn";
  nextBtn.setAttribute("aria-label", "Увеличить");
  nextBtn.textContent = "►";

  wrap.append(valEl, prevBtn, track, nextBtn);
  host.appendChild(wrap);

  let prevActiveCount = -1;

  function applyValue(nextVal, pushBackend = true) {
    const clamped = Math.max(min, Math.min(max, Math.round((nextVal - min) / step) * step + min));
    state[key] = clamped;
    const ratio = max === min ? 0 : (clamped - min) / (max - min);
    const activeCount = Math.round(ratio * BAR_COUNT);

    valEl.textContent = formatSliderValue(clamped, unit, signed);
    track.setAttribute("aria-valuenow", String(clamped));

    ticks.forEach((tick, i) => {
      const active = i < activeCount;
      const head = active && i === activeCount - 1;
      tick.classList.toggle("is-active", active);
      tick.classList.toggle("is-head", head);
      if (active && i >= prevActiveCount && prevActiveCount !== -1 && state.animationsEnabled) {
        tick.classList.remove("is-pulse");
        void tick.offsetWidth;
        tick.classList.add("is-pulse");
      }
      if (active) {
        const wave = Math.sin((i / Math.max(1, activeCount)) * Math.PI) * 3;
        tick.style.height = head ? "26px" : `${Math.round(14 + wave)}px`;
      } else {
        tick.style.height = "6px";
      }
    });

    prevActiveCount = activeCount;
    if (key === "bgBlur" || key === "bgBrightness" || key === "panelOpacity") {
      applyThemeVars();
    }
    if (pushBackend) {
      callApi("update_settings", collectSettings());
    }
  }

  function updateFromPointer(clientX) {
    const rect = track.getBoundingClientRect();
    const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    applyValue(min + ratio * (max - min));
  }

  let dragging = false;
  track.addEventListener("pointerdown", (e) => {
    dragging = true;
    track.setPointerCapture(e.pointerId);
    updateFromPointer(e.clientX);
  });
  track.addEventListener("pointermove", (e) => {
    if (dragging) updateFromPointer(e.clientX);
  });
  track.addEventListener("pointerup", () => {
    dragging = false;
  });
  track.addEventListener("keydown", (e) => {
    if (e.key === "ArrowLeft" || e.key === "ArrowDown") {
      e.preventDefault();
      applyValue(state[key] - step);
    } else if (e.key === "ArrowRight" || e.key === "ArrowUp") {
      e.preventDefault();
      applyValue(state[key] + step);
    } else if (e.key === "Home") {
      e.preventDefault();
      applyValue(min);
    } else if (e.key === "End") {
      e.preventDefault();
      applyValue(max);
    }
  });

  prevBtn.addEventListener("click", () => applyValue(state[key] - step));
  nextBtn.addEventListener("click", () => applyValue(state[key] + step));

  sliderRegistry.set(key, applyValue);
  applyValue(Number(host.dataset.value), false);
}

function initToggle(el) {
  const key = el.dataset.toggle;
  const textEl = el.querySelector(".toggle-text");

  function apply(val, pushBackend = true) {
    const on = Boolean(val);
    state[key] = on;
    el.classList.toggle("is-on", on);
    textEl.textContent = on ? "ВКЛЮЧЕНО" : "ВЫКЛЮЧЕНО";
    if (key === "animationsEnabled") {
      applyThemeVars();
    }
    if (pushBackend) {
      callApi("update_settings", collectSettings());
    }
  }

  el.querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => apply(!state[key]));
  });

  toggleRegistry.set(key, apply);
  apply(el.dataset.value === "true", false);
}

function initMeter() {
  const meter = document.getElementById("liveMeter");
  for (let i = 0; i < METER_BARS; i += 1) {
    const bar = document.createElement("span");
    bar.className = "meter-bar";
    meter.appendChild(bar);
  }
}

function updateMeter(level) {
  const pct = state.muted ? 0 : Math.max(0, Math.min(100, Math.round(level * 100)));
  const litCount = Math.round((pct / 100) * METER_BARS);
  const valEl = document.getElementById("meterValue");
  if (valEl) valEl.textContent = state.muted ? "МУТ" : `${pct.toFixed(1).replace(".", ",")}%`;
  const bars = document.querySelectorAll("#liveMeter .meter-bar");
  bars.forEach((bar, i) => {
    const lit = i < litCount;
    bar.classList.toggle("is-lit", lit);
    bar.style.height = lit ? `${10 + Math.round((i / METER_BARS) * 14)}px` : "6px";
  });
}

function collectSettings() {
  return {
    masterVolume: state.muted ? 0 : state.masterVolume,
    inputGain: state.inputGain,
    pitch: state.pitch,
    tune: state.tune,
    indexRate: state.indexRate,
    protect: state.protect,
    selfMonitor: state.selfMonitor,
    noiseGateEnabled: state.noiseGateEnabled,
    noiseGateLevel: state.noiseGateLevel,
    radioEnabled: state.radioEnabled,
    radioMix: state.radioMix,
    highpassEnabled: state.highpassEnabled,
    sampleRate: Number(state.sampleRate),
    f0Method: state.f0Method,
    quality: state.quality || "custom",
    chunkLength: Number(state.chunkLength || 170),
    contextLength: Number(state.contextLength || 550),
    pthPath: state.pthPath,
    indexPath: state.indexPath,
    inputDevice: state.inputDevice,
    outputDevice: state.outputDevice,
    bufferSize: Number(state.bufferSize),
    toggleHotkey: state.toggleHotkey,
    muteHotkey: state.muteHotkey,
    accentColor: state.accentColor,
    textColor: state.textColor,
    bgColor: state.bgColor,
    bgImage: state.bgImage,
    bgBlur: state.bgBlur,
    bgBrightness: state.bgBrightness,
    panelOpacity: state.panelOpacity,
    animationsEnabled: state.animationsEnabled,
  };
}

function applySettings(s) {
  if (!s) return;
  sliderRegistry.forEach((fn, key) => {
    if (key in s) fn(Number(s[key]), false);
  });
  toggleRegistry.forEach((fn, key) => {
    if (key in s) fn(Boolean(s[key]), false);
  });
  if (s.sampleRate) {
    state.sampleRate = Number(s.sampleRate);
    document.getElementById("sampleRateSelect").value = String(state.sampleRate);
  }
  if (s.f0Method) {
    state.f0Method = s.f0Method;
    document.getElementById("f0Select").value = state.f0Method;
  }
  if (s.bufferSize) {
    state.bufferSize = Number(s.bufferSize);
    document.getElementById("bufferSelect").value = String(state.bufferSize);
  }
  if (s.toggleHotkey) state.toggleHotkey = String(s.toggleHotkey).toUpperCase();
  if (s.muteHotkey) state.muteHotkey = String(s.muteHotkey).toUpperCase();
  if (s.accentColor) state.accentColor = s.accentColor;
  if (s.textColor) state.textColor = s.textColor;
  if (s.bgColor) state.bgColor = s.bgColor;
  if (typeof s.bgImage === "string") state.bgImage = s.bgImage;
  state.pthPath = s.pthPath || "";
  state.indexPath = s.indexPath || "";
  applyThemeVars();
  updateHotkeyLabels();
  updateModelLabels();
}

function baseName(p) {
  if (!p) return "Не выбран";
  return p.split(/[\\/]/).pop();
}

function updateModelLabels() {
  const pthEl = document.getElementById("pthPathLabel");
  const idxEl = document.getElementById("indexPathLabel");
  const stateEl = document.getElementById("modelStateLabel");
  pthEl.textContent = baseName(state.pthPath);
  pthEl.title = state.pthPath || "";
  idxEl.textContent = baseName(state.indexPath);
  idxEl.title = state.indexPath || "";

  if (state.pthPath && state.indexPath) {
    stateEl.textContent = "Готово: модель и индекс подключены";
    stateEl.classList.add("is-ok");
  } else if (state.pthPath) {
    stateEl.textContent = "Модель выбрана (без .index)";
    stateEl.classList.remove("is-ok");
  } else {
    stateEl.textContent = "После 50-й эпохи выбери srs.pth и srs.index";
    stateEl.classList.remove("is-ok");
  }
}

function setRunningUI(running) {
  state.running = Boolean(running);
  const pill = document.getElementById("engineStatus");
  const pillText = document.getElementById("engineStatusText");
  const btn = document.getElementById("toggleEngineBtn");
  pill.classList.toggle("is-running", state.running);
  pillText.textContent = state.muted ? "МУТ" : (state.running ? "АКТИВНО" : "ОСТАНОВЛЕНО");
  btn.textContent = state.running ? "ОСТАНОВИТЬ" : "ЗАПУСТИТЬ";
  btn.classList.toggle("is-stop", state.running);
  document.body.classList.toggle("is-running", state.running);
}

function switchTab(tabId) {
  document.querySelectorAll(".tab").forEach((t) => {
    const active = t.dataset.tab === tabId;
    t.classList.toggle("is-active", active);
    t.setAttribute("aria-pressed", String(active));
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("is-active", p.dataset.panel === tabId);
  });
  applySearchFilter();
}

function applySearchFilter() {
  const q = document.getElementById("searchInput").value.trim().toLowerCase();
  const activePanel = document.querySelector(".tab-panel.is-active");
  if (!activePanel) return;
  const rows = activePanel.querySelectorAll(".row");
  let visible = 0;
  rows.forEach((row) => {
    const hay = `${row.textContent} ${row.dataset.search || ""}`.toLowerCase();
    const show = !q || hay.includes(q);
    row.classList.toggle("is-hidden", !show);
    if (show) visible += 1;
  });
  document.getElementById("emptySearch").hidden = visible > 0;
}

function renderPresets() {
  const list = document.getElementById("presetsList");
  list.innerHTML = "";
  if (!state.presets.length) {
    const empty = document.createElement("div");
    empty.className = "preset-empty";
    empty.textContent = "Сохранённых пресетов пока нет.";
    list.appendChild(empty);
    return;
  }
  state.presets.forEach((preset) => {
    const row = document.createElement("div");
    row.className = "row";
    row.dataset.search = preset.name.toLowerCase();

    const label = document.createElement("div");
    label.className = "row-label";
    label.textContent = preset.name;

    const actions = document.createElement("div");
    actions.className = "row-control preset-actions";

    const loadBtn = document.createElement("button");
    loadBtn.type = "button";
    loadBtn.className = "btn-secondary";
    loadBtn.textContent = "Применить";
    loadBtn.addEventListener("click", () => {
      applySettings(preset.settings);
      callApi("update_settings", collectSettings());
      notify(`Пресет «${preset.name}» применён`);
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn-secondary";
    delBtn.textContent = "Удалить";
    delBtn.addEventListener("click", async () => {
      const updated = await callApi("delete_preset", preset.name);
      if (Array.isArray(updated)) {
        state.presets = updated;
        renderPresets();
        notify(`Пресет «${preset.name}» удалён`);
      }
    });

    actions.append(loadBtn, delBtn);
    row.append(label, actions);
    list.appendChild(row);
  });
}

async function refreshDevices() {
  const stateEl = document.getElementById("deviceStateLabel");
  const inSel = document.getElementById("inputDeviceSelect");
  const outSel = document.getElementById("outputDeviceSelect");
  stateEl.textContent = "Обновление списка...";
  const data = await callApi("list_devices");
  if (!data || !Array.isArray(data.inputs)) {
    stateEl.textContent = "Предпросмотр интерфейса (аудио не подключено)";
    inSel.innerHTML = `<option value="">Системный микрофон</option>`;
    outSel.innerHTML = `<option value="">Системный вывод</option>`;
    return;
  }
  inSel.innerHTML = data.inputs
    .map((d) => `<option value="${d.index}">${d.name}</option>`)
    .join("") || `<option value="">Микрофоны не найдены</option>`;
  outSel.innerHTML = data.outputs
    .map((d) => `<option value="${d.index}">${d.name}</option>`)
    .join("") || `<option value="">Выходы не найдены</option>`;

  if (state.inputDevice !== "") inSel.value = String(state.inputDevice);
  if (state.outputDevice !== "") outSel.value = String(state.outputDevice);
  const hasCable = data.outputs.some((d) => /cable|virtual/i.test(d.name));
  stateEl.textContent = hasCable
    ? "Найден виртуальный кабель (VB-Cable)"
    : `Входов: ${data.inputs.length}, выходов: ${data.outputs.length}`;
  stateEl.classList.toggle("is-ok", hasCable);
}

async function toggleEngine() {
  const res = await callApi(state.running ? "stop_audio" : "start_audio", collectSettings());
  if (!res) {
    setRunningUI(!state.running);
    notify(state.running ? "Демо-режим активен" : "Остановлено");
    return;
  }
  setRunningUI(res.running);
  notify(res.message || (res.running ? "Обработка запущена" : "Остановлено"));
}

function toggleMute() {
  state.muted = !state.muted;
  setRunningUI(state.running);
  callApi("update_settings", collectSettings());
  notify(state.muted ? "Микрофон заглушён" : "Микрофон включён");
}

function startBinding(target, btn) {
  bindingTarget = target;
  document.querySelectorAll(".btn-bind").forEach((b) => b.classList.remove("is-listening"));
  btn.classList.add("is-listening");
  btn.textContent = "НАЖМИ КЛАВИШУ...";
  notify("Нажми нужную клавишу (ESC для отмены)");
}

async function syncBackendState() {
  const saved = await callApi("get_initial_state");
  if (saved) {
    applySettings(saved.settings);
    state.presets = Array.isArray(saved.presets) ? saved.presets : [];
    setRunningUI(Boolean(saved.running));
  }
  renderPresets();
  await refreshDevices();
  await refreshVoiceModels();
}

async function refreshVoiceModels() {
  const sel = document.getElementById("voiceModelSelect");
  if (!sel) return;
  const models = await callApi("list_models");
  if (!Array.isArray(models)) return;
  const prev = state.pthPath || "";
  sel.innerHTML = `<option value="">Без модели (эффекты)</option>`;
  models.forEach((m) => {
    const opt = document.createElement("option");
    opt.value = m.pth;
    opt.dataset.index = m.index || "";
    opt.textContent = m.index ? `${m.name} (.pth + .index)` : m.name;
    sel.appendChild(opt);
  });
  sel.value = prev;
  if (sel.value !== prev && prev) {
    const opt = document.createElement("option");
    opt.value = prev;
    opt.dataset.index = state.indexPath || "";
    opt.textContent = prev.split(/[\\/]/).pop();
    sel.appendChild(opt);
    sel.value = prev;
  }
}

function updateHeaderEq(bands) {
  const bars = document.querySelectorAll(".header-eq span");
  bars.forEach((bar, i) => {
    const v = Array.isArray(bands) ? Number(bands[i] || 0) : 0;
    const h = state.muted ? 3 : Math.round(3 + Math.min(1, v) * 14);
    bar.style.height = `${h}px`;
    bar.style.opacity = state.muted ? "0.2" : String(0.35 + Math.min(1, v) * 0.65);
  });
}

function initSnow() {
  const canvas = document.getElementById("snowCanvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  let w = 0;
  let h = 0;
  const flakes = [];
  const count = 48;

  function resize() {
    w = canvas.width = window.innerWidth;
    h = canvas.height = window.innerHeight;
  }
  resize();
  window.addEventListener("resize", resize);

  for (let i = 0; i < count; i += 1) {
    flakes.push({
      x: Math.random() * window.innerWidth,
      y: Math.random() * window.innerHeight,
      r: 1.5 + Math.random() * 2.6,
      vy: 0.35 + Math.random() * 0.85,
      vx: -0.25 + Math.random() * 0.5,
      alpha: 0.28 + Math.random() * 0.48,
      phase: Math.random() * Math.PI * 2,
    });
  }

  function frame() {
    ctx.clearRect(0, 0, w, h);
    const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (state.animationsEnabled && !reduced) {
      for (let i = 0; i < flakes.length; i += 1) {
        const f = flakes[i];
        f.phase += 0.015;
        f.x += f.vx + Math.sin(f.phase) * 0.22;
        f.y += f.vy;
        if (f.y > h + 8) {
          f.y = -8;
          f.x = Math.random() * w;
        }
        if (f.x < -8) f.x = w + 8;
        if (f.x > w + 8) f.x = -8;
        const grad = ctx.createRadialGradient(f.x, f.y, 0, f.x, f.y, f.r);
        grad.addColorStop(0, `rgba(255, 255, 255, ${f.alpha})`);
        grad.addColorStop(1, "rgba(255, 255, 255, 0)");
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
        ctx.fill();
      }
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
}

async function bootstrap() {
  if (bootstrapped) return;
  bootstrapped = true;

  document.querySelectorAll("[data-bar-slider]").forEach(renderBarSlider);
  document.querySelectorAll("[data-toggle]").forEach(initToggle);
  initMeter();
  initSnow();
  applyThemeVars();
  updateHotkeyLabels();

  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => switchTab(tab.dataset.tab));
  });

  document.getElementById("searchInput").addEventListener("input", applySearchFilter);
  document.getElementById("toggleEngineBtn").addEventListener("click", toggleEngine);
  document.getElementById("refreshDevicesBtn").addEventListener("click", refreshDevices);

  const voiceModelSelect = document.getElementById("voiceModelSelect");
  if (voiceModelSelect) {
    voiceModelSelect.addEventListener("change", (e) => {
      const opt = e.target.selectedOptions[0];
      state.pthPath = e.target.value || "";
      state.indexPath = opt && opt.dataset.index ? opt.dataset.index : "";
      updateModelLabels();
      callApi("update_settings", collectSettings());
      notify(state.pthPath ? `Голос выбран: ${opt.textContent}` : "Режим без модели");
    });
  }
  const refreshVoicesBtn = document.getElementById("refreshVoicesBtn");
  if (refreshVoicesBtn) {
    refreshVoicesBtn.addEventListener("click", async () => {
      await refreshVoiceModels();
      notify("Список голосов обновлён");
    });
  }

  document.getElementById("pickPthBtn").addEventListener("click", async () => {
    const path = await callApi("pick_file", "pth");
    if (path) {
      state.pthPath = path;
      updateModelLabels();
      callApi("update_settings", collectSettings());
      notify("Файл .pth выбран");
    }
  });

  document.getElementById("pickIndexBtn").addEventListener("click", async () => {
    const path = await callApi("pick_file", "index");
    if (path) {
      state.indexPath = path;
      updateModelLabels();
      callApi("update_settings", collectSettings());
      notify("Файл .index выбран");
    }
  });

  document.getElementById("clearModelBtn").addEventListener("click", () => {
    state.pthPath = "";
    state.indexPath = "";
    updateModelLabels();
    callApi("update_settings", collectSettings());
    notify("Пути к модели сброшены");
  });

  document.getElementById("pickBgBtn").addEventListener("click", async () => {
    const dataUrl = await callApi("pick_file", "image");
    if (dataUrl) {
      state.bgImage = dataUrl;
      applyThemeVars();
      callApi("update_settings", collectSettings());
      notify("Фон обновлён");
    }
  });

  document.getElementById("resetBgBtn").addEventListener("click", () => {
    state.bgImage = "";
    applyThemeVars();
    callApi("update_settings", collectSettings());
    notify("Установлен фон: зимний лес");
  });

  const solidBgBtn = document.getElementById("solidBgBtn");
  if (solidBgBtn) {
    solidBgBtn.addEventListener("click", () => {
      state.bgImage = "none";
      applyThemeVars();
      callApi("update_settings", collectSettings());
      notify("Установлен однотонный фон");
    });
  }

  document.getElementById("accentColorPicker").addEventListener("input", (e) => {
    state.accentColor = e.target.value;
    applyThemeVars();
    callApi("update_settings", collectSettings());
  });
  document.getElementById("textColorPicker").addEventListener("input", (e) => {
    state.textColor = e.target.value;
    applyThemeVars();
    callApi("update_settings", collectSettings());
  });
  document.getElementById("bgColorPicker").addEventListener("input", (e) => {
    state.bgColor = e.target.value;
    applyThemeVars();
    callApi("update_settings", collectSettings());
  });

  document.getElementById("resetThemeBtn").addEventListener("click", () => {
    Object.assign(state, DEFAULT_THEME);
    sliderRegistry.get("bgBlur")(DEFAULT_THEME.bgBlur, false);
    sliderRegistry.get("bgBrightness")(DEFAULT_THEME.bgBrightness, false);
    sliderRegistry.get("panelOpacity")(DEFAULT_THEME.panelOpacity, false);
    toggleRegistry.get("animationsEnabled")(DEFAULT_THEME.animationsEnabled, false);
    applyThemeVars();
    callApi("update_settings", collectSettings());
    notify("Тема сброшена к чёрно-белой");
  });

  document.getElementById("bindToggleBtn").addEventListener("click", (e) => startBinding("toggleHotkey", e.currentTarget));
  document.getElementById("bindMuteBtn").addEventListener("click", (e) => startBinding("muteHotkey", e.currentTarget));

  ["sampleRateSelect", "f0Select", "qualitySelect", "bufferSelect", "inputDeviceSelect", "outputDeviceSelect"].forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener("change", (e) => {
      const map = {
        sampleRateSelect: "sampleRate",
        f0Select: "f0Method",
        qualitySelect: "quality",
        bufferSelect: "bufferSize",
        inputDeviceSelect: "inputDevice",
        outputDeviceSelect: "outputDevice",
      };
      state[map[id]] = e.target.value;
      callApi("update_settings", collectSettings());
    });
  });

  document.getElementById("savePresetBtn").addEventListener("click", async () => {
    const input = document.getElementById("presetNameInput");
    const name = input.value.trim();
    if (!name) {
      notify("Введите название пресета");
      input.focus();
      return;
    }
    const updated = await callApi("save_preset", name, collectSettings());
    if (Array.isArray(updated)) {
      state.presets = updated;
    } else {
      state.presets = state.presets.filter((p) => p.name !== name);
      state.presets.push({ name, settings: collectSettings() });
    }
    input.value = "";
    renderPresets();
    notify(`Пресет «${name}» сохранён`);
  });

  document.addEventListener("keydown", (e) => {
    if (bindingTarget) {
      e.preventDefault();
      if (e.key === "Escape") {
        bindingTarget = null;
        updateHotkeyLabels();
        notify("Назначение клавиши отменено");
        return;
      }
      const keyName = e.key.length === 1 ? e.key.toUpperCase() : e.key.toUpperCase();
      state[bindingTarget] = keyName;
      bindingTarget = null;
      updateHotkeyLabels();
      callApi("update_settings", collectSettings());
      notify(`Клавиша назначена: ${keyName}`);
      return;
    }

    if (e.key === "Escape") {
      const search = document.getElementById("searchInput");
      if (search.value) {
        search.value = "";
        applySearchFilter();
      }
    } else if (e.key.toUpperCase() === state.toggleHotkey.toUpperCase()) {
      e.preventDefault();
      toggleEngine();
    } else if (e.key.toUpperCase() === state.muteHotkey.toUpperCase()) {
      e.preventDefault();
      toggleMute();
    }
  });

  renderPresets();
  const initialHash = (window.location.hash || "").replace("#", "");
  if (["voice", "model", "train", "devices", "effects", "personalization", "presets"].includes(initialHash)) {
    switchTab(initialHash);
  }

  let trainAudioPath = "";
  const trainAudioLabel = document.getElementById("trainAudioLabel");
  const startTrainBtn = document.getElementById("startTrainBtn");
  const stopTrainBtn = document.getElementById("stopTrainBtn");
  const trainStageLabel = document.getElementById("trainStageLabel");
  const trainMetricsLabel = document.getElementById("trainMetricsLabel");
  const trainLogLabel = document.getElementById("trainLogLabel");

  const pickTrainAudioBtn = document.getElementById("pickTrainAudioBtn");
  if (pickTrainAudioBtn) {
    pickTrainAudioBtn.addEventListener("click", async () => {
      const p = await callApi("pick_file", "audio");
      if (p) {
        trainAudioPath = p;
        const name = p.split(/[\\/]/).pop();
        if (trainAudioLabel) trainAudioLabel.textContent = name;
        const nameInput = document.getElementById("trainModelNameInput");
        if (nameInput && !nameInput.value.trim()) {
          nameInput.value = name.replace(/\.[^.]+$/, "").replace(/[^a-zA-Z0-9_]+/g, "_").toLowerCase();
        }
        notify("Аудио для обучения выбрано");
      }
    });
  }

  if (startTrainBtn) {
    startTrainBtn.addEventListener("click", async () => {
      const modelName = document.getElementById("trainModelNameInput")?.value || "";
      const epochs = Number(document.getElementById("trainEpochsSelect")?.value || 150);
      const batchSize = Number(document.getElementById("trainBatchSelect")?.value || 8);
      const sr = Number(document.getElementById("sampleRateSelect")?.value || 48000);
      const applioDir = document.getElementById("trainApplioDirInput")?.value || "D:\\rvc_train\\Applio";
      const res = await callApi("start_training", trainAudioPath, modelName, epochs, batchSize, sr, applioDir);
      notify(res?.message || "Не удалось запустить обучение");
      if (res?.ok) {
        startTrainBtn.disabled = true;
        if (stopTrainBtn) stopTrainBtn.disabled = false;
      }
    });
  }

  if (stopTrainBtn) {
    stopTrainBtn.addEventListener("click", async () => {
      await callApi("stop_training");
      startTrainBtn.disabled = false;
      stopTrainBtn.disabled = true;
      notify("Обучение остановлено");
    });
  }

  setInterval(async () => {
    const t = await callApi("get_training_status");
    if (!t || typeof t !== "object") return;
    if (trainStageLabel) {
      trainStageLabel.textContent = t.stage || "ОЖИДАНИЕ";
      trainStageLabel.classList.toggle("is-ok", t.stage === "ГОТОВО");
    }
    if (trainMetricsLabel) {
      const ep = Number(t.epoch || 0);
      const tot = Number(t.totalEpochs || 0);
      const ratio = tot > 0 ? Math.max(0, Math.min(1, ep / tot)) : 0;
      const width = 20;
      const filled = Math.floor(ratio * width);
      const partial = ratio * width - filled;
      let bar = "█".repeat(filled);
      if (filled < width) {
        bar += partial > 0.25 ? "▓" : "░";
        bar += "░".repeat(Math.max(0, width - filled - 1));
      }
      const pct = Math.round(ratio * 100);
      const lossTxt = t.loss ? ` | Loss: ${t.loss}` : "";
      trainMetricsLabel.textContent = `${bar} ${pct}% | ${ep} / ${tot}${lossTxt}`;
    }
    if (trainLogLabel && t.log) trainLogLabel.textContent = t.log;
    if (startTrainBtn && stopTrainBtn) {
      startTrainBtn.disabled = Boolean(t.running);
      stopTrainBtn.disabled = !t.running;
    }
    if (t.stage === "ГОТОВО" && t.pthPath && state.pthPath !== t.pthPath) {
      state.pthPath = t.pthPath;
      if (t.indexPath) state.indexPath = t.indexPath;
      updateModelLabels();
      refreshVoiceModels();
      callApi("update_settings", collectSettings());
      notify("Модель обучена и подключена во вкладке МОДЕЛЬ");
    }
  }, 1500);
  await syncBackendState();

  setInterval(async () => {
    const res = await callApi("get_meter");
    if (res && typeof res === "object") {
      updateMeter(Number(res.meter || 0));
      updateHeaderEq(res.eq || []);
    } else if (typeof res === "number") {
      updateMeter(res);
      updateHeaderEq([res * 0.8, res, res * 0.9, res * 0.6, res * 0.4]);
    } else if (state.running) {
      const m = 0.08 + Math.random() * 0.45;
      updateMeter(m);
      updateHeaderEq([m * 0.8, m, m * 0.9, m * 0.6, m * 0.5]);
    } else {
      updateMeter(0);
      updateHeaderEq([0, 0, 0, 0, 0]);
    }
  }, 85);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", bootstrap);
} else {
  bootstrap();
}
window.addEventListener("pywebviewready", async () => {
  await bootstrap();
  await syncBackendState();
});
