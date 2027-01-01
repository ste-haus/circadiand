// URLs are relative so the page also works behind a proxy path prefix.
const AUTH_URL = "auth";
const LIST_URL = "list";
const GROUPS_URL = "groups";
const SCRIPTS_URL = "scripts";

const POLL_INTERVAL_MS = 5000;
const REQUEST_TIMEOUT_MS = 10000;
// Some methods keep trying for a while before they answer.
const POWER_TIMEOUT_MS = 90000;

const ACTION_UP = "up";
const ACTION_DOWN = "down";
const ACTION_TO_STATE = { [ACTION_UP]: "on", [ACTION_DOWN]: "off" };
// What a host that may still change is doing, as in "coming up"
const ACTION_TO_VERB = { [ACTION_UP]: "coming", [ACTION_DOWN]: "going" };
// How long to wait for a host to change before giving up.
const PENDING_LIMIT_MS = 120000;

const LONG_PRESS_MS = 500;
const LONG_PRESS_MOVE_PX = 10;
// The card bounces to show that the hold has registered, before the dialog covers it.
// It starts from the size of a pressed card; see .card:active in style.css.
const BOUNCE_MS = 200;
const BOUNCE_FRAMES = [0.98, 1.04, 1].map((scale) => ({ transform: `scale(${scale})` }));
const TOAST_MS = 6000;
const TIMEOUT_MESSAGE_MS = 5000;
const MESSAGE_FADE_MS = 150;
const MESSAGE_SLIDE_PX = 6;

const MARQUEE_PX_PER_SECOND = 25;
const MARQUEE_GAP_PX = 48;

const MS_PER_SECOND = 1000;
const SECONDS_PER_MINUTE = 60;
const SECONDS_PER_HOUR = 60 * SECONDS_PER_MINUTE;
const SECONDS_PER_DAY = 24 * SECONDS_PER_HOUR;
const MS_PER_HOUR = SECONDS_PER_HOUR * MS_PER_SECOND;
const SECONDS_PER_YEAR = 365 * SECONDS_PER_DAY;

const HEALTH_TO_STATE = { alive: "on", dead: "off" };
const STATE_UNKNOWN = "unknown";
// Presses this soon after a dialog opens may be the second half of a double tap
// on the card. Matches the "arm" animation in style.css.
const ARM_MS = 700;
const NO_UPTIME = { ratio: null, hours: Array(24).fill(null) };
const LABEL_UNMONITORED = "not monitored";
const LABEL_NO_METHOD = "none";
const LABEL_UNGROUPED = "Hosts";

const byId = (id) => document.getElementById(id);

// --- API key storage ---------------------------------------------------------
//
// A remembered key is encrypted in localStorage, with an encryption key that is
// held in IndexedDB and can't be exported. That keeps the API key out of sight of
// anyone browsing or copying localStorage. It does not stop code running on this
// page, or someone with full use of this browser profile.

const STORAGE_KEY = "circadiand.apiKey";
const DB_NAME = "circadiand";
const DB_STORE = "keys";
const DB_ENTRY = "apiKey";
const CIPHER = "AES-GCM";
const CIPHER_KEY_BITS = 256;
const CIPHER_IV_BYTES = 12;

// Browsers only offer Web Crypto over HTTPS or on localhost.
const canRemember = Boolean(window.isSecureContext && crypto.subtle && window.indexedDB);

const toBase64 = (bytes) => btoa(String.fromCharCode(...new Uint8Array(bytes)));
const fromBase64 = (text) => Uint8Array.from(atob(text), (char) => char.charCodeAt(0));

const settled = (request) =>
  new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });

async function withKeyStore(mode, action) {
  const opening = indexedDB.open(DB_NAME, 1);
  opening.onupgradeneeded = () => opening.result.createObjectStore(DB_STORE);
  const db = await settled(opening);
  try {
    return await settled(action(db.transaction(DB_STORE, mode).objectStore(DB_STORE)));
  } finally {
    db.close();
  }
}

async function rememberKey(apiKey) {
  const cipherKey = await crypto.subtle.generateKey(
    { name: CIPHER, length: CIPHER_KEY_BITS },
    false,
    ["encrypt", "decrypt"],
  );
  const iv = crypto.getRandomValues(new Uint8Array(CIPHER_IV_BYTES));
  const data = await crypto.subtle.encrypt(
    { name: CIPHER, iv },
    cipherKey,
    new TextEncoder().encode(apiKey),
  );
  await withKeyStore("readwrite", (store) => store.put(cipherKey, DB_ENTRY));
  localStorage.setItem(STORAGE_KEY, JSON.stringify({ iv: toBase64(iv), data: toBase64(data) }));
}

