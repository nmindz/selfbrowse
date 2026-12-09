"""
A thin synchronous browser wrapper that drives an installed Chrome over the DevTools Protocol, the way nodriver
does: the browser is started as a plain process with no automation switches, no WebDriver sits in between, and
page scripts run in isolated worlds without ``Runtime.enable``.

Its main job is the page *snapshot*: a short numbered list of what a person could click or
type into right now, e.g. ``#7 link "Add to cart" →/cart``. That list is what the model
reads instead of a screenshot or a raw DOM, which is where most of the token saving comes from.
"""
from __future__ import annotations

import base64
import json
import secrets
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from .cdp.connection import CDPError, CommandTimeout, Connection, ContextLost, Session
from .cdp.context import Context
from .cdp.launch import LaunchError, Launched, find_browser, launch, stop
from .cdp.page import Frame, Page
from .cdp.video import ffmpeg_path

# ── the in-page scripts ─────────────────────────────────────────────────────────────
# Shared helper, prepended to every script below: collect elements through open shadow roots
# and find what is really on top at a point (also through shadow roots).
_JS_HELPERS = r"""
const deepFromPoint = (x, y) => {
  let t = document.elementFromPoint(x, y);
  for (let i = 0; i < 8 && t && t.shadowRoot; i++) {
    const inner = t.shadowRoot.elementFromPoint(x, y);
    if (!inner || inner === t) break;
    t = inner;
  }
  return t;
};
"""

# Leaf elements with a little text, inside an absolutely or fixed positioned panel, near a point: what a dropdown or
# menu that was just opened looks like when it carries no ARIA roles at all.
_FLOATING_NEAR_JS = r"""
const floatingNear = (near, skip, cap) => {
  const out = [];
  const floating = (el) => {
    for (let p = el; p && p !== document.body; p = p.parentElement) {
      const pos = getComputedStyle(p).position;
      if (pos === 'absolute' || pos === 'fixed') return true;
    }
    return false;
  };
  let n = 0;
  for (const el of document.body ? document.body.querySelectorAll('*') : []) {
    if (out.length >= cap || ++n > 6000) break;
    if (skip.has(el) || el.children.length) continue;
    const t = (el.innerText || '').trim();
    if (!t || t.length > 60) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    if (Math.abs(r.top + r.height / 2 - near[1]) > 360 || Math.abs(r.left + r.width / 2 - near[0]) > 420) continue;
    if (el.closest('a,button,h1,h2,h3,label,input,select,textarea,[role="button"],[role="link"]')) continue;
    if (!floating(el)) continue;
    out.push(el);
  }
  return out;
};
"""

# A shortened label ("In a Dark, Dark ...") is often the start of the element's own title attribute.
_UNTRUNCATE_JS = r"""
const untruncate = (t, el) => {
  if (!/(\.\.\.|\u2026)$/.test(t)) return '';
  const head = t.replace(/(\.\.\.|\u2026)$/, '').trim();
  const holder = el.closest && el.closest('[title]');
  const title = holder ? holder.getAttribute('title').replace(/\s+/g, ' ').trim() : '';
  return head && title.length > head.length && title.startsWith(head) ? title : '';
};
"""

# Runs in every page before its own scripts. A page that listens for drop or dragstart tells us which elements
# take part in drag and drop, even when they are plain <div>s with no markup. (Frameworks that listen on the
# page root instead are invisible to this; draggable="true" and ondrop="" attributes are read from the page.)
# It runs in the page's own world, where the listeners are; the snapshot runs in an isolated one, so it asks with
# an event named by a per-browser token and the watcher answers by firing one on each element it knows.
_DND_WATCH_JS = r"""
(() => {
  const K = '__TOKEN__';
  const drop = [], drag = [];
  const add = (list, el) => { if (el && el.nodeType === 1 && list.length < 300 && !list.includes(el)) list.push(el); };
  const orig = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function (type, ...rest) {
    try {
      if (type === 'drop' || type === 'dragover') add(drop, this);
      else if (type === 'dragstart') add(drag, this);
    } catch (e) {}
    return orig.call(this, type, ...rest);
  };
  orig.call(document, K + 'q', () => {
    const tell = (list, kind) => { for (const el of list) if (el.isConnected) el.dispatchEvent(new Event(K + kind, { bubbles: true, composed: true })); };
    tell(drop, 'd'); tell(drag, 'g');
  }, true);
})();
"""

# The isolated-world side of the exchange above: the elements the page listens on for drag and drop.
_DND_LISTS_JS = r"""
const dndLists = (k) => {
  const out = { drop: [], drag: [] };
  if (!k) return out;
  const take = (list) => (e) => { const t = e.composedPath()[0]; if (t && t.nodeType === 1 && !list.includes(t)) list.push(t); };
  const onDrop = take(out.drop), onDrag = take(out.drag);
  document.addEventListener(k + 'd', onDrop, true);
  document.addEventListener(k + 'g', onDrag, true);
  try { document.dispatchEvent(new Event(k + 'q')); } finally {
    document.removeEventListener(k + 'd', onDrop, true);
    document.removeEventListener(k + 'g', onDrag, true);
  }
  return out;
};
"""

# The browser's name and brand details, as a page sees them (only on a secure page).
_IDENTITY_JS = r"""
async () => {
  const d = navigator.userAgentData;
  if (!d) return [navigator.userAgent, null];
  const more = await d.getHighEntropyValues(['architecture', 'bitness', 'model', 'platformVersion', 'fullVersionList', 'wow64']);
  return [navigator.userAgent, { brands: d.brands, fullVersionList: more.fullVersionList, platform: d.platform, mobile: d.mobile,
    platformVersion: more.platformVersion, architecture: more.architecture, model: more.model, bitness: more.bitness, wow64: more.wow64 }];
}
"""

# Remember what is on screen now, so what appears after the next click (a dropdown's choices, whatever markup
# it uses) can be told apart from the rest of the page.
_MARK_VISIBLE_JS = r"""
() => {
  const before = new WeakSet();
  let n = 0;
  for (const el of document.querySelectorAll('body *')) {
    if (++n > 6000) break;
    const r = el.getBoundingClientRect();
    if (r.width >= 2 && r.height >= 2 && getComputedStyle(el).display !== 'none') before.add(el);
  }
  window.__sbBefore = before;
  return n;
}
"""

