"""A fast browser for agents: numbered page views and batched real input.

`look` lists the visible interactive elements as [N] entries mixed with the
page's visible text, and can return a screenshot with the same numbers drawn
on it. `act` runs a batch of actions with real mouse and keyboard events, then
waits only until the page stops changing (never for the network to go idle)
and returns the new view, so one call does what used to take several.

A target is an element number or a description such as "the Send button".
Descriptions are resolved on the live page by Jev (jev.py), which also answers
`check` questions, so an agent can send a whole plan in one call.
"""

import base64
import json
import os
import re
import time

from cdp import CdpError, Chrome
import jev
import control


class ActionError(Exception):
    pass


LOOK_JS = r"""
(budget, offscreen) => {
  const INTERACTIVE = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],' +
    '[role=tab],[role=menuitem],[role=menuitemcheckbox],[role=menuitemradio],[role=option],[role=checkbox],' +
    '[role=radio],[role=switch],[role=combobox],[role=textbox],[role=searchbox],[role=slider],[role=treeitem],' +
    '[contenteditable=""],[contenteditable=true],[tabindex]:not([tabindex="-1"]),[onclick]';
  const vw = innerWidth, vh = innerHeight;
  const clean = (text, max) => { text = (text || '').replace(/\s+/g, ' ').trim(); return text.length > max ? text.slice(0, max - 1) + '…' : text; };
  const shown = (el, r) => {
    if (r.width < 2 || r.height < 2) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity > 0.05;
  };
  const inView = r => r.bottom > 0 && r.right > 0 && r.top < vh && r.left < vw;
  const deepHit = (x, y) => { let hit = document.elementFromPoint(x, y); while (hit && hit.shadowRoot) { const inner = hit.shadowRoot.elementFromPoint(x, y); if (!inner || inner === hit) break; hit = inner; } return hit; };
  const onTop = (el, r) => {
    const x = Math.min(Math.max(r.left + r.width / 2, 1), vw - 1), y = Math.min(Math.max(r.top + r.height / 2, 1), vh - 1);
    const hit = deepHit(x, y);
    return !!hit && (el === hit || el.contains(hit) || hit.contains(el) || (el.getRootNode().host || null) === hit);
  };
  const CONTROL = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],[role=tab],' +
    '[role=menuitem],[role=option],[role=checkbox],[role=radio],[role=switch],[role=combobox],[role=textbox],[role=searchbox]';
  const NATIVE = new Set(['A', 'BUTTON', 'INPUT', 'SELECT', 'TEXTAREA', 'SUMMARY']);
  const interactive = el => el.matches(INTERACTIVE) || (getComputedStyle(el).cursor === 'pointer' && el.parentElement && getComputedStyle(el.parentElement).cursor !== 'pointer');
  const describe = el => {
    const tag = el.tagName.toLowerCase(), type = (el.getAttribute('type') || '').toLowerCase();
    let kind = el.getAttribute('role') || (tag === 'a' ? 'link' : tag === 'input' ? 'input' + (type ? ':' + type : '') : tag);
    if (el.isContentEditable && !el.getAttribute('role')) kind = 'editable';
    const label = el.getAttribute('aria-label') || (el.labels && el.labels[0] && el.labels[0].innerText) ||
      el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('alt') ||
      (tag === 'input' || tag === 'textarea' || tag === 'select' ? '' : el.innerText) || '';
    let line = `${kind} "${clean(label, 80)}"`;
    if (tag === 'select') line += ` = "${clean(el.selectedOptions[0] && el.selectedOptions[0].text, 40)}"`;
    else if ((tag === 'input' || tag === 'textarea') && !['checkbox', 'radio', 'submit', 'button', 'file'].includes(type) && el.value)
      line += type === 'password' ? ' = "••••"' : ` = "${clean(el.value, 60)}"`;
    else if (el.isContentEditable && el.innerText.trim() && label !== el.innerText) line += ` = "${clean(el.innerText, 60)}"`;
    if (el.checked || el.getAttribute('aria-checked') === 'true' || el.getAttribute('aria-selected') === 'true') line += ' (selected)';
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') line += ' (disabled)';
    if (el === document.activeElement || (el.shadowRoot && el.shadowRoot.activeElement)) line += ' (focused)';
    return line;
  };
  const els = [], lines = [], away = [];
  let above = 0, below = 0;
  // OUTER is the description of the listed clickable wrapper around ROOT, if any.
  const walk = (root, outer) => {
    for (const el of root.children || []) {
      if (el.tagName === 'SCRIPT' || el.tagName === 'STYLE' || el.tagName === 'NOSCRIPT' || el.tagName === 'TEMPLATE') continue;
      const r = el.getBoundingClientRect();
      let inner = outer;
      if (interactive(el) && shown(el, r)) {
        // A clickable wrapper (a card, a header) can hold real controls: list it, then what is inside it.
        const wrapper = !NATIVE.has(el.tagName) && el.querySelector(CONTROL);
        if (!inView(r)) { if (r.top >= vh) below++; else above++; if (offscreen) away.push(el); if (!wrapper) continue; }
        else if (onTop(el, r)) {
          const line = describe(el);
          if (line !== outer) { lines.push(['el', els.length, line]); els.push(el); inner = line; }  // Skip exact copies of the wrapper.
          if (!wrapper) continue;
        }
      }
      let text = '';
      for (const node of el.childNodes) if (node.nodeType === 3) text += node.textContent;
      text = clean(text, 200);
      if (text && inView(r) && shown(el, r)) lines.push(['text', text]);
      walk(el, inner);
      if (el.shadowRoot) walk(el.shadowRoot, inner);
    }
  };
  walk(document.body || document.documentElement);
  const out = [];
  let used = 0, dropped = 0;
  for (const line of lines) {
    if (line[0] === 'el') out.push(`[${line[1]}] ${line[2]}`);
    else if (used + line[1].length <= budget) { out.push(line[1]); used += line[1].length; }
    else dropped++;
  }
  // Off-screen elements come after the visible ones, so visible numbers stay the same.
  for (const el of away.slice(0, 3000)) { out.push(`[${els.length}] ${describe(el)} (off screen)`); els.push(el); }
  window.__bowserElements = els;
  const scrollable = document.scrollingElement || document.documentElement;
  const max = scrollable.scrollHeight - vh;
  return {
    title: document.title, url: location.href, count: els.length, loading: document.readyState !== 'complete',
    scroll: max > 4 ? Math.round(100 * scrollable.scrollTop / max) : null,
    offscreen: {above, below}, dropped, lines: out,
    frames: document.querySelectorAll('iframe').length,
  };
}
"""