async function recallKey() {
  const forThisSession = sessionStorage.getItem(STORAGE_KEY);
  if (forThisSession) return forThisSession;

  const saved = localStorage.getItem(STORAGE_KEY);
  if (!saved || !canRemember) return null;
  try {
    const { iv, data } = JSON.parse(saved);
    const cipherKey = await withKeyStore("readonly", (store) => store.get(DB_ENTRY));
    const plain = await crypto.subtle.decrypt(
      { name: CIPHER, iv: fromBase64(iv) },
      cipherKey,
      fromBase64(data),
    );
    return new TextDecoder().decode(plain);
  } catch {
    return null;
  }
}

async function forgetKey() {
  sessionStorage.removeItem(STORAGE_KEY);
  localStorage.removeItem(STORAGE_KEY);
  if (canRemember) {
    await withKeyStore("readwrite", (store) => store.delete(DB_ENTRY)).catch(() => {});
  }
}

async function saveKey(apiKey, remember) {
  await forgetKey();
  if (remember) {
    try {
      await rememberKey(apiKey);
      return;
    } catch (error) {
      console.warn("couldn't remember the API key; keeping it for this session", error);
    }
  }
  sessionStorage.setItem(STORAGE_KEY, apiKey);
}

// --- API ---------------------------------------------------------------------

let apiKey = null;
let serverClockOffsetMs = 0;

const authHeaders = (key) => (key ? { Authorization: `Bearer ${key}` } : {});

/** The server answered, but with an error. */
class StatusError extends Error {}