# The choices of the dropdown that is open on the page (custom widgets: role=option / menuitem, list items in a
# listbox or menu, and the popup an aria-expanded control points at). With `want`, pick the one whose text matches,
# scroll it into view and say where it is; otherwise list them.
_POPUP_OPTIONS_JS = "([want, near]) => {" + _JS_HELPERS + _FLOATING_NEAR_JS + r"""
  const norm = s => String(s).replace(/\s+/g, ' ').trim();
  const ROLES = '[role="option"],[role="menuitem"],[role="menuitemradio"],[role="menuitemcheckbox"],[role="treeitem"]';
  const popups = new Set();
  for (const el of document.querySelectorAll('[role="listbox"],[role="menu"],[role="tree"]')) popups.add(el);
  for (const host of document.querySelectorAll('[aria-expanded="true"]')) {
    for (const id of (host.getAttribute('aria-controls') || host.getAttribute('aria-owns') || '').split(/\s+/).filter(Boolean)) {
      const pop = host.getRootNode().getElementById ? host.getRootNode().getElementById(id) : document.getElementById(id);
      if (pop) popups.add(pop);
    }
  }
  const cands = new Set();
  for (const el of document.querySelectorAll(ROLES)) cands.add(el);
  const before = window.__sbBefore;                 // set just before the dropdown was opened: whatever is new is a choice
  if (before) {
    let n = 0;
    for (const el of document.querySelectorAll('body *')) {
      if (++n > 6000) break;
      if (before.has(el) || el.children.length) continue;
      const r = el.getBoundingClientRect();
      if (r.width >= 2 && r.height >= 2) cands.add(el);
    }
  }
  for (const pop of popups) {
    const inner = pop.querySelectorAll(ROLES + ',li');
    if (inner.length) inner.forEach(e => cands.add(e));
    else Array.from(pop.children).forEach(e => cands.add(e));
  }
  if (!before && near) for (const k of floatingNear(near, cands, 40)) cands.add(k);   // already open, no ARIA
  const vh = window.innerHeight, vw = window.innerWidth;
  const seen = new Set(), found = [];
  for (const el of cands) {
    const text = norm(el.innerText || el.textContent || el.getAttribute('aria-label') || '').slice(0, 60);
    if (!text || seen.has(el)) continue;
    seen.add(el);
    let r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none') continue;
    found.push({ el, text, selected: el.getAttribute('aria-selected') === 'true' || el.getAttribute('aria-checked') === 'true' });
  }
  // an option and the element holding its text are one choice, not two: keep the outer one
  const choices = found.filter(f => !found.some(o => o !== f && o.text === f.text && o.el.contains(f.el)));
  const label = f => f.text + (f.selected ? ' (selected)' : '');
  if (want === null) return { options: choices.map(label) };
  const w = norm(want).toLowerCase();
  let hit = choices.filter(f => f.text.toLowerCase() === w);
  if (hit.length !== 1) hit = hit.length ? hit : choices.filter(f => w && f.text.toLowerCase().includes(w));
  if (hit.length !== 1) {
    return { error: hit.length ? 'more than one option matches' : 'no option matches', options: choices.map(label) };
  }
  const el = hit[0].el;
  el.scrollIntoView({ block: 'nearest' });
  const r = el.getBoundingClientRect();
  const cx = Math.round(Math.min(Math.max(r.left + r.width / 2, 0), vw - 1));
  const cy = Math.round(Math.min(Math.max(r.top + r.height / 2, 0), vh - 1));
  const top = deepFromPoint(cx, cy);
  if (top && !(el.contains(top) || top.contains(el))) return { error: 'that option is hidden behind something else', options: choices.map(label) };
  return { chosen: hit[0].text, cx, cy };
}
"""

_SNAPSHOT_JS = "(arg) => { const maxEls = arg.max; const near = arg.near || null;" + _UNTRUNCATE_JS + _JS_HELPERS + _FLOATING_NEAR_JS + _DND_LISTS_JS + r"""
  const SEL = [
    'a[href]', 'button', 'input:not([type="hidden"])', 'textarea', 'select', 'summary',
    '[role="button"]', '[role="link"]', '[role="textbox"]', '[role="checkbox"]', '[role="radio"]',
    '[role="combobox"]', '[role="option"]', '[role="menuitem"]', '[role="tab"]', '[role="switch"]',
    '[role="slider"]', '[role="menuitemradio"]', '[role="menuitemcheckbox"]', '[role="treeitem"]',
    '[contenteditable=""]', '[contenteditable="true"]', 'h1', 'h2', 'h3',
    '[draggable="true"]', '[ondragstart]', '[ondrop]', '[ondragover]',
  ];
  const sb = dndLists(arg.dnd);
  const seen = new Set(), els = [];
  const collect = (root) => {
    root.querySelectorAll('[data-sb-file]').forEach(e => e.removeAttribute('data-sb-file'));
    for (const sel of SEL) for (const el of root.querySelectorAll(sel)) {
      if (!seen.has(el)) { seen.add(el); els.push(el); }
    }
    for (const host of root.querySelectorAll('*')) if (host.shadowRoot) collect(host.shadowRoot);
  };
  collect(document);
  for (const el of sb.drop.concat(sb.drag)) if (!seen.has(el)) { seen.add(el); els.push(el); }
  // the choices of an open custom dropdown belong in the list too (the popup an aria-expanded control points at)
  const popupItems = new Set();
  for (const host of Array.from(els)) {
    if (host.getAttribute('aria-expanded') !== 'true') continue;
    for (const id of (host.getAttribute('aria-controls') || host.getAttribute('aria-owns') || '').split(/\s+/).filter(Boolean)) {
      const pop = host.getRootNode().getElementById ? host.getRootNode().getElementById(id) : document.getElementById(id);
      if (!pop) continue;
      const inner = pop.querySelectorAll('[role="option"],[role="menuitem"],[role="treeitem"],li');
      const kids = inner.length ? Array.from(inner) : Array.from(pop.children);
      for (const k of kids.slice(0, 30)) { popupItems.add(k); if (!seen.has(k)) { seen.add(k); els.push(k); } }
    }
  }
  if (near) for (const k of floatingNear(near, seen, 12)) { popupItems.add(k); seen.add(k); els.push(k); }
  const vh = window.innerHeight, vw = window.innerWidth;
  const items = [];
  let fileSeq = 0;
  for (const el of els) {
    if (el.disabled) continue;
    const isFile = el.tagName === 'INPUT' && (el.getAttribute('type') || '').toLowerCase() === 'file';
    let r = el.getBoundingClientRect();
    let st = getComputedStyle(el);
    const shown = r.width >= 2 && r.height >= 2 && st.visibility !== 'hidden' && st.display !== 'none' && st.opacity !== '0';
    if (isFile && !shown) {                         // file inputs are usually hidden behind a styled button: use their label
      const anchor = el.closest('label') || el.parentElement;
      if (!anchor) continue;
      r = anchor.getBoundingClientRect();
      st = getComputedStyle(anchor);
      if (r.width < 2 || r.height < 2 || st.visibility === 'hidden' || st.display === 'none') continue;
    }
    if (r.width < 2 || r.height < 2 || r.bottom < 0 || r.top > vh || r.right < 0 || r.left > vw) continue;
    if (!isFile && (st.visibility === 'hidden' || st.display === 'none' || st.opacity === '0')) continue;
    const cx = Math.round(Math.min(Math.max(r.left + r.width / 2, 0), vw - 1));
    const cy = Math.round(Math.min(Math.max(r.top + r.height / 2, 0), vh - 1));
    const top = deepFromPoint(cx, cy);                        // skip anything covered by a modal/overlay
    if (!isFile && top && !(el.contains(top) || top.contains(el))) continue;

    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    const draggable = el.getAttribute('draggable') === 'true' || el.hasAttribute('ondragstart') || sb.drag.includes(el);
    const dropTarget = el.hasAttribute('ondrop') || el.hasAttribute('ondragover') || sb.drop.includes(el);
    let role = el.getAttribute('role');
    if (!role) {
      if (isFile) role = 'file';
      else if (popupItems.has(el)) role = 'option';
      else if (tag === 'a') role = 'link';
      else if (tag === 'button' || tag === 'summary') role = 'button';
      else if (tag === 'select') role = 'combobox';
      else if (tag === 'textarea') role = 'textbox';
      else if (/^h[1-3]$/.test(tag)) role = 'heading';
      else if (tag === 'input') role = ['checkbox', 'radio'].includes(type) ? type
        : ['submit', 'button', 'reset', 'image'].includes(type) ? 'button' : 'textbox';
      else if (el.isContentEditable) role = 'textbox';
      else if (draggable) role = 'draggable';
      else if (dropTarget) role = 'dropzone';
      else role = 'textbox';
    }
    const isField = tag === 'input' || tag === 'select' || tag === 'textarea';
    const labelled = isField && el.labels && el.labels[0] ? el.labels[0].innerText : '';
    let text = (el.getAttribute('aria-label') || el.getAttribute('alt') || el.getAttribute('placeholder')
      || labelled || (tag === 'select' ? el.getAttribute('name') : (el.innerText || el.value)) || el.textContent
      || el.getAttribute('title') || '')
      .replace(/\s+/g, ' ').trim();
    if (isFile && !text) text = ((el.closest('label') || el.parentElement || {}).innerText || el.getAttribute('name') || '').replace(/\s+/g, ' ').trim();
    text = (untruncate(text, el) || text).slice(0, 80);
    let value = '';
    let options;
    if (tag === 'select') {
      const o = el.selectedOptions && el.selectedOptions[0];
      value = o ? o.text.replace(/\s+/g, ' ').trim().slice(0, 30) : '';
      options = Array.from(el.options).map(x => x.text.replace(/\s+/g, ' ').trim().slice(0, 25));
    } else if ((tag === 'input' || tag === 'textarea') && type !== 'password' && el.value) value = String(el.value).slice(0, 30);
    let href = '';
    if (tag === 'a') {
      try {
        const u = new URL(el.href, location.href);
        href = (u.origin === location.origin ? u.pathname + u.search : '').slice(0, 50);
      } catch (e) {}
    }
    let fileId = null;
    if (isFile) { fileId = ++fileSeq; el.setAttribute('data-sb-file', String(fileId)); }
    const exp = el.getAttribute('aria-expanded');
    items.push({ role, text, type, value, href, cx, cy, y: r.top, x: r.left, options,
                 checked: (type === 'checkbox' || type === 'radio') ? !!el.checked : null,
                 focused: document.activeElement === el,
                 file: isFile, fileId, accept: isFile ? (el.getAttribute('accept') || '').slice(0, 30) : '',
                 multiple: isFile && el.multiple, drag: draggable, drop: dropTarget,
                 expanded: exp === 'true' ? true : exp === 'false' ? false : null,
                 selected: el.getAttribute('aria-selected') === 'true' });
  }
  items.sort((a, b) => (Math.abs(a.y - b.y) > 10 ? a.y - b.y : a.x - b.x));
  const total = items.length;
  const doc = document.documentElement;
  const sh = Math.max(doc.scrollHeight, 1);
  return {
    items: items.slice(0, maxEls), total, vw, vh,
    top: Math.round(100 * window.scrollY / sh),
    bottom: Math.min(100, Math.round(100 * (window.scrollY + vh) / sh)),
  };
}
"""