# Extra facts about each numbered element, so Jev can tell apart elements with the same name.
CONTEXT_JS = r"""
() => {
  const clean = (t, max) => { t = (t || '').replace(/\s+/g, ' ').trim(); return t.length > max ? t.slice(0, max - 1) + '…' : t; };
  const ROLES = {navigation: 'navigation', banner: 'header', contentinfo: 'footer', complementary: 'sidebar', main: 'main content',
    form: 'form', dialog: 'dialog', alertdialog: 'dialog', search: 'search', region: 'section', list: 'list', listbox: 'list',
    menu: 'menu', menubar: 'menu', tablist: 'tabs', toolbar: 'toolbar', grid: 'table', table: 'table', tree: 'tree', feed: 'feed'};
  const TAGS = {NAV: 'navigation', HEADER: 'header', FOOTER: 'footer', ASIDE: 'sidebar', MAIN: 'main content', FORM: 'form',
    DIALOG: 'dialog', UL: 'list', OL: 'list', TABLE: 'table', SECTION: 'section'};
  const ITEMS = new Set(['listitem', 'option', 'row', 'article', 'treeitem', 'menuitem', 'tab']);
  const FIELDS = new Set(['checkbox', 'radio', 'submit', 'button', 'file', 'range', 'color', 'image', 'reset']);
  const names = new Map();
  const nameOf = a => {
    if (names.has(a)) return names.get(a);
    const by = a.getAttribute('aria-labelledby');
    let name = a.getAttribute('aria-label') || (by ? by.split(/\s+/).map(id => (document.getElementById(id) || {}).innerText || '').join(' ') : '');
    if (!name) { const h = a.querySelector('h1,h2,h3,h4,[role=heading]'); name = h ? h.innerText : ''; }
    name = clean(name, 50);
    names.set(a, name);
    return name;
  };
  const vw = innerWidth, vh = innerHeight;
  const origin = location.origin;
  return (window.__bowserElements || []).map(el => {
    const parts = [];
    let item = null;
    const regions = [];
    for (let a = el.parentElement; a && a !== document.body && regions.length < 2; a = a.parentElement) {
      const role = a.getAttribute('role');
      if (!item && (a.tagName === 'LI' || a.tagName === 'TR' || ITEMS.has(role))) item = a;
      const kind = ROLES[role] || TAGS[a.tagName];
      if (!kind) continue;
      const name = nameOf(a);
      if (kind === 'section' && !name) continue;
      regions.push(kind + (name ? ` "${name}"` : ''));
    }
    if (item && item.parentElement) {
      const peers = [...item.parentElement.children].filter(c => c.tagName === item.tagName);
      if (peers.length > 1) parts.push(`item ${peers.indexOf(item) + 1} of ${peers.length}`);
    }
    if (regions.length) parts.push('in ' + regions.join(', in '));
    if (el.checkVisibility && !el.checkVisibility({contentVisibilityAuto: true})) parts.push('inside a collapsed section (opens when clicked)');
    const r = el.getBoundingClientRect();
    if (r.bottom <= 0) parts.push('scrolled above');
    else if (r.top >= vh) parts.push('further down the page');
    else {
      const x = r.left + r.width / 2, y = r.top + r.height / 2;
      parts.push(`${y < vh / 3 ? 'top' : y < 2 * vh / 3 ? 'middle' : 'bottom'} ${x < vw / 3 ? 'left' : x < 2 * vw / 3 ? 'center' : 'right'} of the screen`);
    }
    const link = el.closest('a[href]');
    if (link && link.href && !link.href.startsWith('javascript:')) {
      const url = new URL(link.href);
      parts.push('goes to ' + clean(url.origin === origin ? url.pathname + url.search : url.host + url.pathname, 70));
    }
    const tag = el.tagName, type = (el.getAttribute('type') || 'text').toLowerCase(), role = el.getAttribute('role');
    const field = el.isContentEditable || tag === 'TEXTAREA' || ['textbox', 'searchbox', 'combobox'].includes(role) ||
      (tag === 'INPUT' && !FIELDS.has(type));
    return {context: parts.join('; '), text: clean(el.innerText, 120), field, select: tag === 'SELECT',
            file: tag === 'INPUT' && type === 'file'};
  });
}
"""

POINT_JS = r"""
async (i) => {
  const el = (window.__bowserElements || [])[i];
  if (!el || !el.isConnected) return null;
  const visible = () => !el.checkVisibility || el.checkVisibility({contentVisibilityAuto: true, visibilityProperty: true});
  if (!visible()) {
    // Collapsed content (closed <details>, Wikipedia's [show] boxes, accordions): open it first.
    for (let a = el.parentElement; a; a = a.parentElement) {
      if (a.tagName === 'DETAILS' && !a.open) a.open = true;
      if (a.getAttribute('hidden') === 'until-found') a.removeAttribute('hidden');
    }
    for (let a = el.parentElement; a && a !== document.body && !visible(); a = a.parentElement) {
      const toggle = [...a.querySelectorAll('[aria-expanded="false"], .mw-collapsible-toggle, summary')]
        .find(t => !t.contains(el) && (!t.checkVisibility || t.checkVisibility()));
      if (toggle) { toggle.click(); await new Promise(done => setTimeout(done, 350)); }
    }
    if (!visible()) return {problem: 'it is inside a collapsed section that would not open'};
  }
  let r = el.getBoundingClientRect();
  if (r.top < 0 || r.bottom > innerHeight || r.left < 0 || r.right > innerWidth) {
    el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
    r = el.getBoundingClientRect();
  }
  const x = r.left + r.width / 2, y = r.top + Math.min(r.height / 2, 20);
  // Make sure a click there reaches the element, not something drawn over it.
  let hit = document.elementFromPoint(x, y);
  while (hit && hit.shadowRoot) { const inner = hit.shadowRoot.elementFromPoint(x, y); if (!inner || inner === hit) break; hit = inner; }
  if (hit && hit !== el && !el.contains(hit) && !hit.contains(el) && (el.getRootNode().host || null) !== hit) {
    const label = (hit.getAttribute('aria-label') || hit.innerText || hit.tagName).replace(/\s+/g, ' ').trim().slice(0, 60);
    return {problem: `something else is on top of it there (${hit.tagName.toLowerCase()} "${label}")`};
  }
  return [x, y];
}
"""