async function getJson(url, key = apiKey) {
  const response = await fetch(url, {
    headers: authHeaders(key),
    cache: "no-store",
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!response.ok) throw new StatusError(`${url} returned ${response.status}`);

  // Durations use the server's clock, in case this device's is wrong.
  const serverTime = Date.parse(response.headers.get("Date") ?? "");
  if (!Number.isNaN(serverTime)) serverClockOffsetMs = serverTime - Date.now();
  return response.json();
}

/** No answer came back, so the request may or may not have been carried out. */
class NoAnswerError extends Error {}

async function postPower(name, action) {
  const response = await fetch(`${encodeURIComponent(name)}/${action}`, {
    method: "POST",
    headers: authHeaders(apiKey),
    signal: AbortSignal.timeout(POWER_TIMEOUT_MS),
  }).catch((error) => {
    throw new NoAnswerError(error.message);
  });
  if (response.ok) return;
  // A proxy may have replaced the body with its own error page.
  const body = await response.json().catch(() => null);
  throw new Error(typeof body?.detail === "string" ? body.detail : `error ${response.status}`);
}

// --- Hosts -------------------------------------------------------------------

function formatDuration(seconds) {
  if (seconds < SECONDS_PER_MINUTE) return "<1m";
  if (seconds < SECONDS_PER_HOUR) return `${Math.floor(seconds / SECONDS_PER_MINUTE)}m`;
  if (seconds < SECONDS_PER_DAY) return `${Math.floor(seconds / SECONDS_PER_HOUR)}h`;
  if (seconds < SECONDS_PER_YEAR) return `${Math.floor(seconds / SECONDS_PER_DAY)}d`;
  return `${Math.floor(seconds / SECONDS_PER_YEAR)}y`;
}

const formatTimestamp = (date) =>
  date.toLocaleString(undefined, {
    year: date.getFullYear() === new Date().getFullYear() ? undefined : "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
    timeZoneName: "short",
  });

const formatTime = (ms) =>
  new Date(ms).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

/** Rounds down, so that only a host that was never off gets 100%. */
const formatPercent = (ratio) => `${Math.floor(ratio * 10000) / 100}%`;

function describeHour(ratio) {
  if (ratio === null) return ["unknown", "no data"];
  if (ratio === 1) return ["all", "on"];
  if (ratio === 0) return ["none", "off"];
  return ["part", `on ${formatPercent(ratio)}`];
}

function describeUptime({ ratio, hours }) {
  if (ratio === null) return "";
  const isPartial = hours.includes(null);
  const span = `the last ${hours.length} hours${isPartial ? ", where known" : ""}`;
  return `On for ${formatPercent(ratio)} of ${span}`;
}

function updateUptime(strip, uptime) {
  while (strip.children.length < uptime.hours.length) {
    const mark = document.createElement("span");
    mark.className = "hour";
    strip.append(mark);
  }
  uptime.hours.forEach((ratio, index) => {
    const [on, text] = describeHour(ratio);
    const begin = Date.now() - (uptime.hours.length - index) * MS_PER_HOUR;
    const mark = strip.children[index];
    mark.dataset.on = on;
    mark.title = `${formatTime(begin)}–${formatTime(begin + MS_PER_HOUR)}: ${text}`;
  });
}

const stateOf = (host) => HEALTH_TO_STATE[host?.health?.state] ?? STATE_UNKNOWN;

let hosts = {};
let groups = []; // [{ name, hosts }], in the order to show them
const cards = new Map(); // host name -> list item
const sections = new Map(); // group name -> section
const pending = new Map(); // host name -> { action, deadline }
const failures = new Map(); // host name -> { element, resolvedBy, warning }

/** Say which action a host is missing for its state, or return "" if it has it. */
function describeLock({ power }, state) {
  if (state === STATE_UNKNOWN) {
    return power[ACTION_UP] || power[ACTION_DOWN] ? "" : "Can't be brought up or down";
  }
  const action = state === "on" ? ACTION_DOWN : ACTION_UP;
  return power[action] ? "" : `Can't be brought ${action}`;
}

/** Say what a pending host is doing, or return "" if it isn't pending. */
const describePending = (name) =>
  pending.has(name) ? `turning ${ACTION_TO_STATE[pending.get(name).action]}…` : "";

/** Scroll a card's name if it's wider than the space for it. */
function fitName(marquee) {
  const name = marquee.querySelector(".name");
  const width = name.getBoundingClientRect().width;
  const space = marquee.parentElement;
  const available = space.clientWidth - parseFloat(getComputedStyle(space).paddingLeft);
  if (width <= available) {
    marquee.removeAttribute("data-copy");
    return;
  }
  const distance = width + MARQUEE_GAP_PX;
  marquee.style.setProperty("--gap", `${MARQUEE_GAP_PX}px`);
  marquee.style.setProperty("--distance", `${distance}px`);
  marquee.style.setProperty("--duration", `${distance / MARQUEE_PX_PER_SECOND}s`);
  marquee.dataset.copy = name.textContent;
}

// Fires when a card first appears or is resized, and when the font loads.
const nameObserver = new ResizeObserver((entries) => {
  const changed = new Set(entries.map(({ target }) => target.closest(".hostname")));
  for (const hostname of changed) fitName(hostname.querySelector(".marquee"));
});

/** Show a name in an element that has the hostname markup. */
function showName(element, name) {
  element.querySelector(".name").textContent = name.toLowerCase();
}

/** A hostname to put in a message. */
function hostLabel(name) {
  const label = document.createElement("span");
  label.className = "host";
  label.textContent = name.toLowerCase();
  return label;
}

/** "up" or "down" to put in a message. */
function actionLabel(action) {
  const label = document.createElement("b");
  label.textContent = action;
  return label;
}

/** Say that a host may still be changing, to put in a message. */
const mayStill = (subject, action) => [
  subject,
  ` may still be ${ACTION_TO_VERB[action]} `,
  actionLabel(action),
  ".",
];

function createCard(name) {
  const item = byId("host-card").content.firstElementChild.cloneNode(true);
  const card = item.querySelector(".card");
  showName(card, name);
  nameObserver.observe(card.querySelector(".hostname"));
  nameObserver.observe(card.querySelector(".name"));
  onPress(card, { tap: () => tapHost(name), hold: () => openPowerDialog(name) });
  return item;
}

function updateCard(item, name) {
  const card = item.querySelector(".card");
  const { ip, health } = hosts[name];
  const state = stateOf(hosts[name]);
  card.dataset.state = state;
  card.toggleAttribute("data-pending", pending.has(name));
  const failure = failures.get(name);
  item.toggleAttribute("data-failed", Boolean(failure));
  item.toggleAttribute("data-warning", Boolean(failure?.warning));
  card.title = state === STATE_UNKNOWN ? (health?.detail ?? "") : "";
  card.querySelector(".ip").textContent = ip ?? "";
  const uptime = health?.uptime ?? NO_UPTIME;
  updateUptime(card.querySelector(".uptime"), uptime);

  const lock = card.querySelector(".lock");
  const lockText = describeLock(hosts[name], state);
  lock.hidden = !lockText;
  lock.title = lockText;

  updateDuration(card.querySelector(".duration"), name, state);

  // Spelled out, because the hourly tooltips would be read out as part of the card
  const label = [
    name.toLowerCase(),
    state === STATE_UNKNOWN ? "" : state,
    card.querySelector(".duration").textContent,
    ip,
    lockText,
    describeUptime(uptime),
    failure ? `last request ${failure.warning ?? "failed"}` : "",
  ];
  card.setAttribute("aria-label", label.filter(Boolean).join(", "));
  card.setAttribute("aria-describedby", canQuickStart(name) ? "help-up" : "help-options");
}

/** Show how long a host has been in its state, or what it's doing instead. */
function updateDuration(duration, name, state) {
  const { health } = hosts[name];
  if (pending.has(name) || state === STATE_UNKNOWN || !health.since) {
    duration.textContent = describePending(name) || (health ? state : LABEL_UNMONITORED);
    duration.removeAttribute("datetime");
    duration.title = "";
    return;
  }
  const since = new Date(health.since);
  const elapsedMs = Date.now() + serverClockOffsetMs - since.getTime();
  duration.textContent = formatDuration(elapsedMs / MS_PER_SECOND);
  duration.dateTime = health.since;
  duration.title = `${state} since ${formatTimestamp(since)}`;
}

/**
 * Sort the hosts into [group name, host names] pairs, leaving out empty groups. Groups
 * keep the order of the config, and hosts without one keep the order of the host list.
 */
function arrangeHosts() {
  const grouped = new Set(groups.flatMap((group) => group.hosts));
  const ungrouped = Object.keys(hosts).filter((name) => !grouped.has(name));
  return [
    ...groups.map((group) => [group.name, group.hosts.filter((name) => name in hosts)]),
    [LABEL_UNGROUPED, ungrouped],
  ].filter(([, members]) => members.length);
}

function createSection(group) {
  const section = byId("host-group").content.firstElementChild.cloneNode(true);
  section.querySelector(".group-name").textContent = group;
  section.querySelector(".hosts").setAttribute("aria-label", group);
  return section;
}

/** Put an element at a position in its parent, unless it's already there. */
function placeAt(parent, index, element) {
  const occupant = parent.children[index] ?? null;
  if (occupant !== element) parent.insertBefore(element, occupant);
}

function renderSections() {
  const arranged = arrangeHosts();
  const focused = document.activeElement;
  const isKeyboardFocus = focused.matches(":focus-visible");
  arranged.forEach(([group, members], index) => {
    if (!sections.has(group)) sections.set(group, createSection(group));
    const section = sections.get(group);
    section.querySelector(".group-name").hidden = !groups.length;
    placeAt(byId("hosts"), index, section);
    const list = section.querySelector(".hosts");
    members.forEach((name, position) => placeAt(list, position, cards.get(name)));
  });

  const shown = new Set(arranged.map(([group]) => group));
  for (const [group, section] of sections) {
    if (shown.has(group)) continue;
    section.remove();
    sections.delete(group);
  }
  // A card loses the focus when it moves to another group.
  if (focused !== document.activeElement && focused.isConnected) {
    focused.focus({ preventScroll: !isKeyboardFocus });
  }
}

// Cards are reused between polls so that their animation doesn't restart.
/** Draw the cards, from a new host list if there is one. */
function renderHosts(latest = null) {
  hosts = latest ?? hosts;
  settlePending({ isFresh: latest !== null });
  for (const [name, item] of cards) {
    if (!(name in hosts)) {
      item.remove();
      cards.delete(name);
    }
  }
  for (const name of Object.keys(hosts)) {
    if (!cards.has(name)) cards.set(name, createCard(name));
    updateCard(cards.get(name), name);
  }
  renderSections();
  filterHosts();
  describeChosenHost();
}

let hasLoaded = false;

const hasWordStartingWith = (text, term) =>
  [...text.matchAll(/[\p{L}\p{N}]+/gu)].some((word) => text.startsWith(term, word.index));

function filterHosts() {
  const term = byId("search").value.trim().toLowerCase();
  let matches = 0;
  for (const [group, members] of arrangeHosts()) {
    const isGroupMatch = groups.length > 0 && hasWordStartingWith(group.toLowerCase(), term);
    let groupMatches = 0;
    for (const name of members) {
      const texts = [name, hosts[name].ip ?? ""];
      const isMatch =
        isGroupMatch || texts.some((text) => text.toLowerCase().includes(term));
      cards.get(name).hidden = !isMatch;
      if (isMatch) groupMatches += 1;
    }
    sections.get(group).hidden = groupMatches === 0;
    matches += groupMatches;
  }
  byId("no-matches").textContent = cards.size ? "No matches" : "No hosts";
  byId("no-matches").hidden = matches > 0 || !hasLoaded;
}

function showBanner(text) {
  const banner = byId("banner");
  const isAppearing = Boolean(text) && banner.hidden;
  if (!text) fadeOut(banner);
  // Setting the same text again would make a screen reader repeat it.
  if (banner.textContent !== text) banner.textContent = text;
  banner.hidden = !text;
  if (isAppearing) fadeIn(banner);
  byId("hosts").toggleAttribute("data-stale", Boolean(text));
}

// --- Messages ----------------------------------------------------------------

const prefersReducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

function fadeIn(element, { slides = true } = {}) {
  const start = { opacity: 0 };
  if (slides && !prefersReducedMotion()) start.transform = `translateY(-${MESSAGE_SLIDE_PX}px)`;
  element.animate([start, {}], { duration: MESSAGE_FADE_MS, easing: "ease-out" });
}

/**
 * Leave a copy of a message fading out where it was, so that the message itself can be
 * removed right away and another can fade in over the same spot.
 */
function fadeOut(element) {
  if (!element.isConnected || element.hidden) return;
  const { left, top, width, height } = element.getBoundingClientRect();
  const ghost = element.cloneNode(true);
  ghost.removeAttribute("id");
  ghost.removeAttribute("role");
  ghost.classList.add("ghost");
  ghost.inert = true;
  Object.assign(ghost.style, {
    left: `${left}px`,
    top: `${top}px`,
    width: `${width}px`,
    height: `${height}px`,
    padding: getComputedStyle(element).padding,
  });
  byId("messages").append(ghost);
  const fading = ghost.animate([{ opacity: 1 }, { opacity: 0 }], {
    duration: MESSAGE_FADE_MS,
    fill: "forwards",
  });
  fading.onfinish = () => ghost.remove();
}

/** Add a message to a box of them. The first one brings the box with it. */
function addMessage(box, element, options) {
  const isFirst = !box.hasChildNodes();
  box.append(element);
  fadeIn(isFirst ? box : element, options);
}

let announcerTimer;

/** Tell screen readers something that's only shown visually. */
function announce(text) {
  clearTimeout(announcerTimer);
  byId("announcer").textContent = text;
  announcerTimer = setTimeout(() => (byId("announcer").textContent = ""), TOAST_MS);
}

const toasts = new Map(); // host name or COPY_TOAST -> { element, timer, shownAt }

function clearToast(name) {
  const shown = toasts.get(name);
  if (!shown) return;
  clearTimeout(shown.timer);
  setElapsed(shown);
  fadeOut(shown.element);
  shown.element.remove();
  toasts.delete(name);
}

/** A copied or moved element starts its animation over, so say where it was. */
function setElapsed({ element, shownAt }) {
  element.style.setProperty("--elapsed", `${performance.now() - shownAt}ms`);
}

/** Show a message about a host for a few seconds, or until it's cleared if `stays`. */
function toast(name, message, { stays = false } = {}) {
  clearToast(name);
  const element = document.createElement("p");
  element.className = "toast";
  element.append(...message);
  addMessage(byId("toasts"), element);
  announce(element.textContent);
  const timer = stays ? null : setTimeout(() => clearToast(name), TOAST_MS);
  toasts.set(name, { element, timer, shownAt: performance.now() });
}

/** An ellipsis that keeps growing; see .dots in style.css. */
function growingDots() {
  const dots = document.createElement("span");
  dots.className = "dots";
  return dots;
}

/** Put the messages in the element that's on top: a dialog, or the page. */
function moveMessages(parent) {
  parent.prepend(byId("messages"));
  for (const shown of toasts.values()) setElapsed(shown);
}

// --- Power -------------------------------------------------------------------

// Whether the latest press is a hold that opened a dialog. Letting go of it over one
// of the dialog's buttons must not press that button.
let isHoldPress = false;
document.addEventListener("pointerdown", () => (isHoldPress = false), { capture: true });

/** Call `tap` for a click, or `hold` for a long touch or right-click. */
function onPress(element, { tap, hold }) {
  let timer;
  let start;
  let wasHeld = false;

  const cancel = () => clearTimeout(timer);
  const held = () => {
    cancel();
    const isTouch = start?.pointerType === "touch";
    // Android reports a long press twice: by this timer and as a context menu.
    if (isTouch && wasHeld) return;
    wasHeld = true;
    isHoldPress = true;
    if (!isTouch || prefersReducedMotion()) {
      hold();
      return;
    }
    element.animate(BOUNCE_FRAMES, { duration: BOUNCE_MS, easing: "ease-out" });
    setTimeout(hold, BOUNCE_MS);
  };

  element.addEventListener("pointerdown", (event) => {
    cancel();
    wasHeld = false;
    start = event;
    // A mouse has right-click instead.
    if (event.button !== 0 || event.pointerType === "mouse") return;
    timer = setTimeout(held, LONG_PRESS_MS);
  });
  element.addEventListener("pointermove", (event) => {
    if (!start) return;
    const distance = Math.hypot(event.clientX - start.clientX, event.clientY - start.clientY);
    if (distance > LONG_PRESS_MOVE_PX) cancel();
  });
  for (const type of ["pointerup", "pointercancel", "pointerleave"]) {
    element.addEventListener(type, cancel);
  }
  // Android sends this for a long press too, sometimes before the timer ends.
  element.addEventListener("contextmenu", (event) => {
    event.preventDefault();
    held();
  });
  // The usual shortcut for a context menu, which macOS browsers don't handle
  element.addEventListener("keydown", (event) => {
    if (event.key !== "F10" || !event.shiftKey) return;
    event.preventDefault();
    hold();
  });
  element.addEventListener("click", (event) => {
    // Releasing a long press also clicks. A keyboard click has no pointer.
    const isKeyboard = event.detail === 0;
    const isDoubleClick = event.detail > 1;
    if ((wasHeld && !isKeyboard) || isDoubleClick) return;
    tap();
  });
}

// Offer "More" only for a message that's been cut short.
const failureObserver = new ResizeObserver((entries) => {
  for (const { target } of entries) {
    const element = target.closest(".failure");
    if (!element || element.hasAttribute("data-expanded")) continue;
    element.querySelector(".more").hidden = target.scrollHeight <= target.clientHeight;
  }
});

/**
 * Report a failure until it's dismissed, retried, or the host reaches `resolvedBy`.
 * If the host may still get there, `warning` says what went wrong instead. With
 * `leaves`, the message goes away by itself, but the card stays marked.
 */
function reportFailure(name, message, { resolvedBy = null, warning = null, leaves = false } = {}) {
  const replacesToast = toasts.has(name);
  clearToast(name);
  clearFailure(name);
  const element = byId("failure").content.firstElementChild.cloneNode(true);
  element.toggleAttribute("data-warning", Boolean(warning));
  element.querySelector(".failure-text").replaceChildren(...message);
  element.querySelector(".dismiss").addEventListener("click", () => {
    clearFailure(name);
    renderHosts();
    const item = cards.get(name);
    const next =
      document.querySelector("dialog[open] .close") ??
      (item?.hidden === false ? item.querySelector(".card") : null) ??
      document.querySelector("#failures .dismiss") ??
      byId("search");
    next.focus();
  });
  const more = element.querySelector(".more");
  more.addEventListener("click", () => {
    const isExpanded = element.toggleAttribute("data-expanded");
    more.textContent = isExpanded ? "Less" : "More";
    more.setAttribute("aria-expanded", String(isExpanded));
  });
  addMessage(byId("failures"), element, { slides: !replacesToast });
  failureObserver.observe(element.querySelector(".failure-text"));
  failures.set(name, { element, resolvedBy, warning });
  if (leaves) setTimeout(() => hideUnused(element), TIMEOUT_MESSAGE_MS);
}

/** Remove a message, but not while it's being read or used. */
function hideUnused(element) {
  if (element.matches(":hover, :focus-within")) {
    setTimeout(() => hideUnused(element), TIMEOUT_MESSAGE_MS);
    return;
  }
  fadeOut(element);
  element.remove();
}

function clearFailure(name) {
  const failure = failures.get(name);
  if (!failure) return;
  failureObserver.unobserve(failure.element.querySelector(".failure-text"));
  fadeOut(failure.element);
  failure.element.remove();
  failures.delete(name);
}

/** Stop waiting for hosts that have changed, gone, or taken too long. */
function settlePending({ isFresh }) {
  const changes = [];
  for (const [name, { action, deadline }] of pending) {
    const state = stateOf(hosts[name]);
    // An old host list, from before the tab was hidden say, doesn't show whether it changed.
    const hasExpired = isFresh && Date.now() > deadline;
    if (!(name in hosts) || state === ACTION_TO_STATE[action] || hasExpired) {
      pending.delete(name);
      if (name in hosts && state !== ACTION_TO_STATE[action]) {
        const message = ["Timed out waiting for ", hostLabel(name), ". ", ...mayStill("It", action)];
        reportFailure(name, message, {
          resolvedBy: ACTION_TO_STATE[action],
          warning: "timed out",
          leaves: true,
        });
      } else {
        clearToast(name);
        if (name in hosts) changes.push(`${name.toLowerCase()} is ${state}.`);
      }
    }
  }
  if (changes.length) announce(changes.join(" "));
  for (const [name, { resolvedBy }] of failures) {
    if (!(name in hosts) || stateOf(hosts[name]) === resolvedBy) clearFailure(name);
  }
}

async function sendPower(name, action) {
  const target = ACTION_TO_STATE[action];
  const isMonitored = Boolean(hosts[name].health);
  const willChange = stateOf(hosts[name]) !== target;
  const attempt = { action, deadline: Date.now() + PENDING_LIMIT_MS };
  clearFailure(name);
  if (willChange) pending.set(name, attempt);
  else pending.delete(name);

  const caveat = isMonitored ? "" : " (not monitored)";
  toast(name, ["Bringing ", actionLabel(action), " ", hostLabel(name), caveat, growingDots()], {
    stays: willChange && isMonitored,
  });
  renderHosts();
  try {
    await postPower(name, action);
    if (!isMonitored) {
      // There'll never be a health check to see it change.
      if (pending.get(name) === attempt) pending.delete(name);
      renderHosts();
    }
  } catch (error) {
    if (pending.get(name) === attempt) pending.delete(name);
    const isUnanswered = error instanceof NoAnswerError;
    const message = isUnanswered
      ? ["Lost contact with circadiand. ", ...mayStill(hostLabel(name), action)]
      : ["Couldn't bring ", actionLabel(action), " ", hostLabel(name), `: ${error.message}`];
    reportFailure(name, message, {
      resolvedBy: willChange && isMonitored ? target : null,
      warning: isUnanswered ? "got no answer" : null,
    });
    renderHosts();
  }
  refresh();
}

/** Whether a tap brings the host up. Any other tap opens the dialog. */
const canQuickStart = (name) =>
  !pending.has(name) && stateOf(hosts[name]) === "off" && Boolean(hosts[name].power[ACTION_UP]);

function tapHost(name) {
  if (canQuickStart(name)) sendPower(name, ACTION_UP);
  else openPowerDialog(name);
}

const powerDialog = byId("power-dialog");
let chosenHost = null;
let openedAt = 0;

function openPowerDialog(name) {
  if (powerDialog.open || !(name in hosts)) return;
  chosenHost = name;
  powerDialog.returnValue = "";
  powerDialog.showModal();
  // Otherwise they'd be dimmed behind the dialog, out of reach of clicks and screen readers.
  moveMessages(powerDialog);
  openedAt = performance.now();
  describeChosenHost();
}

/** List a host's details as [label, value] pairs. */
function listDetails(name) {
  const { health, power } = hosts[name];
  const pendingText = describePending(name);
  const methods = ["Methods", `${power.up ?? LABEL_NO_METHOD} / ${power.down ?? LABEL_NO_METHOD}`];
  if (!health) return [["State", pendingText || LABEL_UNMONITORED], methods];
  const state = HEALTH_TO_STATE[health.state] ?? STATE_UNKNOWN;
  const label = state[0].toUpperCase() + state.slice(1);
  const details = health.since
    ? [[`${label} since`, formatTimestamp(new Date(health.since))]]
    : [["State", state]];
  if (pendingText) details.unshift(["State", pendingText]);
  if (state === STATE_UNKNOWN && health.detail) details.push(["Error", health.detail]);

  const { ratio, hours } = health.uptime ?? NO_UPTIME;
  const knownHours = hours.filter((hour) => hour !== null).length;
  if (ratio !== null) details.push([`${knownHours}h uptime`, formatPercent(ratio)]);
  details.push(methods);
  return details;
}

/** Fill in the power dialog, if it's open. */
function describeChosenHost() {
  if (!powerDialog.open) return;
  const host = hosts[chosenHost];
  if (!host) {
    powerDialog.close("");
    toast(chosenHost, [hostLabel(chosenHost), " was removed."]);
    return;
  }
  const { power } = host;
  showName(powerDialog, chosenHost);
  powerDialog.setAttribute("aria-label", `Power options for ${chosenHost.toLowerCase()}`);
  powerDialog.querySelector(".details").replaceChildren(
    ...listDetails(chosenHost).flatMap(([label, value]) => {
      const term = document.createElement("dt");
      const description = document.createElement("dd");
      term.textContent = label;
      description.textContent = value;
      return [term, description];
    }),
  );
  for (const action of [ACTION_UP, ACTION_DOWN]) {
    const button = byId(`power-${action}`);
    button.disabled = !power[action];
    button.toggleAttribute("data-muted", stateOf(host) === ACTION_TO_STATE[action]);
  }
}

for (const control of [byId("power-up"), byId("power-down")]) {
  control.addEventListener(
    "click",
    (event) => {
      const isDoubleClick = event.detail > 1;
      if (!isDoubleClick && performance.now() - openedAt >= ARM_MS) return;
      event.preventDefault();
      event.stopImmediatePropagation();
    },
    { capture: true },
  );
}

powerDialog.addEventListener("close", () => {
  moveMessages(document.body);
  const action = powerDialog.returnValue;
  if (action && chosenHost in hosts) sendPower(chosenHost, action);
});
const isOutside = (event) => {
  const box = powerDialog.getBoundingClientRect();
  return (
    event.clientX < box.left || event.clientX > box.right ||
    event.clientY < box.top || event.clientY > box.bottom
  );
};
// The press must start on the backdrop too, so that releasing the long press
// that opened the dialog doesn't close it. Closing on the press instead would
// let a touch go through to the card underneath.
let isPressOutside = false;
powerDialog.addEventListener("pointerdown", (event) => {
  isPressOutside = isOutside(event) && !byId("messages").contains(event.target);
});
powerDialog.addEventListener(
  "click",
  (event) => {
    const isKeyboard = event.detail === 0;
    if (!isHoldPress || isKeyboard) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  },
  { capture: true },
);
powerDialog.addEventListener("click", (event) => {
  // A keyboard click has no position.
  if (event.detail > 0 && isPressOutside && isOutside(event)) powerDialog.close("");
  isPressOutside = false;
});

// --- API key dialog ----------------------------------------------------------

const keyDialog = byId("key-dialog");

function askForKey(message = "") {
  if (powerDialog.open) powerDialog.close("");
  pending.clear();
  for (const name of [...toasts.keys()]) clearToast(name);
  for (const name of [...failures.keys()]) clearFailure(name);
  hasLoaded = false;
  renderHosts({});
  showBanner("");
  showKeyError(message);
  byId("key-input").value = "";
  if (!keyDialog.open) keyDialog.showModal();
}

/** Say what's wrong with the key, or with `isWarning`, why it couldn't be checked. */
function showKeyError(message, { isWarning = false } = {}) {
  byId("key-error").textContent = message;
  byId("key-error").toggleAttribute("data-warning", isWarning);
  byId("key-input").setAttribute("aria-invalid", String(Boolean(message) && !isWarning));
}

async function submitKey(event) {
  event.preventDefault();
  const candidate = byId("key-input").value.trim();
  const submit = byId("key-submit");

  submit.disabled = true;
  showKeyError("");
  try {
    // Anything else can't be sent in a header, so it can't be the key.
    const isSendable = /^[\x21-\x7e]+$/.test(candidate);
    const auth = isSendable ? await getJson(AUTH_URL, candidate) : { valid: false };
    if (!auth.valid) {
      showKeyError("Invalid key");
      byId("key-input").select();
      return;
    }
    apiKey = candidate;
    await saveKey(candidate, byId("key-remember").checked);
    byId("key-input").value = "";
    keyDialog.close();
    byId("main").focus();
    refresh();
  } catch {
    showKeyError("Can't reach circadiand", { isWarning: true });
  } finally {
    submit.disabled = false;
    // Disabling the button took the focus away from it.
    if (keyDialog.open && !keyDialog.contains(document.activeElement)) submit.focus();
  }
}

// --- Install menu ------------------------------------------------------------

// Not a string, which could be the name of a host
const COPY_TOAST = Symbol("copy");

const installToggle = byId("install-toggle");
const installMenu = byId("install-menu");
let isMenuSettled = false;

function toggleInstallMenu(isOpen) {
  installMenu.hidden = !isOpen;
  installToggle.setAttribute("aria-expanded", String(isOpen));
}

async function copyText(text) {
  // Browsers only offer the clipboard API over HTTPS or on localhost.
  if (navigator.clipboard) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const field = document.createElement("textarea");
  field.className = "visually-hidden";
  field.readOnly = true;
  field.value = text;
  document.body.append(field);
  field.select();
  const isCopied = document.execCommand("copy");
  field.remove();
  if (!isCopied) throw new Error("the browser refused to copy");
}

async function copyCommand(label, command) {
  let message = `Copied the ${label} install command.`;
  try {
    await copyText(command);
  } catch (error) {
    console.warn("couldn't copy the install command", error);
    message = `Couldn't copy the ${label} install command.`;
  }
  toggleInstallMenu(false);
  installToggle.focus();
  toast(COPY_TOAST, [message]);
}

function createInstallItem({ platform, description, command }) {
  const label = platform[0].toUpperCase() + platform.slice(1);
  const item = document.createElement("li");
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  button.title = description;
  button.addEventListener("click", () => copyCommand(label, command));
  item.append(button);
  return item;
}

/** Fill the menu ahead of time, because Safari only allows copying right after a click. */
async function loadScripts() {
  if (isMenuSettled) return;
  try {
    const scripts = await getJson(SCRIPTS_URL);
    installMenu.replaceChildren(...scripts.map(createInstallItem));
    byId("install").hidden = !scripts.length;
    isMenuSettled = true;
  } catch (error) {
    // Without an SSH key there are no scripts, and asking again won't change that.
    isMenuSettled = error instanceof StatusError;
  }
}

installToggle.addEventListener("click", () => toggleInstallMenu(installMenu.hidden));
document.addEventListener("pointerdown", (event) => {
  if (!byId("install").contains(event.target)) toggleInstallMenu(false);
});
byId("install").addEventListener("focusout", ({ relatedTarget }) => {
  if (relatedTarget && !byId("install").contains(relatedTarget)) toggleInstallMenu(false);
});
byId("install").addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || installMenu.hidden) return;
  toggleInstallMenu(false);
  installToggle.focus();
});