_VISIBLE_TEXT_JS = "(arg) => {" + _UNTRUNCATE_JS + r"""
  const maxChars = typeof arg === 'number' ? arg : arg.max, whole = typeof arg === 'object' && !!arg.whole;
  const vh = window.innerHeight, vw = window.innerWidth;
  const out = []; let last = null, len = 0;
  const visit = (root) => {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      if (len > maxChars) return;
      const n = walker.currentNode;
      if (n.nodeType === 1) { if (n.shadowRoot) visit(n.shadowRoot); continue; }
      let t = n.nodeValue.replace(/\s+/g, ' ').trim();
      if (!t) continue;
      const p = n.parentElement || (n.parentNode && n.parentNode.host);
      if (!p || ['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(p.tagName)) continue;
      const range = document.createRange(); range.selectNodeContents(n);
      const r = range.getBoundingClientRect();
      if (r.width < 1 || r.height < 1 || r.right < 0 || r.left > vw) continue;
      if (!whole && (r.bottom < 0 || r.top > vh)) continue;
      const full = untruncate(t, p);
      if (full) t = full;
      const st = getComputedStyle(p);
      if (st.visibility === 'hidden' || st.display === 'none') continue;
      out.push(p === last ? ' ' + t : '\n' + t); last = p; len += t.length + 1;
    }
  };
  if (document.body) visit(document.body);
  return out.join('').trim().slice(0, maxChars);
}
"""

# Pick an option of the native <select> under (x, y) by its visible text or value.
_SELECT_JS = "([x, y, want]) => {" + _JS_HELPERS + r"""
  let el = deepFromPoint(x, y);
  el = el && (el.tagName === 'SELECT' ? el : el.closest && el.closest('select'));
  if (!el) return { error: 'no dropdown at that spot' };
  const norm = s => String(s).replace(/\s+/g, ' ').trim().toLowerCase();
  const w = norm(want);
  const opts = Array.from(el.options).filter(o => !o.disabled);
  let hit = opts.filter(o => norm(o.text) === w || norm(o.value) === w);
  if (hit.length !== 1) hit = hit.length ? hit : opts.filter(o => w && norm(o.text).includes(w));
  if (hit.length !== 1) {
    return { error: hit.length ? 'more than one option matches' : 'no option matches',
             options: opts.map(o => o.text.replace(/\s+/g, ' ').trim()) };
  }
  hit[0].selected = true;
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
  return { chosen: hit[0].text.replace(/\s+/g, ' ').trim() };
}
"""

# Find visible text (case-insensitive), through shadow roots. skip < 0 counts only; otherwise it
# scrolls the match numbered `skip` into view.
_FIND_JS = r"""
([needle, skip]) => {
  // Match against the page's text as a reader sees it, not one text node at a time: a label such as
  // "First appeared" is often split by inline markup (<span>&nbsp;</span>, <b>, <a>) into several nodes.
  const norm = s => String(s).replace(/\s+/g, ' ').trim().toLowerCase();
  const n = norm(needle);
  let buf = '';
  const starts = [], nodes = [];                       // where each node's text begins in buf
  const blockOf = new Map();
  const block = (el) => {
    if (blockOf.has(el)) return blockOf.get(el);
    let b = el;
    while (b && b.parentElement && /^(inline|contents)$/.test(getComputedStyle(b).display)) b = b.parentElement;
    blockOf.set(el, b);
    return b;
  };
  let lastBlock = null;
  const visit = (root) => {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const node = walker.currentNode;
      if (node.nodeType === 1) { if (node.shadowRoot) visit(node.shadowRoot); continue; }
      const p = node.parentElement || (node.parentNode && node.parentNode.host);
      if (!p || ['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(p.tagName)) continue;
      if (!p.getClientRects().length || getComputedStyle(p).visibility === 'hidden') { lastBlock = null; continue; }
      let t = node.nodeValue.replace(/\s+/g, ' ');
      if (!t) continue;
      const b = block(p);
      if (b !== lastBlock && buf && !buf.endsWith('\n')) buf += '\n';   // a block boundary ends a phrase
      if (buf.endsWith(' ') && t.startsWith(' ')) t = t.slice(1);
      if (!t) continue;
      starts.push(buf.length); nodes.push(node);
      buf += t;
      lastBlock = b;
    }
  };
  if (document.body && n) visit(document.body);
  const low = buf.toLowerCase();
  const found = [];
  if (n) for (let i = low.indexOf(n); i >= 0; i = low.indexOf(n, i + n.length)) found.push(i);
  if (skip < 0 || skip >= found.length) return { count: found.length };
  const at = found[skip];
  let k = starts.length - 1;
  while (k > 0 && starts[k] > at) k--;
  const node = nodes[k], p = node.parentElement || node.parentNode.host;
  p.scrollIntoView({ block: 'center', inline: 'nearest' });
  return { count: found.length, snippet: buf.slice(Math.max(0, at - 50), at + n.length + 70).replace(/\n+/g, ' ').replace(/ +/g, ' ').trim() };
}
"""


# The first element matching a selector, looking through open shadow roots too.
_DEEP_QUERY_JS = r"""(() => {
  const sel = %s;
  const find = (root) => {
    const hit = root.querySelector(sel);
    if (hit) return hit;
    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) { const inner = find(el.shadowRoot); if (inner) return inner; }
    return null;
  };
  return find(document);
})()"""


_KEY_ALIASES = {
    "down": "ArrowDown", "up": "ArrowUp", "left": "ArrowLeft", "right": "ArrowRight",
    "arrowdown": "ArrowDown", "arrowup": "ArrowUp", "arrowleft": "ArrowLeft", "arrowright": "ArrowRight",
    "return": "Enter", "enter": "Enter", "esc": "Escape", "escape": "Escape", "tab": "Tab",
    "space": " ", "spacebar": " ", "backspace": "Backspace", "delete": "Delete", "del": "Delete",
    "pageup": "PageUp", "pagedown": "PageDown", "page up": "PageUp", "page down": "PageDown",
    "home": "Home", "end": "End",
    "ctrl": "Control", "control": "Control", "cmd": "Meta", "command": "Meta", "meta": "Meta",
    "option": "Alt", "alt": "Alt", "shift": "Shift",
}