# A dot where each click lands, so a human watching `bowser-computer show` can follow along.
CURSOR_JS = r"""
(x, y) => {
  const dot = document.createElement('div');
  dot.dataset.bowserOverlay = 'true';
  dot.style.cssText = `position:fixed;left:${x - 9}px;top:${y - 9}px;width:18px;height:18px;border-radius:50%;` +
    'background:rgba(255,40,80,.55);border:2px solid #fff;box-shadow:0 0 6px #000;z-index:2147483647;pointer-events:none;transition:opacity .6s';
  document.documentElement.appendChild(dot);
  setTimeout(() => { dot.style.opacity = '0'; setTimeout(() => dot.remove(), 700); }, 500);
}
"""

MARKS_JS = r"""
(show) => {
  document.getElementById('__bowser_marks')?.remove();
  if (!show) return;
  const layer = document.createElement('div');
  layer.id = '__bowser_marks';
  layer.dataset.bowserOverlay = 'true';
  layer.style.cssText = 'position:fixed;inset:0;z-index:2147483647;pointer-events:none';
  (window.__bowserElements || []).forEach((el, i) => {
    const r = el.getBoundingClientRect();
    if (r.bottom < 0 || r.top > innerHeight) return;
    const hue = (i * 47) % 360;
    const box = document.createElement('div');
    box.style.cssText = `position:fixed;left:${r.left}px;top:${r.top}px;width:${r.width}px;height:${r.height}px;border:2px solid hsl(${hue},90%,45%)`;
    const tag = document.createElement('div');
    tag.textContent = i;
    tag.style.cssText = `position:fixed;left:${r.left}px;top:${Math.max(r.top - 14, 0)}px;background:hsl(${hue},90%,40%);color:#fff;font:bold 11px/13px monospace;padding:0 2px`;
    layer.append(box, tag);
  });
  document.documentElement.appendChild(layer);
}
"""

SETTLE_JS = r"""
(quiet, cap) => new Promise(resolve => {
  let timer, limit;
  const own = n => n.nodeType === 1 && (n.matches('[data-bowser-overlay]') || n.closest('[data-bowser-overlay]'));
  const done = () => { clearTimeout(timer); clearTimeout(limit); observer.disconnect(); resolve(true); };
  const observer = new MutationObserver(records => {
    if (records.every(r => own(r.target) || (r.type === 'childList' &&
        [...r.addedNodes, ...r.removedNodes].length && [...r.addedNodes, ...r.removedNodes].every(own)))) return;
    clearTimeout(timer); timer = setTimeout(done, quiet);
  });
  observer.observe(document, {subtree: true, childList: true, characterData: true, attributes: true,
    attributeFilter: ['class', 'style', 'hidden', 'disabled', 'aria-busy', 'aria-expanded']});
  timer = setTimeout(done, quiet);
  limit = setTimeout(done, cap);
})
"""

# Readiness checks do not need element numbering, layout tests for every node,
# or Jev context. Include actual text so equal-size SPA replacements still count.
READY_JS = r"""
() => {
  const text = (document.body?.innerText || '').slice(0, 24000);
  let hash = 0;
  for (let i = 0; i < text.length; i++) hash = ((hash << 5) - hash + text.charCodeAt(i)) | 0;
  const controls = [...document.querySelectorAll('a[href],button,input:not([type=hidden]),textarea,select,[role=button],[role=textbox]')]
    .some(el => el.getClientRects().length > 0);
  const busy = !!document.querySelector('[aria-busy=true]');
  return {url: location.href, title: document.title, ready: document.readyState,
    signature: [text.length, hash, controls, busy], content: !!text.trim() || !!controls, busy};
}
"""

SELECT_JS = r"""
(i, wanted) => {
  const el = (window.__bowserElements || [])[i];
  if (!el || el.tagName !== 'SELECT') return 'not a select element';
  const option = [...el.options].find(o => o.text.trim() === wanted || o.value === wanted) ||
    [...el.options].find(o => o.text.toLowerCase().includes(wanted.toLowerCase()));
  if (!option) return 'no option ' + JSON.stringify(wanted) + '; options: ' + [...el.options].map(o => o.text.trim()).join(' | ');
  el.value = option.value;
  el.dispatchEvent(new Event('input', {bubbles: true}));
  el.dispatchEvent(new Event('change', {bubbles: true}));
  return '';
}
"""

KEYS = {  # name: (key, code, Windows virtual key code, text)
    "enter": ("Enter", "Enter", 13, "\r"), "tab": ("Tab", "Tab", 9, ""), "escape": ("Escape", "Escape", 27, ""),
    "esc": ("Escape", "Escape", 27, ""), "backspace": ("Backspace", "Backspace", 8, ""),
    "delete": ("Delete", "Delete", 46, ""), "space": (" ", "Space", 32, " "),
    "arrowup": ("ArrowUp", "ArrowUp", 38, ""), "arrowdown": ("ArrowDown", "ArrowDown", 40, ""),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""), "arrowright": ("ArrowRight", "ArrowRight", 39, ""),
    "up": ("ArrowUp", "ArrowUp", 38, ""), "down": ("ArrowDown", "ArrowDown", 40, ""),
    "left": ("ArrowLeft", "ArrowLeft", 37, ""), "right": ("ArrowRight", "ArrowRight", 39, ""),
    "home": ("Home", "Home", 36, ""), "end": ("End", "End", 35, ""),
    "pageup": ("PageUp", "PageUp", 33, ""), "pagedown": ("PageDown", "PageDown", 34, ""),
}
MODIFIERS = {"alt": 1, "control": 2, "ctrl": 2, "meta": 4, "cmd": 4, "super": 4, "shift": 8}
EDIT_COMMANDS = {"a": "selectAll", "c": "copy", "x": "cut", "v": "paste", "z": "undo"}