// --- Main loop ---------------------------------------------------------------

let isRefreshing = false;

async function refresh() {
  if (isRefreshing || keyDialog.open) return;
  isRefreshing = true;
  try {
    const auth = await getJson(AUTH_URL);
    if (!auth.valid) {
      const wasRejected = apiKey !== null;
      apiKey = null;
      await forgetKey();
      askForKey(wasRejected ? "Saved key rejected" : "");
      return;
    }
    const [latest, latestGroups] = await Promise.all([getJson(LIST_URL), getJson(GROUPS_URL)]);
    hasLoaded = true;
    groups = latestGroups;
    renderHosts(latest);
    showBanner("");
    loadScripts();
  } catch {
    showBanner(
      cards.size
        ? "Can't reach circadiand. Showing the last known state."
        : "Can't reach circadiand. Retrying…",
    );
  } finally {
    isRefreshing = false;
  }
}

byId("search").addEventListener("input", filterHosts);
byId("key-remember").disabled = !canRemember;
byId("key-remember-hint").hidden = canRemember;
byId("key-form").addEventListener("submit", submitKey);
keyDialog.addEventListener("cancel", (event) => event.preventDefault());
// Browsers let a repeated Escape through even when "cancel" is prevented.
keyDialog.addEventListener("close", () => {
  if (apiKey === null) keyDialog.showModal();
});
// Nothing in a background tab is visible, so it catches up when it's shown again.
const refreshIfVisible = () => document.hidden || refresh();
document.addEventListener("visibilitychange", refreshIfVisible);

apiKey = await recallKey();
await refresh();
setInterval(refreshIfVisible, POLL_INTERVAL_MS);