def normalize_key(key: str) -> str:
    """Accept the names models actually use ("Down", "Return", "ctrl+a") and give the browser the DOM key names."""
    key = (key or "").strip()
    if len(key) > 1 and "+" in key.strip("+"):
        return "+".join(normalize_key(part) for part in key.split("+"))
    return _KEY_ALIASES.get(key.lower(), key)


# Permission names callers use, and the browser's own names for them (Browser.grantPermissions).
_CDP_PERMISSIONS = {
    "geolocation": "geolocation", "notifications": "notifications", "camera": "videoCapture", "microphone": "audioCapture",
    "clipboard-read": "clipboardReadWrite", "clipboard-write": "clipboardSanitizedWrite", "midi": "midi",
    "midi-sysex": "midiSysex", "payment-handler": "paymentHandler", "background-sync": "backgroundSync",
    "accelerometer": "sensors", "gyroscope": "sensors", "magnetometer": "sensors", "ambient-light-sensor": "sensors",
    "accessibility-events": "accessibilityEvents", "storage-access": "storageAccess",
}
PERMISSIONS = frozenset(_CDP_PERMISSIONS)
DIALOG_POLICIES = ("auto", "accept", "dismiss")


def dialog_note(dialogs: "list[dict[str, Any]]") -> str:
    """One line per JavaScript dialog, for the model."""
    lines = []
    for d in dialogs:
        why = " (a guardrail stopped it being accepted)" if d.get("vetoed") else ""
        lines.append(f'\n[A {d["type"]} dialog appeared: "{d["message"]}". It was {d["action"]}{why}.]')
    return "".join(lines)


class BrowserError(RuntimeError):
    pass


class PageNotResponding(BrowserError):
    """The tab did not answer in time, usually because a new page has been requested and has not arrived yet."""


@dataclass
class Snapshot:
    text: str                                   # what the model reads
    elements: list[dict[str, Any]] = field(default_factory=list)
    url: str = ""
    title: str = ""


def _browser_ws(url: str, headers: dict[str, str]) -> str:
    """The browser-wide DevTools websocket behind a ``ws(s)://`` address or an ``http(s)://host:port`` endpoint."""
    if url.startswith(("ws://", "wss://")):
        return url
    if not url.startswith(("http://", "https://")):
        raise BrowserError(f"cdp_url must start with ws://, wss://, http:// or https://, not {url!r}.")
    req = urllib.request.Request(url.rstrip("/") + "/json/version", headers=headers)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return str(json.load(resp)["webSocketDebuggerUrl"])