FIELD_KINDS = ("textarea", "textbox", "searchbox", "combobox", "editable")
NOT_FIELDS = ("input:checkbox", "input:radio", "input:submit", "input:button", "input:file", "input:range", "input:color")
# Words that say what kind of element a target is ("the Send button"), and the kinds they fit.
KINDS = {"link": ("link",), "button": ("button", "input:submit", "input:button", "summary"), "tab": ("tab",),
         "checkbox": ("checkbox", "input:checkbox"), "switch": ("switch",), "toggle": ("switch", "checkbox", "button"),
         "option": ("option", "radio", "input:radio", "menuitem"), "menu": ("menu", "menuitem", "button", "combobox"),
         "dropdown": ("select", "combobox"), "select": ("select", "combobox"), "icon": (), "field": "field",
         "box": "field", "input": "field", "textbox": "field", "textarea": "field"}


ARTICLES = ("the", "a", "an")


def words(text):
    return re.findall(r"\w+", text.lower())


def kind_of(element):
    return element.split(" ", 1)[0]


def is_field(kind):
    return kind in FIELD_KINDS or (kind.startswith("input") and kind not in NOT_FIELDS)


def fits(kind, allowed):
    return is_field(kind) if allowed == "field" else kind in allowed


def exact_name(target, elements, fields=False):
    """The one element whose name is the whole target, or None.

    "the Ayn Rand link" → link "Ayn Rand", "the Message box" → textarea "Message". Articles and a
    trailing kind word are ignored, and the kind picks between elements with the same name.
    Such targets need no model; anything with more to it ("Zain in the conversation list") does.
    """
    wanted = [word for word in words(str(target)) if word not in ARTICLES]
    kinds = []
    while len(wanted) > 1 and wanted[-1] in KINDS:
        kinds.append(KINDS[wanted.pop()])
    if not wanted:
        return None
    matches = [number for number, text in elements.items()
               if '"' in text and [word for word in words(text.split('"')[1]) if word not in ARTICLES] == wanted]
    if fields:
        matches = [number for number in matches if is_field(kind_of(elements[number]))]
    if len(matches) > 1 and kinds:
        matches = [number for number in matches if any(fits(kind_of(elements[number]), allowed) for allowed in kinds)]
    return matches[0] if len(matches) == 1 else None


def purpose(action, target):
    """What the action does with TARGET, in words for Jev."""
    if "type" in action and action.get("into") == target:
        return "type into"
    for key, verb in (("select", "choose an option in"), ("upload", "upload files with"), ("hover", "hover over"),
                      ("at", "scroll"), ("click", "click")):
        if key in action:
            return verb
    return "click"


def needs_view(action):
    """Whether ACTION reads the live page: a described target or a check."""
    if not isinstance(action, dict):
        return False
    if "check" in action or "wait_for" in action:
        return True
    return any(isinstance(action.get(key), str) and not action[key].strip().isdigit()
               for key in ("click", "into", "at", "hover", "select", "upload"))


