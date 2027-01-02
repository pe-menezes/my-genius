// The browser in the hand of the person, and the button that opens it.
//
// The screen is drawn by noVNC over a WebSocket of this page. Every text shown comes from a data- attribute
// that the page wrote. Nothing seen or typed is logged, kept or put in the address: keys go straight to the
// channel, one press and release at a time.

import RFB from "./novnc/core/rfb.js";
import KeyTable from "./novnc/core/input/keysym.js";
import keysyms from "./novnc/core/input/keysymdef.js";
import { getKeysym } from "./novnc/core/input/util.js";
import { initLogging } from "./novnc/core/util/logging.js";

// The signs that the keyboard of the screen holds, by code point. Nothing else is sent.
const PASS = [
  [0x20, 0x7e], [0xc0, 0xff],
  0xa1, 0xa2, 0xa3, 0xa5, 0xa7, 0xa8, 0xa9, 0xaa, 0xab, 0xae, 0xb0, 0xb1, 0xb2, 0xb3,
  0xb4, 0xb5, 0xb7, 0xb9, 0xba, 0xbb, 0xbc, 0xbd, 0xbe, 0xbf,
  0x2013, 0x2014, 0x2018, 0x2019, 0x201c, 0x201d, 0x2022, 0x2026, 0x20ac, 0x2122,
];
const PASSES = new Set();
for (const item of PASS) {
  if (Array.isArray(item)) for (let sign = item[0]; sign <= item[1]; sign++) PASSES.add(sign);
  else PASSES.add(item);
}
const PASTE_MAX = 4096;
const WIDTH_MIN = 500, WIDTH_MAX = 1920;
const WAITS = [500, 1000, 2000, 5000];
const SECOND_LOOK_MS = 1500, AWAY_LOOK_MS = 5000;
const HOLD_MS = 450, SLOP_PX = 8, NOTE_MS = 4000;
const STEP = 120;
// One wheel step moves the window 120 px; noVNC sends one step for each 50 of delta it gets.
const NOVNC_STEP = 50, MAX_STEPS = 10;
const FILL = "_ ".repeat(20) + "_";
// Fewer letters than this left in the phone's field and it gets the filler back; a new value
// that keeps fewer of the old one's first letters, and is not the old one cut short, was
// filled whole.
const FILL_MIN = 10, FILL_MAX = 400;

const touch = matchMedia("(pointer: coarse)").matches;
const by = (id) => document.getElementById(id);

const page = document.querySelector("main.window");
if (page) windowPage();
else openButton();

// The state that this page answers now: "" with none on it (they are signed out), null with no answer.
async function stateNow() {
  try {
    const reply = await fetch(location.pathname, {
      cache: "no-store", redirect: "manual", credentials: "same-origin",
    });
    if (reply.type === "opaqueredirect") return "";
    // An error page of what is in front, while the service restarts, is no connection yet: a load would
    // land on it, and it never comes back by itself.
    if (reply.status >= 500) return null;
    const found = new DOMParser()
      .parseFromString(await reply.text(), "text/html")
      .querySelector("[data-state]");
    return found ? found.dataset.state : "";
  } catch {
    return null;
  }
}

// The button that opens it sends the shape of the space that the browser will fill, once. When the assistant
// is the one who asked for it, they already said yes to that in the chat, and it opens by itself.
function openButton() {
  const form = document.querySelector("form[data-opening]");
  if (!form) return;
  const button = form.querySelector("button");
  const label = button.textContent;
  let sent = false;
  form.addEventListener("submit", (event) => {
    if (sent) { event.preventDefault(); return; }
    sent = true;
    const wide = innerWidth;
    const high = innerHeight - Number(form.dataset.bar) - (touch ? Number(form.dataset.tools) : 0);
    const scale = wide < WIDTH_MIN ? WIDTH_MIN / wide : wide > WIDTH_MAX ? WIDTH_MAX / wide : 1;
    for (const [name, value] of [["width", wide * scale], ["height", high * scale]]) {
      const field = document.createElement("input");
      Object.assign(field, { type: "hidden", name, value: String(Math.round(value)) });
      form.append(field);
    }
    button.textContent = form.dataset.opening;
    button.setAttribute("aria-disabled", "true");
  });
  addEventListener("pageshow", (event) => {
    if (!event.persisted) return;
    sent = false;
    button.textContent = label;
    button.removeAttribute("aria-disabled");
    for (const field of form.querySelectorAll("input[type=hidden]")) field.remove();
  });
  if (form.hasAttribute("data-now")) form.requestSubmit();
}