class Browser:
    """
    Args:
        headless: run without a visible window.
        channel: ``"chrome"``, ``"chromium"`` or ``"msedge"``: which installed browser to start. By default
            Google Chrome is used, then Chromium, then Microsoft Edge.
        executable_path: path to a specific Chromium-based browser binary.
        user_data_dir: keep cookies and logins between runs in this folder. Without it every run gets a fresh,
            throwaway profile.
        viewport: (width, height) of the page area. The window is sized to fit it; nothing is emulated.
        args: extra command-line flags for the browser (for example ``["--window-position=-2400,-2400"]``).
        record_video_dir: folder to record a video of each page (WebM, at the viewport size; needs ``ffmpeg`` on
            the PATH). The files are finished when the browser closes; :meth:`video_paths` lists them. Shows the
            page, not the window.
        cdp_url: attach to a browser that is already running and exposes the Chrome DevTools Protocol
            (``wss://...`` from a cloud provider, or ``http://localhost:9222`` for a local Chrome started
            with ``--remote-debugging-port``) instead of launching one. Selfbrowse uses the browser's
            first tab and leaves the browser running when it closes.
        cdp_headers: extra headers for the CDP connection (provider auth).
        cloud: a provider from :mod:`selfbrowse.cloud` (for example ``AgentCoreBrowser()``) that starts a
            remote browser session and returns where to connect; the session is stopped on close.
            Remote browsers cannot record video or use a profile folder, and ``viewport`` is theirs to set.
    """

    def __init__(
        self,
        *,
        headless: bool = True,
        channel: str | None = None,
        executable_path: str | None = None,
        user_data_dir: str | Path | None = None,
        viewport: tuple[int, int] = (1280, 800),
        args: "list[str] | None" = None,
        screenshot_quality: int = 60,
        timeout_ms: int = 15000,
        max_elements: int = 120,
        permissions: "list[str] | None" = None,
        dialogs: str = "auto",
        record_video_dir: "str | Path | None" = None,
        cdp_url: str | None = None,
        cdp_headers: "dict[str, str] | None" = None,
        cloud: Any = None,
    ) -> None:
        if cdp_url and cloud:
            raise BrowserError("Pass either cdp_url or cloud, not both.")
        if cdp_url or cloud:
            for what, given in (("record_video_dir", record_video_dir), ("user_data_dir", user_data_dir),
                                ("executable_path", executable_path), ("channel", channel)):
                if given:
                    raise BrowserError(f"{what} does not apply to a remote browser (the provider runs it).")
        self.cdp_url = cdp_url
        self.cdp_headers = dict(cdp_headers or {})
        self.cloud = cloud
        self.live_view_url: str | None = None
        bad = [p for p in (permissions or []) if p not in PERMISSIONS]
        if bad:
            raise BrowserError(f"Unknown permission {bad[0]!r}. Choose from: {', '.join(sorted(PERMISSIONS))}.")
        if dialogs not in DIALOG_POLICIES:
            raise BrowserError(f"dialogs must be one of: {', '.join(DIALOG_POLICIES)}.")
        self.permissions = list(permissions or [])
        self.dialogs = dialogs
        self.record_video_dir = Path(record_video_dir).expanduser() if record_video_dir else None
        self._videos: list[Path] = []
        self.on_dialog: "Callable[[dict[str, Any]], bool | None] | None" = None   # may veto accepting
        self._nav_check: "Callable[[str], tuple[str, str] | None] | None" = None
        self._refused: list[tuple[str, str, str]] = []     # navigations stopped before any request was made
        self._dialog_log: list[dict[str, Any]] = []
        self.headless = headless
        self.channel = channel
        self.executable_path = executable_path
        self.user_data_dir = Path(user_data_dir).expanduser() if user_data_dir else None
        self.viewport = viewport
        self.args = list(args or [])
        self.screenshot_quality = max(10, min(95, screenshot_quality))
        self.timeout_ms = timeout_ms
        self.max_elements = max_elements
        self._conn: Connection | None = None
        self._ctx: Context | None = None
        self._launched: Launched | None = None
        self._page: Page | None = None
        self._dnd_token = "sb" + secrets.token_hex(6)   # names the events the drag watcher answers on
        self._elements: list[dict[str, Any]] = []
        self._click_point: tuple[str, int, int] | None = None   # (url, x, y) of the last click: where a dropdown may have opened
        self._frames: list[Frame] = []                  # frames the latest snapshot read; el["frame"] indexes this
        self._stuck: Page | None = None                 # a tab that did not answer while its new page was on the way

    # ── lifecycle ──────────────────────────────────────────────────────────────────
    def start(self) -> "Browser":
        if self._page is not None:
            return self
        remote = bool(self.cdp_url or self.cloud)
        ffmpeg = ffmpeg_path() if self.record_video_dir else None
        if self.record_video_dir and not ffmpeg:
            raise BrowserError("record_video_dir needs ffmpeg on the PATH (macOS: brew install ffmpeg; "
                               "Debian/Ubuntu: apt install ffmpeg).")
        headers: dict[str, str] = {}
        try:
            if remote:
                url, headers = self.cdp_url or "", self.cdp_headers
                if self.cloud:
                    target = self.cloud.open()
                    url, headers, self.live_view_url = target.url, {**target.headers, **headers}, target.live_view_url
                ws_url = _browser_ws(url, headers)
            else:
                exe = self.executable_path or find_browser(self.channel)
                self._launched = launch(exe, headless=self.headless, user_data_dir=self.user_data_dir,
                                        window=self.viewport, extra_args=self.args)
                ws_url = self._launched.ws_url
            self._conn = Connection(ws_url, headers)
        except LaunchError as exc:
            self.close()
            raise BrowserError(f"Could not start a browser: {exc}") from None
        except Exception as exc:
            self.close()
            if remote:
                raise BrowserError(f"Could not connect to the remote browser: {exc}") from exc
            raise BrowserError(f"Could not connect to the browser: {exc}") from exc
        try:
            self._finish_start(ffmpeg)
        except Exception as exc:
            self.close()
            raise exc if isinstance(exc, BrowserError) else BrowserError(f"Could not set up the browser: {exc}") from exc
        return self

    def _finish_start(self, ffmpeg: str | None) -> None:
        assert self._conn is not None
        browser = Session(self._conn, None)
        identity = self._read_identity(browser)      # before the tab manager: its temporary tab is not "the page"
        ctx = self._ctx = Context(self._conn, timeout=self.timeout_ms / 1000)
        ctx.init_scripts = [_DND_WATCH_JS.replace("__TOKEN__", self._dnd_token)]
        ctx.user_agent = identity
        ctx.on_dialog = self._decide_dialog
        ctx.on_refused = lambda who, why, url: self._refused.append((who, why, url))
        if self.record_video_dir and ffmpeg:
            self.record_video_dir.mkdir(parents=True, exist_ok=True)
            ctx.video_dir, ctx.video_size, ctx.ffmpeg = self.record_video_dir, self.viewport, ffmpeg
        if self._nav_check:
            ctx.nav_check = self._nav_check
        if self.permissions:
            try:
                browser.send("Browser.grantPermissions",
                             {"permissions": sorted({_CDP_PERMISSIONS[p] for p in self.permissions})})
            except CDPError as exc:
                raise BrowserError(f"Could not grant permissions {self.permissions}: {exc}") from None
        ctx.start()
        pages = ctx.open_pages()
        self._page = pages[0] if pages else ctx.new_page()
        ctx.on_page = self._on_new_page                # follow links that open a new tab
        if self._launched:
            self._fit_viewport(browser)

    def _fit_viewport(self, browser: Session) -> None:
        """Grow the window by whatever its frame takes, so the page area is exactly ``viewport``."""
        page = self.page
        try:
            inner = page.evaluate("[innerWidth, innerHeight]")
            win = browser.send("Browser.getWindowForTarget", {"targetId": page.target_id})
            dw, dh = self.viewport[0] - inner[0], self.viewport[1] - inner[1]
            if dw or dh:
                bounds = win["bounds"]
                browser.send("Browser.setWindowBounds", {"windowId": win["windowId"], "bounds": {
                    "width": bounds["width"] + dw, "height": bounds["height"] + dh}})
                page.wait_for_timeout(150)
        except (CDPError, TypeError, KeyError):
            pass                                       # best effort: a window manager may refuse the size

    def refuse_navigations(self, check: "Callable[[str], tuple[str, str] | None]") -> None:
        """Stop page navigations (clicks, form posts, redirects, frames) to places ``check`` refuses, before the request
        is made. ``check(url)`` returns ``(who, reason)`` to refuse. Without this a click is only judged after the page has
        loaded, by which time the site has already received the request and anything in it. Only document requests are
        held for the check; images, scripts and the HTTP cache are left alone."""
        self._nav_check = check
        if self._ctx is not None:
            self._ctx.refuse_navigations(check)

    def take_refused(self) -> list[tuple[str, str, str]]:
        """Navigations refused since the last call, as ``(guardrail, reason, url)``."""
        out, self._refused = self._refused, []
        return out

    def video_paths(self) -> list[Path]:
        """Video files recorded so far, one per page (complete once the browser has closed)."""
        return list(self._videos)

    def is_alive(self) -> bool:
        """False before :meth:`start`, and once the person closed the window or the browser process went away."""
        if self._page is None or self._conn is None or self._ctx is None:
            return False
        return self._conn.alive and bool(self._ctx.open_pages())

    def close(self) -> None:
        try:
            if self._ctx is not None:
                self._videos = self._ctx.stop_recording()
            if self._conn is not None:
                if self._launched is not None:         # a remote browser is not ours to close; dropping the connection is enough
                    try:
                        self._conn.send("Browser.close", timeout=5)
                    except CDPError:
                        pass
                self._conn.close()
        finally:                                       # whatever failed above, the browser process and its files go
            if self._launched is not None:
                stop(self._launched)
            if self.cloud:
                try:
                    self.cloud.close()
                except Exception:
                    pass
            self._conn = self._ctx = self._launched = self._page = None

    def __enter__(self) -> "Browser":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _on_new_page(self, page: Page) -> None:
        self._page = page

    def _read_identity(self, browser: Session) -> dict[str, Any] | None:
        """For a headless browser: what to report instead of "HeadlessChrome", or None to change nothing.

        Overriding the user agent alone makes Chrome stop sending the ``sec-ch-ua`` headers and empties
        ``navigator.userAgentData``, so the brand details are read here and given back with the new name. They are
        only visible to a secure page, so a temporary tab is opened on an address that is answered locally."""
        try:
            if "HeadlessChrome" not in browser.send("Browser.getVersion").get("userAgent", ""):
                return None
        except CDPError:
            return None
        assert self._conn is not None
        conn, target, sid = self._conn, None, None
        gone = threading.Event()

        def detached(p: dict, _s: Any) -> None:
            if p.get("sessionId") == sid:
                gone.set()
        try:
            target = browser.send("Target.createTarget", {"url": "about:blank"})["targetId"]
            sid = browser.send("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
            tab = Session(conn, sid)
            tab.on("Fetch.requestPaused", lambda p, _s: tab.send("Fetch.fulfillRequest", {      # never leaves this computer
                "requestId": p["requestId"], "responseCode": 200,
                "responseHeaders": [{"name": "content-type", "value": "text/html"}], "body": ""}))
            tab.send("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
            tab.send("Page.navigate", {"url": "https://identity.selfbrowse.invalid/"})
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                found = tab.send("Runtime.evaluate", {"expression": "location.protocol", "returnByValue": True})
                if found.get("result", {}).get("value") == "https:":
                    break
                time.sleep(0.05)
            res = tab.send("Runtime.evaluate", {"expression": f"({_IDENTITY_JS})()", "awaitPromise": True, "returnByValue": True})
            ua, data = res["result"]["value"]
        except (CDPError, KeyError, TypeError, ValueError):
            return None                                # better to leave the name as it is than to send half of it
        finally:
            if target is not None:
                conn.on("Target.detachedFromTarget", detached)
                try:
                    browser.send("Target.closeTarget", {"targetId": target})
                    gone.wait(5)
                except CDPError:
                    pass
                conn.off("Target.detachedFromTarget", detached)
                if sid:
                    conn.drop_session(sid)
        if "HeadlessChrome" not in ua or not data or not data.get("brands"):
            return None
        for key in ("brands", "fullVersionList"):
            seen: dict[str, dict[str, str]] = {}
            for brand in data.get(key) or []:
                name = "Chromium" if brand["brand"] == "HeadlessChrome" else brand["brand"]
                seen.setdefault(name, {"brand": name, "version": brand["version"]})
            data[key] = list(seen.values())
        return {"userAgent": ua.replace("HeadlessChrome", "Chrome"), "userAgentMetadata": data}

    def _decide_dialog(self, dialog: dict[str, Any]) -> tuple[bool, str | None]:
        """alert / confirm / prompt / beforeunload. Record it, then accept or dismiss per policy."""
        kind = dialog["type"]
        info: dict[str, Any] = {"type": kind, "message": (dialog.get("message") or "")[:300]}
        if self.dialogs == "accept":
            accept = True
        elif self.dialogs == "dismiss":
            accept = False
        else:                                           # auto: harmless ones go through, choices are declined
            accept = kind in ("alert", "beforeunload")
        if accept and self.on_dialog:
            try:
                if self.on_dialog(dict(info)) is False:
                    accept = False
                    info["vetoed"] = True
            except Exception:
                accept = False
        info["action"] = "accepted" if accept else "dismissed"
        self._dialog_log.append(info)
        return accept, None

    def pop_dialogs(self) -> list[dict[str, Any]]:
        """Dialogs that appeared since the last call (and what was done with them)."""
        out, self._dialog_log = self._dialog_log, []
        return out

    @property
    def page(self) -> Page:
        if self._page is None or self._ctx is None:
            raise BrowserError("Browser is not started. Use `with Browser() as b:` or call .start().")
        if self._page.closed:                           # a popup closed itself: fall back to an open tab
            open_pages = self._ctx.open_pages()
            if not open_pages:
                raise BrowserError("All browser tabs are closed.")
            self._page = open_pages[-1]
        return self._page

    # ── state ──────────────────────────────────────────────────────────────────────
    @property
    def url(self) -> str:
        return self.page.url

    @property
    def title(self) -> str:
        try:
            return self.page.title()
        except Exception:
            return ""

    def snapshot(self) -> Snapshot:
        """Numbered list of what is clickable or typeable in the current viewport (frames and shadow DOM included)."""
        near = self._click_point if self._click_point and self._click_point[0] == self.page.url else None
        try:
            data = self._eval(_SNAPSHOT_JS, {"max": self.max_elements, "near": list(near[1:]) if near else None, "dnd": self._dnd_token})
        except PageNotResponding as exc:
            self._elements, self._frames = [], []
            text = (f"[{self.page.url}]\n[the page is still loading: {exc}. Give it a moment and look again, "
                    "or go back and try something else]")
            return Snapshot(text, [], self.page.url, "")
        page = self.page
        items = [dict(i, frame=0, lx=i["cx"], ly=i["cy"]) for i in data["items"]]
        total = data["total"]
        self._frames = [page.main_frame]
        for frame, ox, oy, box in self._child_frames(data["vw"], data["vh"]):
            sub = self._eval_in(frame, _SNAPSHOT_JS, {"max": self.max_elements, "dnd": self._dnd_token})
            if not sub:
                continue
            idx = len(self._frames)
            self._frames.append(frame)
            total += sub["total"]
            for it in sub["items"]:
                gx, gy = it["cx"] + ox, it["cy"] + oy
                inside = (box["x"] <= gx <= box["x"] + box["width"] and box["y"] <= gy <= box["y"] + box["height"]
                          and 0 <= gx < data["vw"] and 0 <= gy < data["vh"])
                if not inside:
                    total -= 1
                    continue
                items.append(dict(it, frame=idx, lx=it["cx"], ly=it["cy"], cx=round(gx), cy=round(gy),
                                  x=it["x"] + ox, y=it["y"] + oy))
        if len(self._frames) > 1:
            items.sort(key=lambda a: (a["y"] // 10, a["x"]))   # frames' elements slot into reading order
        items = items[: self.max_elements]
        self._elements = []
        lines = [f'[{self.title[:80]!r} | {page.url}]']
        tabs = self.tab_summary()
        if tabs:
            lines.append(tabs)
        lines.append(f'[viewport shows {data["top"]}–{data["bottom"]}% of the page]')
        for ref, el in enumerate(items, 1):
            el = dict(el, ref=ref)
            self._elements.append(el)
            extras = []
            if el.get("focused"):
                extras.append("focused")
            if el.get("value"):
                extras.append(f'value="{el["value"]}"')
            if el.get("options"):
                opts = el["options"]
                shown = " | ".join(opts[:12]) + (f" | …+{len(opts) - 12}" if len(opts) > 12 else "")
                extras.append(f"options: {shown}")
            if el.get("checked") is True:
                extras.append("checked")
            elif el.get("checked") is False:
                extras.append("unchecked")
            if el.get("expanded") is True:
                extras.append("open")
            elif el.get("expanded") is False:
                extras.append("closed")
            if el.get("selected"):
                extras.append("selected")
            if el.get("file"):
                if el.get("accept"):
                    extras.append(f'accepts {el["accept"]}')
                if el.get("multiple"):
                    extras.append("several files")
            if el.get("drag") and el["role"] != "draggable":
                extras.append("draggable")
            if el.get("drop") and el["role"] != "dropzone":
                extras.append("drop target")
            if el.get("type") and el["type"] not in ("text", "submit", "button", "checkbox", "radio", "file", ""):
                extras.append(f'type={el["type"]}')
            if el.get("href"):
                extras.append(f'→{el["href"]}')
            label = f'"{el["text"]}"' if el["text"] else "(no label)"
            lines.append(f'#{ref} {el["role"]} {label}' + (f' ({", ".join(extras)})' if extras else ""))
        hidden = total - len(items)
        if hidden > 0:
            lines.append(f"[+{hidden} more elements in view not shown]")
        if not items:
            lines.append("[no interactive elements found — try screenshot, scroll or wait]")
        return Snapshot("\n".join(lines), list(self._elements), page.url, self.title)

    def _child_frames(self, vw: int, vh: int, limit: int = 8) -> list[tuple[Frame, float, float, dict[str, float]]]:
        """Visible iframes as (frame, content-left, content-top, box), positions relative to the main viewport."""
        found: list[tuple[Frame, float, float, dict[str, float]]] = []
        try:
            frames = self.page.frames()[1:]
        except CDPError:
            return found
        for frame in frames:
            if len(found) >= limit:
                break
            try:
                where = frame.box()
            except CDPError:
                continue                               # detached, or not laid out (display: none)
            if where is None:
                continue
            box, left, top = where
            if box["width"] < 10 or box["height"] < 10:
                continue
            if box["x"] + box["width"] < 0 or box["y"] + box["height"] < 0 or box["x"] > vw or box["y"] > vh:
                continue
            found.append((frame, left, top, box))
        return found

    def _eval_in(self, frame: Frame, script: str, arg: Any) -> Any:
        """evaluate inside one frame; None if the frame is gone or still loading."""
        try:
            return frame.evaluate(script, arg)
        except CDPError:
            return None

    # ── tabs ────────────────────────────────────────────────────────────────────────
    def _open_pages(self) -> list[Page]:
        return self._ctx.open_pages() if self._ctx else []

    def tab_summary(self) -> str:
        """One line naming the open tabs, or '' when there is only one."""
        pages = self._open_pages()
        if len(pages) < 2:
            return ""
        current = self.page
        parts = []
        for i, p in enumerate(pages, 1):
            try:
                title = p.title()[:30] or p.url[:30]
            except Exception:
                title = "(loading)"
            parts.append(f'{i} "{title}"' + (" (current)" if p is current else ""))
        return "[tabs: " + " · ".join(parts) + "]"

    def switch_tab(self, index: int) -> str:
        pages = self._open_pages()
        if not 1 <= index <= len(pages):
            raise BrowserError(f"No tab {index}; there are {len(pages)} open tab(s).")
        self._page = pages[index - 1]
        self.bring_to_front()
        self._settle()
        return f'switched to tab {index} "{self.title[:40]}"'

    def close_tab(self, index: int | None = None) -> str:
        pages = self._open_pages()
        if len(pages) < 2:
            raise BrowserError("That is the only open tab; it cannot be closed.")
        target = self.page if index is None else (pages[index - 1] if 1 <= index <= len(pages) else None)
        if target is None:
            raise BrowserError(f"No tab {index}; there are {len(pages)} open tab(s).")
        was_current = target is self.page
        opener = None
        try:
            opener = target.opener()
        except Exception:
            pass
        pos = pages.index(target)
        target.close()
        if was_current:
            left = self._open_pages()
            self._page = opener if opener in left else left[max(0, min(pos - 1, len(left) - 1))]
            self.bring_to_front()
            self._settle()
        return f"closed tab {pos + 1}; now on \"{self.title[:40]}\""

    def visible_text(self, max_chars: int = 3000, whole: bool = False) -> str:
        """The text currently on screen (not just the clickable parts), iframes included.

        whole=True reads the entire page, not only the part in view (still limited to max_chars)."""
        arg: Any = {"max": max_chars, "whole": True} if whole else max_chars
        try:
            text = self._eval(_VISIBLE_TEXT_JS, arg)
        except PageNotResponding:
            return ""
        if len(text) < max_chars:
            vw, vh = self.viewport
            for frame, _, _, _ in self._child_frames(vw, vh):
                extra = self._eval_in(frame, _VISIBLE_TEXT_JS, ({"max": max_chars - len(text), "whole": True} if whole else max_chars - len(text)))
                if extra:
                    text = (text + "\n" + extra).strip()
                if len(text) >= max_chars:
                    break
        return text[:max_chars]

    def _eval(self, script: str, arg: Any) -> Any:
        """page.evaluate that survives the page navigating underneath it, and gives up on a page that does not answer
        within the browser's timeout (twice) instead of hanging."""
        wait = max(1.0, min(self.timeout_ms / 1000, 10.0))
        page = self.page
        if self._stuck is page and not page.wait_for_load(0):
            raise PageNotResponding("the new page has still not arrived")   # already waited for this navigation
        self._stuck = None
        last: Exception | None = None
        timeouts = 0
        for _ in range(5):
            try:
                return page.evaluate(script, arg, timeout=wait)
            except ContextLost as exc:
                last = exc
                page.wait_for_load(5)
                page.wait_for_timeout(500)
            except CommandTimeout as exc:
                last, timeouts = exc, timeouts + 1
                if timeouts == 2:
                    self._stuck = page
                    raise PageNotResponding(f"no answer after {2 * wait:g}s") from None
                page.wait_for_load(wait)
        raise BrowserError(f"page kept navigating: {last}")

    def describe_ref(self, ref: int) -> dict[str, str] | None:
        el = self._el(ref)
        return {"role": el["role"], "text": el["text"]} if el else None

    def resolve_ref(self, role: str, text: str) -> int | None:
        """Re-find an element by role+text on a fresh snapshot; None if missing or ambiguous."""
        self.snapshot()
        role, text = (role or "").strip().lower(), (text or "").strip().lower()
        same = [e for e in self._elements if e["role"].lower() == role]
        exact = [e for e in same if e["text"].strip().lower() == text]
        if len(exact) == 1:
            return exact[0]["ref"]
        part = [e for e in same if text and text in e["text"].lower()]
        return part[0]["ref"] if len(part) == 1 else None

    def locate_ref(self, ref: int) -> dict[str, Any] | None:
        """Describe element #ref well enough to find it again: role, text, and which of the identical ones it is."""
        el = self._el(ref)
        if el is None:
            return None
        text = el["text"].strip().lower()
        twins = [e for e in self._elements if e["role"] == el["role"] and e["text"].strip().lower() == text]
        return {"role": el["role"], "text": el["text"], "nth": twins.index(el) if el in twins else 0, "of": len(twins)}

    def find_ref(self, role: str, text: str, nth: int = 0, of: int = 1) -> int | None:
        """Re-find an element on a fresh snapshot. Uses the exact label; falls back to a unique partial match.

        When the page lists as many identical elements as were seen when recording, ``nth`` picks the same one.
        Returns None if it cannot tell which element is meant.
        """
        self.snapshot()
        role, text = (role or "").strip().lower(), (text or "").strip().lower()
        same = [e for e in self._elements if e["role"].lower() == role]
        exact = [e for e in same if e["text"].strip().lower() == text]
        if len(exact) == 1:
            return exact[0]["ref"]
        if exact and len(exact) == of and 0 <= nth < len(exact):
            return exact[nth]["ref"]
        if exact:
            return None
        part = [e for e in same if text and text in e["text"].lower()]
        return part[0]["ref"] if len(part) == 1 else None

    def _el(self, ref: int) -> dict[str, Any] | None:
        return next((e for e in self._elements if e["ref"] == ref), None)

    # ── actions ────────────────────────────────────────────────────────────────────
    def goto(self, url: str) -> str:
        if "://" not in url:
            url = "https://" + url
        self.page.goto(url)
        self._settle()
        return self.page.url

    def click_ref(self, ref: int) -> str:
        el = self._el(ref)
        if el is None:
            raise BrowserError(f"No element #{ref} in the latest page list; refs change after every page change.")
        self.page.mouse.click(el["cx"], el["cy"])
        self._click_point = (self.page.url, el["cx"], el["cy"])     # a dropdown opened by this click lists its choices next
        self._settle()
        return f'clicked #{ref} {el["role"]} "{el["text"][:40]}"'

    def click_at(self, x: int, y: int) -> str:
        self.page.mouse.click(x, y)
        self._settle()
        return f"clicked at ({x}, {y})"

    def select_ref(self, ref: int, option: str) -> str:
        """Choose an option of the native dropdown #ref by its text or value."""
        el = self._el(ref)
        if el is None:
            raise BrowserError(f"No element #{ref} in the latest page list; refs change after every page change.")
        if not el.get("options"):
            return self._select_custom(ref, el, option)
        frame = self._frame_of(el)
        res = self._eval_in(frame, _SELECT_JS, [el["lx"], el["ly"], option])
        if not res:
            raise BrowserError("the page changed before the option could be chosen; read the new list and try again")
        if res.get("error"):
            opts = " | ".join(res.get("options", [])[:12])
            raise BrowserError(f'{res["error"]} for "{option}". Options: {opts}')
        self._settle()
        return f'selected "{res["chosen"]}" in #{ref}'

    def _frame_of(self, el: dict[str, Any]) -> Frame:
        return self._frames[el.get("frame", 0)] if self._frames else self.page.main_frame

    def _select_custom(self, ref: int, el: dict[str, Any], option: str) -> str:
        """Choose from a dropdown built from page elements: open it if it is not open, find the option, click it."""
        if el["role"] not in ("combobox", "button", "textbox", "listbox"):
            raise BrowserError(f"#{ref} is not a dropdown. Click it, then click the option you want.")
        frame = self._frame_of(el)
        dx, dy = el["cx"] - el["lx"], el["cy"] - el["ly"]        # where this frame sits on the page
        # A dropdown that says it is closed is opened first: options showing elsewhere on the page are not its choices.
        closed = el.get("expanded") is False
        res = {} if closed else self._eval_in(frame, _POPUP_OPTIONS_JS, [option, [el["lx"], el["ly"]]]) or {}
        opened = False
        if closed or ("chosen" not in res and not res.get("options") and el.get("expanded") is not True):
            opened = True
            self._eval_in(frame, _MARK_VISIBLE_JS, None)            # so the choices can be told from the rest of the page
            self.page.mouse.click(el["cx"], el["cy"])              # nothing is showing: open it, then look again
            self.page.wait_for_timeout(350)
            res = self._eval_in(frame, _POPUP_OPTIONS_JS, [option, [el["lx"], el["ly"]]]) or {}
        self._eval_in(frame, "() => { window.__sbBefore = null; }", None)
        if res.get("error"):
            opts = " | ".join(res.get("options", [])[:12])
            if opts:
                where = f" Options: {opts}"
            elif opened:
                where = f" I opened #{ref} but no choices appeared: read the page and click the option by its number if it is listed."
            else:
                where = f" No options are showing: click #{ref} to open it, or type to filter."
            raise BrowserError(f'{res["error"]} for "{option}".{where}')
        if "chosen" not in res:
            raise BrowserError("the page changed before the option could be chosen; read the new list and try again")
        self.page.mouse.click(res["cx"] + dx, res["cy"] + dy)
        self._click_point = None
        self._settle()
        return f'selected "{res["chosen"]}" in #{ref}'

    def upload_ref(self, ref: int, path: str) -> str:
        """Attach a local file to the file input #ref, or to the button that opens a file picker."""
        el = self._el(ref)
        if el is None:
            raise BrowserError(f"No element #{ref} in the latest page list; refs change after every page change.")
        file = Path(path).expanduser().resolve()
        name = file.name
        if not file.is_file():
            raise BrowserError(f"could not attach {name} to #{ref}: no such file")
        if el.get("file"):
            frame = self._frame_of(el)
            try:
                node = frame.object_id(_DEEP_QUERY_JS % json.dumps(f'[data-sb-file="{el["fileId"]}"]'))
                if not node:
                    raise CDPError("the file input is no longer on the page")
                frame.session.send("DOM.setFileInputFiles", {"files": [str(file)], "objectId": node})
            except CDPError as exc:
                raise BrowserError(f"could not attach {name} to #{ref}: {str(exc).splitlines()[0][:120]}") from None
        elif not self._upload_through_picker(el, file):
            raise BrowserError(f'#{ref} "{el["text"][:40]}" did not open a file picker. '
                               "Use a control with the role file, or the button that says upload or choose file.")
        self.page.wait_for_timeout(300)
        self._settle()
        return f'attached "{name}" to #{ref} "{el["text"][:40]}"'

    def _upload_through_picker(self, el: dict[str, Any], file: Path) -> bool:
        """Click a button that opens a file picker and answer the picker with ``file``, without showing it."""
        page = self.page
        sessions = page.all_sessions()
        opened: list[tuple[Session, int]] = []
        got = threading.Event()

        def chooser(p: dict, sid: Any) -> None:
            opened.append((Session(page.session.conn, sid), p["backendNodeId"]))
            got.set()
        for s in sessions:
            s.on("Page.fileChooserOpened", chooser)
        try:
            for s in sessions:
                s.send("Page.setInterceptFileChooserDialog", {"enabled": True})
            page.mouse.click(el["cx"], el["cy"])
            if not got.wait(4):
                return False
            owner, node = opened[0]
            owner.send("DOM.setFileInputFiles", {"files": [str(file)], "backendNodeId": node})
            return True
        except CDPError:
            return False
        finally:
            for s in sessions:
                s.off("Page.fileChooserOpened", chooser)
                try:
                    s.send("Page.setInterceptFileChooserDialog", {"enabled": False})
                except CDPError:
                    pass

    def has_drag_targets(self) -> bool:
        """Does the latest page list contain something to drag or drop onto?"""
        return any(e.get("drag") or e.get("drop") for e in self._elements)

    def drag_ref(self, ref: int, to_ref: int) -> str:
        """Press on #ref, move to #to_ref and let go. An HTML5 drag the page starts is carried by drag events, anything
        else by plain mouse events, so both kinds of drag and drop run."""
        a, b = self._el(ref), self._el(to_ref)
        for r, e in ((ref, a), (to_ref, b)):
            if e is None:
                raise BrowserError(f"No element #{r} in the latest page list; refs change after every page change.")
        if ref == to_ref:
            raise BrowserError("drag needs two different elements: the one to pick up and the one to drop it on.")
        m = self.page.mouse
        m.drag_start(a["cx"], a["cy"])                                # a first small move starts the drag
        m.move(b["cx"], b["cy"], steps=18)
        self.page.wait_for_timeout(150)
        m.up()
        self.page.wait_for_timeout(200)
        self._settle()
        return f'dragged #{ref} "{a["text"][:30]}" onto #{to_ref} "{b["text"][:30]}"'

    def find_text(self, text: str, nth: int = 1) -> str:
        """Scroll the nth on-page match of ``text`` into view and say what is around it."""
        nth = max(1, int(nth))
        frames = [self.page.main_frame] + [f for f, *_ in self._child_frames(*self.viewport)]
        counts = [(f, (self._eval_in(f, _FIND_JS, [text, -1]) or {}).get("count", 0)) for f in frames]
        total = sum(c for _, c in counts)
        if total == 0:
            return f'"{text}" is not on this page (only text that can be seen counts; try other words or scroll).'
        if nth > total:
            return f'"{text}" appears {total} time(s); there is no match number {nth}.'
        skip = nth - 1
        for frame, count in counts:
            if skip < count:
                res = self._eval_in(frame, _FIND_JS, [text, skip]) or {}
                self.page.wait_for_timeout(250)
                more = f" Call find again with nth={nth + 1} for the next." if nth < total else ""
                return f'found "{text}" (match {nth} of {total}) and scrolled to it: "…{res.get("snippet", "")}…"{more}'
            skip -= count
        return f'"{text}" could not be scrolled to.'

    def hover_ref(self, ref: int) -> str:
        el = self._el(ref)
        if el is None:
            raise BrowserError(f"No element #{ref} in the latest page list.")
        self.page.mouse.move(el["cx"], el["cy"])
        self.page.wait_for_timeout(300)
        return f'hovered #{ref} "{el["text"][:40]}"'

    def type_text(self, text: str, *, clear: bool = False) -> str:
        page = self.page
        if clear:
            page.keyboard.press("Meta+A" if sys.platform == "darwin" else "Control+A")
            page.keyboard.press("Backspace")
        page.keyboard.type(text)
        return f"typed {len(text)} character(s)"

    def press(self, key: str) -> str:
        try:
            self.page.keyboard.press(normalize_key(key))
        except ValueError as exc:
            raise BrowserError(f"{exc} Use a key name such as Enter, Tab, Escape, ArrowDown or Control+A.") from None
        self._settle()
        return f"pressed {key}"

    def scroll(self, direction: str = "down", amount: int = 600) -> str:
        self.page.mouse.wheel(0, -abs(amount) if direction == "up" else abs(amount))
        self.page.wait_for_timeout(250)
        return f"scrolled {direction} {abs(amount)}px"

    def back(self) -> str:
        went = self.page.go_back()
        self._settle()
        return "went back" if went else "nothing to go back to"

    def wait(self, seconds: float) -> str:
        seconds = max(0.1, min(float(seconds), 15.0))
        self.page.wait_for_timeout(int(seconds * 1000))
        return f"waited {seconds:g}s"

    def bring_to_front(self) -> None:
        try:
            self.page.bring_to_front()
        except CDPError:
            pass

    def save_screenshot(self, path: "str | Path") -> bool:
        """Save the viewport as a JPEG file. False if the page cannot be captured right now
        (closed, or blocked by an open dialog); a missing picture must never stop a run."""
        try:
            Path(path).write_bytes(self.page.screenshot(self.screenshot_quality, timeout=5))
            return True
        except Exception:
            return False

    def screenshot(self) -> str:
        """Base64 JPEG of the viewport."""
        return base64.b64encode(self.page.screenshot(self.screenshot_quality)).decode()

    def _settle(self) -> None:
        """Give a click/navigation a moment to take effect without waiting on slow trackers."""
        page = self.page
        page.wait_for_load(2.5)
        page.wait_for_timeout(350)

    # ── helpers ────────────────────────────────────────────────────────────────────
    @staticmethod
    def domain_of(url: str) -> str:
        return urlparse(url).netloc.removeprefix("www.")