class Browser:
    """One Chromium on the sidecar, launched on demand and relaunched if it closes."""

    def __init__(self, argv, env, log, downloads, screenshots, before_launch=None):
        self.argv, self.env, self.log = argv, env, log
        self.downloads, self.screenshots = downloads, screenshots
        self.before_launch = before_launch
        self.chrome = None
        self.session = None
        self.target = None
        self.dialog = None
        self.notes = []  # How described targets were resolved during the current action.
        self.picked = None  # The element a described target resolved to, for saved flows.
        self.plan, self.step = [], 0  # The actions being run and the current one, for Jev's context.
        self.fetching = {}  # Data requests in flight: request ID -> when it started.
        self.mark = 0.0  # When the current step began; requests it starts are the ones to wait for.
        self.moved = False  # Whether the page navigated (in-app or fully) since the current step began.
        self.known_tabs = []  # Target IDs in the order the tabs opened; tab numbers follow it.
        self.generation = None

    # --- lifecycle -------------------------------------------------------

    def ensure(self):
        if self.chrome and self.chrome.alive() and self.session:
            return
        if self.chrome:
            self.chrome.close()
            self.chrome = self.session = self.target = None
        if self.before_launch:
            self.before_launch()
        self.chrome = Chrome(self.argv, self.env, self.log)
        self.chrome.listeners.append(self._on_event)
        try:
            deadline = time.monotonic() + 20
            while True:
                try:
                    pages = self._pages(timeout=2)
                except CdpError:
                    pages = []
                if pages:
                    break
                if not self.chrome.alive():
                    code = self.chrome.returncode
                    if code is not None:
                        raise ActionError(f"Chromium exited before opening a page with status {code}; see {self.log}")
                    raise ActionError(f"Chromium's DevTools connection closed before opening a page; see {self.log}")
                if time.monotonic() > deadline:
                    raise ActionError(f"Chromium did not open a page within 20 seconds; see {self.log}")
                time.sleep(0.1)
            self.chrome.send("Target.setDiscoverTargets", {"discover": True}, timeout=5)
            os.makedirs(self.downloads, exist_ok=True)
            self.chrome.send("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": self.downloads}, timeout=5)
            self.known_tabs = [page["targetId"] for page in pages]
            self._attach(pages[0]["targetId"], timeout=5)
        except Exception:
            self.close()
            raise

    def close(self):
        if self.chrome:
            self.chrome.close()
        self.chrome = self.session = self.target = None

    def _pages(self, timeout=30):
        """Open tabs, oldest first."""
        pages = [t for t in self.chrome.send("Target.getTargets", timeout=timeout)["targetInfos"]
                 if t["type"] == "page" and not t["url"].startswith("devtools://")]
        order = {target: i for i, target in enumerate(self.known_tabs)}
        return sorted(pages, key=lambda page: order.get(page["targetId"], len(order)))

    def _attach(self, target_id, timeout=30, activate=True):
        old_session = self.session
        session = self.chrome.send("Target.attachToTarget", {"targetId": target_id, "flatten": True}, timeout=timeout)["sessionId"]
        self.chrome.send("Page.enable", session=session, timeout=timeout)
        # Watch the page's data requests, so waits can tell "still fetching content" from "done".
        self.chrome.send("Network.enable", {"maxTotalBufferSize": 0, "maxResourceBufferSize": 0}, session=session, timeout=timeout)
        self.fetching = {}
        if activate:
            self.chrome.send("Target.activateTarget", {"targetId": target_id}, timeout=timeout)
        self.session, self.target, self.dialog = session, target_id, None
        if old_session:
            try:
                self.chrome.send("Target.detachFromTarget", {"sessionId": old_session}, timeout=timeout)
            except CdpError:
                pass  # The human may already have closed the old tab.

    def _on_event(self, message):
        if message.get("sessionId") != self.session:
            return
        method = message["method"]
        params = message.get("params", {})
        if (method == "Page.navigatedWithinDocument" and params.get("frameId") == self.target) or (
                method == "Page.frameNavigated" and not params.get("frame", {}).get("parentId")):
            self.moved = True
            return
        if method == "Network.requestWillBeSent":
            if message["params"].get("type") in ("XHR", "Fetch", "Document"):
                self.fetching[message["params"]["requestId"]] = time.monotonic()
            return
        if method in ("Network.loadingFinished", "Network.loadingFailed"):
            self.fetching.pop(message["params"]["requestId"], None)
            return
        if message["method"] == "Page.javascriptDialogOpening":
            self.dialog = message["params"]
        elif message["method"] == "Page.javascriptDialogClosed":
            self.dialog = None

    def _send(self, method, params=None, timeout=30):
        self._checkpoint()
        if self.generation is not None:
            reply = self.chrome.request(method, params, session=self.session)
            return self._await_reply(reply, timeout)
        return self.chrome.send(method, params, session=self.session, timeout=timeout)

    def _checkpoint(self):
        if self.generation is not None:
            control.check(self.generation)

    def _sleep(self, seconds):
        deadline = time.monotonic() + max(0, seconds)
        while True:
            self._checkpoint()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.05, remaining))

    def _await_reply(self, reply, timeout, input_event=False, release=False):
        deadline = time.monotonic() + timeout
        try:
            while True:
                if not release:
                    self._checkpoint()
                try:
                    return reply(min(0.05, max(0, deadline - time.monotonic())))
                except CdpError as exc:
                    if "timed out" not in str(exc) or time.monotonic() >= deadline:
                        raise
                if input_event and self.dialog:
                    return None
        finally:
            reply.cancel()

    def _event(self, event, timeout):
        deadline = time.monotonic() + timeout
        try:
            while True:
                self._checkpoint()
                result = event(min(0.05, max(0, deadline - time.monotonic())), keep=True)
                if result or time.monotonic() >= deadline or self.dialog:
                    return result
        finally:
            event.cancel()

    def _js(self, function, *args, timeout=15, by_value=True):
        """Call a JavaScript function in the page with JSON arguments."""
        expression = f"({function})(...{json.dumps(list(args))})"
        result = self._send("Runtime.evaluate", {"expression": expression, "returnByValue": by_value,
                                                 "awaitPromise": True, "userGesture": True}, timeout=timeout)
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            raise ActionError(details.get("exception", {}).get("description") or details.get("text", "JavaScript error"))
        return result["result"].get("value") if by_value else result["result"]

    # --- seeing ----------------------------------------------------------

    def look(self, budget=6000, screenshot=False, marks=True):
        """Return the numbered view of the page, optionally with a screenshot path."""
        self.ensure()
        self._follow_new_tab()
        if self.dialog:
            text = (f"A {self.dialog.get('type')} dialog is open: {self.dialog.get('message')!r}. "
                    'Answer it with {"dialog": "accept"} or {"dialog": "dismiss"} (add "text" for a prompt).')
            return {"text": text, "screenshot": None}
        page = self._js(LOOK_JS, budget)
        head = [f"{page['title']} — {page['url']}"]
        if page["scroll"] is not None:
            head.append(f"scrolled {page['scroll']}%")
        hidden = page["offscreen"]
        if hidden["above"] or hidden["below"]:
            head.append(f"{hidden['above']} elements above, {hidden['below']} below (scroll to reach them)")
        if page["dropped"]:
            head.append(f"{page['dropped']} text lines omitted")
        if page["loading"]:
            head.append("still loading (look again if content is missing)")
        tabs = len(self.known_tabs)
        if tabs > 1:
            head.append(f"{tabs} tabs open")
        text = "\n".join([" | ".join(head)] + page["lines"])
        path = self.screenshot(marks=marks) if screenshot else None
        return {"text": text, "screenshot": path}

    def screenshot(self, marks=False, path=None):
        self.ensure()
        if marks:
            self._js(MARKS_JS, True)
        try:
            data = self._send("Page.captureScreenshot", {"format": "jpeg", "quality": 70})["data"]
        finally:
            if marks:
                self._js(MARKS_JS, False)
        path = path or os.path.join(self.screenshots, f"screen-{time.time_ns()}.jpg")
        with open(path, "wb") as file:
            file.write(base64.b64decode(data))
        return path

    def evaluate(self, expression):
        control.check()
        self.ensure()
        result = self._send("Runtime.evaluate", {"expression": expression, "returnByValue": True,
                                                 "awaitPromise": True, "userGesture": True, "timeout": 5000})
        if "exceptionDetails" in result:
            raise ActionError(result["exceptionDetails"].get("exception", {}).get("description", "JavaScript error"))
        return result["result"].get("value")

    def tabs(self):
        self.ensure()
        return [{"tab": i, "title": t["title"], "url": t["url"], "current": t["targetId"] == self.target}
                for i, t in enumerate(self._pages())]

    # --- acting ----------------------------------------------------------

    def act(self, actions, look=True, screenshot=False):
        self.generation = control.check()
        try:
            return self._act(actions, look, screenshot)
        finally:
            self.generation = None

    def _act(self, actions, look=True, screenshot=False):
        """Run ACTIONS in order, stopping at the first failure, then return the new view."""
        self.ensure()
        results, picked = [], {}
        # [address, title] before a step that moved the page, until something has waited for the new view.
        pending = prior = None
        waited = False
        for number, action in enumerate(actions):
            if not isinstance(action, dict) or not action:
                results.append(f"{number}: not an action object")
                break
            self.notes, self.picked = [], None
            self.plan, self.step = actions, number
            began = self.mark = time.monotonic()
            following = actions[number + 1] if number + 1 < len(actions) else None
            try:
                self._checkpoint()
                prior, self.moved = self._where(), False
                if "goto" not in action and needs_view(following):
                    # The next step reads the page, so let a navigation this step starts finish first.
                    # Only the page itself counts: embedded frames (ads, trackers) load all the time.
                    # In Chrome the main frame's ID is the tab's target ID.
                    navigating = self.chrome.expect(lambda m: m.get("sessionId") == self.session and m.get("method") in (
                        "Page.frameRequestedNavigation", "Page.frameStartedLoading", "Page.navigatedWithinDocument")
                        and m.get("params", {}).get("frameId") == self.target)
                    # A page can cancel a navigation it starts (a search form handled by script), and then
                    # no load event comes; loading stopping ends the wait too.
                    loaded = self.chrome.expect(lambda m: m.get("sessionId") == self.session and (
                        m.get("method") == "Page.loadEventFired" or (m.get("method") == "Page.frameStoppedLoading"
                                                                     and m.get("params", {}).get("frameId") == self.target)))
                    try:
                        done = self._do(action)
                        started = None if self.dialog else self._event(navigating, 0.05)
                        in_app = bool(started and started["method"] == "Page.navigatedWithinDocument")
                        self._event(loaded, 0 if in_app or not started else 6)
                    finally:
                        navigating.cancel()
                        loaded.cancel()
                    if started:
                        # The content wait also covers settling: it needs the view to hold still.
                        self._wait_for_content(cap=5, old_title=prior[1] if in_app and prior else None)
                    waited = bool(started)
                else:
                    done = self._do(action)
                    waited = "goto" in action  # goto waits for its page itself.
                pending = None if waited else prior if self.moved else pending
                took = time.monotonic() - began
                results.append(f"{number}: " + "; ".join(self.notes + [done or "ok"]) + (f" [{took:.1f}s]" if took >= 1 else ""))
                if self.picked:
                    picked[number] = self.picked
            except control.ControlError as exc:
                results.append(f"{number}: FAILED {next(iter(action))}: {exc}")
                return {"results": results, "picked": picked, "text": str(exc), "screenshot": None}
            except (ActionError, CdpError, jev.JevError) as exc:
                results.append(f"{number}: FAILED {next(iter(action))}: {exc}")
                break
        if not pending and not self.dialog and not waited:
            self._settle()  # The page changed in place (a menu, a form): let it finish.
            if self.moved and not waited and prior:
                pending = prior  # The last step's navigation landed after the step returned.
        if pending and not self.dialog:
            self._wait_for_content(old_title=pending[1])  # A step moved to another page or app view.
        view = self.look(screenshot=screenshot) if look else {"text": "", "screenshot": None}
        return {"results": results, "picked": picked, "text": view["text"], "screenshot": view["screenshot"]}

    def _target(self, target, action):
        """Return the element number for TARGET: a number, or a description resolved by Jev."""
        if isinstance(target, int) or (isinstance(target, str) and target.strip().isdigit()):
            return int(target)
        floor = float(action.get("confidence", 0.5))
        verb = purpose(action, target)
        seen = None
        for attempt in range(2):
            page = self._js(LOOK_JS, 12000, True)
            lines = page["lines"]
            if lines == seen:
                break  # Waiting changed nothing; the answer would be the same.
            elements = {int(line[1:line.index("]")]): line[line.index("]") + 2:].removesuffix(" (off screen)")
                        for line in lines if line.startswith("[")}
            # A saved flow remembers what some descriptions matched; a unique exact match skips Jev.
            hinted = [number for number, text in elements.items() if text == action.get("hint")]
            if len(hinted) == 1:
                self.notes.append(f"{target!r} → [{hinted[0]}] {elements[hinted[0]]} (saved)")
                self.picked = elements[hinted[0]]
                return hinted[0]
            named = exact_name(target, elements, fields=verb == "type into")
            if named is not None:
                self.notes.append(f"{target!r} → [{named}] {elements[named]} (by name)")
                self.picked = elements[named]
                return named
            number, confidence, top = None, 0.0, []
            if elements:
                options = self._options(elements, verb)
                # The options already describe every element; the visible text is enough page context,
                # and keeps long pages (thousands of links) fast.
                view = f"{page['title']} — {page['url']}\n" + "\n".join(line for line in lines if not line.endswith(" (off screen)"))
                number, confidence, top = jev.pick(view, options, str(target), verb, self._plan_text())
                if number is not None and confidence >= floor:
                    break
            if attempt == 0:
                # The page may still be drawing after the previous step; wait for it and look again.
                seen = lines
                self._settle()
                self._wait_for_content(cap=5)
        if not elements:
            raise ActionError(f"no interactive elements to match {target!r}")
        if number is None or confidence < floor:
            candidates = ", ".join(f"[{option}] {elements.get(int(option), 'none') if option.isdigit() else option}"
                                   f" {probability:.2f}" for option, probability in top)
            raise ActionError(f"no confident match for {target!r} (confidence {confidence:.2f}); "
                              f"top candidates: {candidates}. Use an element number instead")
        self.notes.append(f"{target!r} → [{number}] {elements[number]} ({confidence:.2f})")
        self.picked = elements[number]
        return number

    def _options(self, elements, verb):
        """Describe each candidate element for Jev: its line from the view plus where it sits.

        Typing, choosing an option and uploading only consider elements that can take them.
        """
        facts = self._js(CONTEXT_JS)
        fit = {"type into": "field", "choose an option in": "select", "upload files with": "file"}.get(verb)
        numbers = [number for number in elements if number < len(facts)]
        if fit and any(facts[number][fit] for number in numbers):
            numbers = [number for number in numbers if facts[number][fit]]
        options = {}
        for number in numbers:
            text, context = facts[number]["text"], facts[number]["context"]
            option = elements[number]
            if text and text[:40] not in option:
                option += f' — shows "{text}"'
            options[number] = option + (f" — {context}" if context else "")
        return options

    def _plan_text(self):
        """The current plan with this step marked, so Jev knows what the agent is doing."""
        if not self.plan:
            return ""
        return "\n".join(("→ " if number == self.step else "  ") + json.dumps(action, ensure_ascii=False)[:160]
                         for number, action in enumerate(self.plan))

    def _point(self, index):
        point = self._js(POINT_JS, int(index))
        if point is None:
            raise ActionError(f"element {index} is gone; look again for fresh numbers")
        if isinstance(point, dict):
            raise ActionError(f"can't click element {index}: {point['problem']}")
        return point

    def _input(self, method, params, release=False):
        """Deliver an input event. A click that opens alert/confirm/prompt gets no reply until the
        dialog closes, so return as soon as either the reply or the dialog arrives."""
        if not release:
            self._checkpoint()
        reply = self.chrome.request(method, params, session=self.session)
        return self._await_reply(reply, 10, input_event=True, release=release)

    def _mouse(self, kind, x, y, button="left", clicks=1, **extra):
        self._input("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": button,
                                                 "clickCount": clicks, **extra}, release=kind == "mouseReleased")

    def _click(self, index, button="left", clicks=1):
        x, y = self._point(index)
        self._js(CURSOR_JS, x, y)
        self._mouse("mouseMoved", x, y, button="none")
        for count in range(1, clicks + 1):
            try:
                self._mouse("mousePressed", x, y, button, count)
            finally:
                self._mouse("mouseReleased", x, y, button, count)

    def _key(self, spec):
        parts = spec.replace(" ", "").split("+")
        modifiers = 0
        for part in parts[:-1]:
            if part.lower() not in MODIFIERS:
                raise ActionError(f"unknown modifier {part!r}")
            modifiers |= MODIFIERS[part.lower()]
        name = parts[-1]
        if name.lower() in KEYS:
            key, code, keycode, text = KEYS[name.lower()]
        elif len(name) == 1:
            key, keycode, text = name, ord(name.upper()), name
            code = f"Key{name.upper()}" if name.isalpha() else f"Digit{name}" if name.isdigit() else ""
        else:
            raise ActionError(f"unknown key {name!r}")
        if modifiers & ~8:
            text = ""  # Shortcuts type nothing.
        down = {"type": "keyDown" if text else "rawKeyDown", "key": key, "code": code,
                "windowsVirtualKeyCode": keycode, "modifiers": modifiers, "text": text}
        if modifiers & 2 and name.lower() in EDIT_COMMANDS:
            down["commands"] = [EDIT_COMMANDS[name.lower()]]
        try:
            self._input("Input.dispatchKeyEvent", down)
        finally:
            self._input("Input.dispatchKeyEvent", {"type": "keyUp", "key": key, "code": code,
                                                   "windowsVirtualKeyCode": keycode, "modifiers": modifiers}, release=True)

    def _do(self, action):
        if "goto" in action:
            url = action["goto"]
            if "://" not in url and not url.startswith(("about:", "data:", "file:")):
                url = "https://" + url
            # Wait for the load event, not the network to go idle: single-page apps render only after
            # their scripts load, but many keep connections open forever.
            loaded = self.chrome.expect(lambda m: m.get("method") == "Page.loadEventFired"
                                        and m.get("sessionId") == self.session)
            try:
                reply = self._send("Page.navigate", {"url": url})
                if reply.get("errorText"):
                    raise ActionError(reply["errorText"])
                self._event(loaded, 10)
            finally:
                loaded.cancel()
            self._wait_for_content()
            return f"opened {url}"
        if "click" in action:
            self._click(self._target(action["click"], action), action.get("button", "left"), 2 if action.get("double") else 1)
            return None
        if "type" in action:
            if "into" in action:
                self._click(self._target(action["into"], action))
            if action.get("clear"):
                self._key("Control+a")
                self._key("Backspace")
            self._send("Input.insertText", {"text": str(action["type"])})
            if action.get("enter"):
                self._key("Enter")
            return None
        if "key" in action:
            self._key(str(action["key"]))
            return None
        if "scroll" in action:
            direction = str(action["scroll"]).lower()
            if direction not in ("up", "down"):
                raise ActionError('scroll must be "up" or "down"')
            size = self._js("() => [innerWidth, innerHeight]")
            x, y = self._point(self._target(action["at"], action)) if "at" in action else (size[0] / 2, size[1] / 2)
            delta = size[1] * 0.8 * float(action.get("pages", 1)) * (1 if direction == "down" else -1)
            self._mouse("mouseWheel", x, y, button="none", deltaX=0, deltaY=delta)
            return None
        if "hover" in action:
            x, y = self._point(self._target(action["hover"], action))
            self._mouse("mouseMoved", x, y, button="none")
            return None
        if "select" in action:
            problem = self._js(SELECT_JS, self._target(action["select"], action), str(action.get("option", "")))
            if problem:
                raise ActionError(problem)
            return None
        if "upload" in action:
            return self._upload(self._target(action["upload"], action), action.get("paths") or [])
        if "back" in action:
            self._js("() => history.back()")
            self._sleep(0.1)
            return None
        if "wait" in action:
            self._sleep(min(float(action["wait"]), 10))
            return None
        if "wait_for" in action:
            wanted = str(action["wait_for"])
            deadline = time.monotonic() + min(float(action.get("timeout", 10)), 30)
            while not self._js("(t) => document.body.innerText.includes(t)", wanted):
                if time.monotonic() > deadline:
                    raise ActionError(f"{wanted!r} did not appear")
                self._sleep(0.05)
            return None
        if "check" in action:
            # A yes/no question about the page, answered by Jev; "expect" makes it a guard.
            self._settle()
            page = self._js(LOOK_JS, 12000)
            probability = jev.check(f"{page['title']} — {page['url']}\n" + "\n".join(page["lines"]), str(action["check"]))
            verdict = f"{'yes' if probability >= 0.5 else 'no'} ({probability:.2f})"
            if "expect" in action and (probability >= 0.5) != bool(action["expect"]):
                raise ActionError(f"check {action['check']!r} answered {verdict}")
            return f"check {action['check']!r}: {verdict}"
        if "dialog" in action:
            if not self.dialog:
                raise ActionError("no dialog is open")
            params = {"accept": action["dialog"] == "accept"}
            if "text" in action:
                params["promptText"] = str(action["text"])
            self._send("Page.handleJavaScriptDialog", params)
            self.dialog = None
            return None
        if "tab" in action:
            pages = self._pages()
            if action["tab"] == "new":
                target = self.chrome.send("Target.createTarget", {"url": "about:blank"})["targetId"]
                self.known_tabs.append(target)
                self._attach(target)
                return "opened a new tab"
            try:
                self._attach(pages[int(action["tab"])]["targetId"])
            except (IndexError, ValueError):
                raise ActionError(f"no tab {action['tab']}; there are {len(pages)}") from None
            return None
        raise ActionError(f"unknown action {next(iter(action))!r}")

    def _upload(self, index, paths):
        files = [os.path.abspath(os.path.expanduser(str(path))) for path in paths]
        missing = [path for path in files if not os.path.isfile(path)]
        if not files or missing:
            raise ActionError(f"no such file: {', '.join(missing) or '(none given)'}")
        handle = self._js("(i) => (window.__bowserElements || [])[i]", int(index), by_value=False)
        is_input = self._js("(i) => { const el = (window.__bowserElements || [])[i]; return !!el && el.tagName === 'INPUT' && el.type === 'file'; }", int(index))
        if is_input and handle.get("objectId"):
            self._send("DOM.setFileInputFiles", {"files": files, "objectId": handle["objectId"]})
        else:
            # Clicking an upload button opens a file chooser; the browser hands it to us instead.
            chooser = self.chrome.expect(lambda m: m.get("method") == "Page.fileChooserOpened"
                                         and m.get("sessionId") == self.session)
            try:
                self._send("Page.setInterceptFileChooserDialog", {"enabled": True})
                self._click(index)
                event = self._event(chooser, 5)
                if not event:
                    raise ActionError(f"element {index} did not open a file chooser")
                self._send("DOM.setFileInputFiles", {"files": files, "backendNodeId": event["params"]["backendNodeId"]})
            finally:
                chooser.cancel()
                # Restore manual file picking even if takeover interrupted the upload.
                self.chrome.send("Page.setInterceptFileChooserDialog", {"enabled": False}, session=self.session, timeout=2)
        return f"attached {len(files)} file(s)"

    def _follow_new_tab(self):
        """Switch to a tab the page just opened (target=_blank links, popups), or away from a closed one."""
        pages = self._pages()
        new = [page for page in pages if page["targetId"] not in self.known_tabs]
        self.known_tabs = [page["targetId"] for page in pages]
        if new:
            self._attach(new[-1]["targetId"], activate=False)
        elif pages and not any(page["targetId"] == self.target for page in pages):
            self._attach(pages[-1]["targetId"], activate=False)

    def _where(self):
        """The page's [address, title], or None mid-navigation or behind a dialog."""
        try:
            return None if self.dialog else self._js("() => [location.href, document.title]", timeout=5)
        except (ActionError, CdpError):
            return None

    def _url(self):
        try:
            return None if self.dialog else self._js("() => location.href", timeout=5)
        except (ActionError, CdpError):
            return None

    def _wait_for_content(self, cap=8, old_title=None):
        """Wait until the visible page (what `look` would list) is non-empty and holds still.

        Wait for short-lived data requests and aria-busy skeletons as well as
        text changes. Empty pages get a longer grace period; rendered text-only
        pages do not pay that delay. This does not rebuild element numbering.

        After an in-app navigation from a page titled OLD_TITLE, single-page apps retitle the tab
        once the new view has rendered. Until they do, the data the step requested must arrive
        and the view must hold still for a second, not just a moment.
        """
        deadline = time.monotonic() + cap
        previous, steady_since = None, time.monotonic()
        while time.monotonic() < deadline and not self.dialog:
            try:
                page = self._js(READY_JS, timeout=5)
                current = (page["signature"], page["url"])
                drawn = old_title is None or page["title"] != old_title
            except (ActionError, CdpError):
                current, drawn = None, False  # Mid-navigation.
            now = time.monotonic()
            if current != previous or (current and (page["busy"] or page["ready"] == "loading" or self._fetching())):
                previous, steady_since = current, now
            elif current and (page["content"] or page["url"] == "about:blank") and now - steady_since >= (0.12 if drawn else 0.5):
                return
            elif current and now - steady_since >= 1.5:
                return
            self._sleep(0.06)

    def _fetching(self):
        """Whether the page still waits on data the current step asked for: requests started in the
        step's first two seconds (loading the next view) and open under 2.5 seconds. Later ones
        are background traffic (analytics, live updates) that some pages never stop sending."""
        now = time.monotonic()
        return any(self.mark <= started <= self.mark + 2 and now - started < 2.5 for started in list(self.fetching.values()))

    def _settle(self):
        """Wait until the page stops changing: short quiet period, hard cap, never network idle."""
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if self.dialog:
                return
            try:
                if self._js("() => document.readyState", timeout=5) != "loading":
                    self._js(SETTLE_JS, 100, 1500, timeout=3)
                    return
            except (ActionError, CdpError):
                pass  # The page is mid-navigation; its new document is not ready yet.
            self._sleep(0.05)