// ---- the page of an open window
function windowPage() {
  initLogging("none");
  const hands = page.dataset.state === "person";
  const say = page.dataset;
  const stage = by("stage"), screen = by("screen"), layer = by("layer"), now = by("now");
  const cover = by("cover"), away = by("away"), note = by("note");
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);
  let typed = null;
  if (hands) {
    typed = by(touch ? "secret" : "typed");
    by(touch ? "typed" : "secret").remove();
  }
  const canvas = () => screen.querySelector("canvas");
  let rfb = null, live = false, ended = null, timer = 0, asking = false, tries = 0;
  let leaving = false, awayShown = false, focus = null;

  // The field leaves the page before the page goes, by any way out: the phone then offers to
  // keep nothing typed. A page that comes back from the browser's cache loads anew.
  const leave = () => {
    leaving = true;
    clearTimeout(timer);
    if (typed) typed.remove();
  };
  // To the address alone: the notice of a refused "Abrir" is over when the window is.
  const reload = () => { leave(); location.replace(location.pathname); };
  addEventListener("pagehide", leave);
  addEventListener("pageshow", (event) => { if (event.persisted) location.reload(); });
  document.querySelector("a.window-back").addEventListener("click", (event) => {
    // A click that opens the accounts in another tab or window keeps this page as it is.
    const elsewhere = event.metaKey || event.ctrlKey || event.shiftKey || event.altKey;
    if (event.button === 0 && !elsewhere) leave();
  });

  const tell = (text) => {
    note.textContent = text;
    note.hidden = !text;
    clearTimeout(tell.timer);
    if (text) tell.timer = setTimeout(() => tell(""), NOTE_MS);
  };
  const shade = (text) => {
    cover.firstElementChild.textContent = text;
    cover.hidden = !text;
  };
  const showAway = (shown) => {
    awayShown = shown;
    if (away) away.hidden = !shown;
    if (shown) { shade(""); now.textContent = ""; }
  };

  // -- the channel: back by itself, the state asked first, no fight with another device
  function connect() {
    clearTimeout(timer);
    ended = null;
    showAway(false);
    now.textContent = tries ? say.sayLost : say.sayConnecting;
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const socket = new WebSocket(`${scheme}://${location.host}${page.dataset.live}`);
    socket.addEventListener("close", (event) => { ended = event.code; });
    rfb = new RFB(screen, socket, { shared: true });
    Object.assign(rfb, {
      viewOnly: !hands, scaleViewport: true, resizeSession: false, focusOnClick: false,
      background: "transparent",
    });
    rfb.addEventListener("connect", () => {
      live = true;
      tries = 0;
      shade("");
      now.textContent = hands ? say.sayWithYou : say.sayWatching;
      fit();
      if (hands && !touch) typed.focus({ preventScroll: true });
    });
    rfb.addEventListener("disconnect", () => {
      live = false;
      rfb = null;
      if (!leaving) lost(ended, false);
    });
  }

  function wait() { return WAITS[Math.min(Math.max(tries - 1, 0), WAITS.length - 1)]; }

  async function lost(code, again) {
    clearTimeout(timer);
    if (document.hidden || asking || leaving) return;
    if (!awayShown && code !== 1000) { shade(say.sayLost); now.textContent = say.sayLost; }
    asking = true;
    const state = await stateNow();
    asking = false;
    if (leaving) return;
    if (state !== null && state !== page.dataset.state) { reload(); return; }
    if (state === null) {
      tries++;
      shade(say.sayLost);
      now.textContent = say.sayLost;
      timer = setTimeout(() => lost(code, again), wait());
      return;
    }
    if (code === 1000 && hands) {
      // A window that has just ended may still answer "person" for a moment: another device
      // is said only on the second look, and then the page keeps asking.
      if (again) showAway(true);
      timer = setTimeout(() => lost(1000, true), awayShown ? AWAY_LOOK_MS : SECOND_LOOK_MS);
      return;
    }
    tries++;
    timer = setTimeout(connect, tries > 1 ? wait() : 0);
  }

  if (away) by("here").addEventListener("click", () => { tries = 0; connect(); });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden || live || rfb || leaving) return;
    tries = 0;
    lost(awayShown ? 1000 : ended, awayShown);
  });

  // -- the size: the whole window in sight; with the phone keyboard open, the full width and
  // the tapped point in sight
  function fit() {
    const view = window.visualViewport;
    page.style.height = `${view ? view.height * view.scale : innerHeight}px`;
    if (!view || view.scale < 1.01) page.style.top = `${view ? view.offsetTop : 0}px`;
    page.toggleAttribute("data-zoomed", Boolean(view) && view.scale > 1.01);
    const writing = touch && typed !== null && document.activeElement === typed;
    page.toggleAttribute("data-writing", writing);
    const drawn = canvas();
    if (!drawn || !drawn.width || !live) return;
    const wide = stage.clientWidth, high = stage.clientHeight;
    const scale = writing ? wide / drawn.width : Math.min(wide / drawn.width, high / drawn.height);
    const width = Math.floor(drawn.width * scale), height = Math.floor(drawn.height * scale);
    let top = Math.max(0, Math.floor((high - height) / 2));
    if (writing && height > high) {
      top = -Math.round(Math.min(Math.max((focus ?? 0) * height - high * 0.45, 0), height - high));
    }
    Object.assign(screen.style, {
      width: `${width}px`, height: `${height}px`,
      left: `${Math.floor((wide - width) / 2)}px`, top: `${top}px`,
    });
  }
  window.visualViewport?.addEventListener("resize", fit);
  window.visualViewport?.addEventListener("scroll", fit);
  addEventListener("resize", fit);

  if (hands) handsOn();
  connect();

  // -- everything below exists only in the person's hand
  function handsOn() {
    function press(keysym, ...held) {
      if (!live || !rfb) { tell(say.sayOffline); return false; }
      if (!keysym) return true;
      for (const key of held) rfb.sendKey(key, null, true);
      rfb.sendKey(keysym, null, true);
      rfb.sendKey(keysym, null, false);
      for (const key of [...held].reverse()) rfb.sendKey(key, null, false);
      return true;
    }
    const sends = (letter) => letter === "\n" || letter === "\t" || PASSES.has(letter.codePointAt(0));
    function type(text) {
      let odd = false;
      const clean = text.normalize("NFC").replace(/\r\n?/g, "\n").replace(/\u00a0/g, " ");
      for (const letter of clean) {
        const sign = letter.codePointAt(0);
        let sent = true;
        if (letter === "\n") sent = press(KeyTable.XK_Return);
        else if (letter === "\t") sent = press(KeyTable.XK_Tab);
        else if (PASSES.has(sign)) sent = press(keysyms.lookup(sign));
        else odd = true;
        if (!sent) return;
      }
      if (odd) tell(say.sayOdd);
    }
    function paste(text) {
      if (!text) return;
      const clean = text.normalize("NFC").replace(/\r\n?/g, "\n");
      if ([...clean].length > PASTE_MAX) { tell(say.sayTooLong); return; }
      type(clean);
    }

    // The field that takes the typing: the difference between its old and new value becomes
    // keys. On a phone it is full of filler so erasing works; a value replaced whole (a
    // password manager filling it) types the new text and erases nothing.
    let last = FILL, inside = false;
    const reset = () => {
      typed.value = last = FILL;
      typed.setSelectionRange(FILL.length, FILL.length);
    };
    function send() {
      const text = typed.value;
      let same = 0;
      while (same < last.length && same < text.length && last[same] === text[same]) same++;
      const whole = same < FILL_MIN && !last.startsWith(text);
      if (!whole) {
        // Only what was sent is erased: a sign that never passed left nothing to erase.
        for (const letter of last.slice(same)) {
          if (!sends(letter)) continue;
          if (!press(KeyTable.XK_BackSpace)) break;
        }
      }
      type(whole ? text : text.slice(same));
      last = text;
      if (!touch || whole || text.length > FILL_MAX || text.length < FILL_MIN) reset();
    }
    typed.addEventListener("input", (event) => { if (!event.isComposing) send(); });
    typed.addEventListener("compositionend", () => setTimeout(send));
    typed.addEventListener("paste", (event) => {
      event.preventDefault();
      paste(event.clipboardData ? event.clipboardData.getData("text/plain") : "");
    });
    addEventListener("blur", () => { inside = false; });
    const SILENT = new Set([
      "Dead", "Process", "Unidentified", "Shift", "Control", "Alt", "Meta", "AltGraph",
      "CapsLock", "NumLock", "Fn", "OS",
    ]);
    typed.addEventListener("keydown", (event) => {
      if (event.isComposing || event.keyCode === 229 || SILENT.has(event.key)) return;
      const graph = event.getModifierState("AltGraph");
      const command = (event.ctrlKey || event.metaKey) && !graph;
      const letter = event.key.toLowerCase();
      if (event.key.length === 1 && !command) return;
      if (touch && event.key === "Backspace") return;
      // A paste of what was copied outside goes through the field as typing; one of what was
      // copied inside the window stays a key for the window.
      if (command && letter === "v" && !inside) return;
      event.preventDefault();
      if (command && (letter === "c" || letter === "x")) inside = true;
      const held = event.shiftKey ? [KeyTable.XK_Shift_L] : [];
      if (mac && event.metaKey && (event.key === "ArrowLeft" || event.key === "ArrowRight")) {
        press(event.key === "ArrowLeft" ? KeyTable.XK_Home : KeyTable.XK_End, ...held);
        return;
      }
      if (command || (mac && event.altKey)) held.unshift(KeyTable.XK_Control_L);
      else if (event.altKey && !graph) held.unshift(KeyTable.XK_Alt_L);
      press(getKeysym(event), ...held);
    });

    // The mouse of a computer: the focus stays in the field.
    if (!touch) {
      stage.addEventListener("mousedown", () => {
        setTimeout(() => typed.focus({ preventScroll: true }));
      });
    }

    // The wheel and the finger move the window as much as they move.
    const mouse = (target, kind, x, y, buttons) => target.dispatchEvent(new MouseEvent(kind, {
      clientX: x, clientY: y, buttons, button: 0, bubbles: true, cancelable: true,
    }));
    const spare = [0, 0];
    function roll(x, y, dx, dy) {
      const drawn = canvas();
      if (!drawn || !live) return;
      const scale = screen.clientWidth / drawn.width;
      [dx, dy].forEach((delta, axis) => {
        spare[axis] += delta / scale;
        let steps = Math.trunc(spare[axis] / STEP);
        spare[axis] -= steps * STEP;
        steps = Math.max(-MAX_STEPS, Math.min(MAX_STEPS, steps));
        for (let count = Math.abs(steps); count > 0; count--) {
          drawn.dispatchEvent(new WheelEvent("wheel", {
            clientX: x, clientY: y, [axis ? "deltaY" : "deltaX"]: Math.sign(steps) * NOVNC_STEP,
            bubbles: true, cancelable: true,
          }));
        }
      });
    }
    if (!touch) {
      stage.addEventListener("wheel", (event) => {
        if (!event.isTrusted) return;
        event.preventDefault();
        event.stopPropagation();
        const line = event.deltaMode ? 40 : 1;
        roll(event.clientX, event.clientY, event.deltaX * line, event.deltaY * line);
      }, { capture: true, passive: false });
    }

    // A tap clicks, a drag scrolls, a hold then drag pulls. Two fingers belong to the browser
    // (zoom): the first touch is never held back.
    let finger = null;
    const point = (event) => [event.changedTouches[0].clientX, event.changedTouches[0].clientY];
    function drop() {
      if (!finger) return;
      clearTimeout(finger.timer);
      if (finger.mode === "pull") mouse(window, "mouseup", finger.lastX, finger.lastY, 0);
      finger = null;
    }
    layer.addEventListener("touchstart", (event) => {
      if (event.touches.length > 1 || !canvas()) { drop(); return; }
      const [x, y] = point(event);
      finger = { x, y, lastX: x, lastY: y, mode: "tap" };
      finger.timer = setTimeout(() => {
        if (finger?.mode !== "tap") return;
        finger.mode = "pull";
        mouse(canvas(), "mousemove", x, y, 0);
        mouse(canvas(), "mousedown", x, y, 1);
      }, HOLD_MS);
    }, { passive: false });
    layer.addEventListener("touchmove", (event) => {
      if (event.touches.length > 1 || !finger) { drop(); return; }
      const [x, y] = point(event);
      // Zoomed in, one finger pans the picture (the browser's); only a hold pulls.
      if (page.hasAttribute("data-zoomed") && finger.mode !== "pull") {
        if (Math.hypot(x - finger.x, y - finger.y) > SLOP_PX) drop();
        return;
      }
      event.preventDefault();
      if (finger.mode === "tap" && Math.hypot(x - finger.x, y - finger.y) > SLOP_PX) {
        finger.mode = "roll";
        clearTimeout(finger.timer);
        mouse(canvas(), "mousemove", finger.x, finger.y, 0);
      }
      if (finger.mode === "roll") roll(finger.x, finger.y, finger.lastX - x, finger.lastY - y);
      if (finger.mode === "pull") mouse(window, "mousemove", x, y, 1);
      finger.lastX = x;
      finger.lastY = y;
    }, { passive: false });
    layer.addEventListener("touchend", (event) => {
      if (!finger) return;
      event.preventDefault();
      if (finger.mode !== "tap") { drop(); return; }
      const { x, y } = finger;
      clearTimeout(finger.timer);
      finger = null;
      const box = screen.getBoundingClientRect();
      focus = (y - box.top) / box.height;
      mouse(canvas(), "mousemove", x, y, 0);
      mouse(canvas(), "mousedown", x, y, 1);
      mouse(window, "mouseup", x, y, 0);
      fit();
    }, { passive: false });
    layer.addEventListener("touchcancel", drop);

    // The buttons keep the focus where it was.
    const keep = (id, act) => {
      const button = by(id);
      button.addEventListener("pointerdown", (event) => event.preventDefault());
      button.addEventListener("click", act);
    };
    keep("keys", () => {
      if (document.activeElement === typed) typed.blur();
      else { reset(); typed.focus({ preventScroll: true }); }
    });
    // A window a site opens fills the screen with no button to close it.
    for (const id of ["shut", "shut2"]) keep(id, () => press(0x77, KeyTable.XK_Control_L));
    keep("paste", async () => {
      let text;
      try {
        text = await navigator.clipboard.readText();
      } catch {
        tell(say.sayUnread);
        return;
      }
      paste(text);
    });
    typed.addEventListener("focus", () => { by("keys").setAttribute("aria-pressed", "true"); fit(); });
    typed.addEventListener("blur", () => { by("keys").setAttribute("aria-pressed", "false"); fit(); });

    document.querySelector("form.window-done").addEventListener("submit", () => {
      leave();
      now.textContent = say.sayClosing;
    });
    reset();
  }
}
