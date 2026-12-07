"""Unit tests for Visual Selector multi-selection and deselection controls."""

from pathlib import Path
import shutil
import subprocess

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGINS_JS = REPO_ROOT / "changedetectionio" / "static" / "js" / "plugins.js"
VISUAL_SELECTOR_JS = REPO_ROOT / "changedetectionio" / "static" / "js" / "visual-selector.js"
EDIT_TEMPLATE = REPO_ROOT / "changedetectionio" / "blueprint" / "ui" / "templates" / "edit.html"


HARNESS_JS = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const pluginsPath = process.argv[1];
const visualSelectorPath = process.argv[2];

let drawnRects = [];

function makeElem(initialVal = "") {
  const handlers = {};
  let val = initialVal;
  const attrs = {};
  const domNode = {
    naturalWidth: 1000,
    naturalHeight: 800,
    width: 1000,
    height: 800,
    textContent: "",
    innerHTML: "",
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 1000, height: 800 }),
    getContext: () => ({
      clearRect() {},
      strokeRect(...args) { drawnRects.push(args); },
      fillRect() {},
    }),
  };
  const elem = {
    0: domNode,
    length: 1,
    val(v) { if (arguments.length === 0) return val; val = v; return elem; },
    attr(k, v) {
      if (typeof k === "object") { Object.assign(attrs, k); return elem; }
      if (v === undefined) return attrs[k];
      attrs[k] = v;
      return elem;
    },
    css() { return elem; },
    show() { return elem; },
    hide() { return elem; },
    fadeOut() { return elem; },
    html(h) { if (h !== undefined) domNode.innerHTML = h; return elem; },
    is() { return false; },
    offset() { return { left: 0, top: 0 }; },
    on(evts, fn) { evts.split(" ").forEach(e => { (handlers[e] = handlers[e] || []).push(fn); }); return elem; },
    bind(evts, fn) { return elem.on(evts, fn); },
    off(evts) { evts.split(" ").forEach(e => { handlers[e] = []; }); return elem; },
    unbind(evts) { return elem.off(evts); },
    click(fn) { return elem.on("click", fn); },
    ready() { return elem; },
    trigger(evt, eObj) {
      (handlers[evt] || []).forEach(fn => fn(eObj));
      return elem;
    },
  };
  return elem;
}

const docElem = makeElem();
const winElem = makeElem();
const dummyElem = makeElem();

function $(arg) {
  if (arg === document) return docElem;
  if (arg === window) return winElem;
  return dummyElem;
}
$.fn = {};

const document = {
  documentElement: { style: { setProperty() {} } },
  body: {},
};
const window = {
  location: { hash: "" },
};

const ctx = {
  window,
  document,
  $,
  jQuery: $,
  console,
  setTimeout: (fn) => fn(),
  clearTimeout() {},
  i18nT: (_k, d) => d,
  alert() {},
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(pluginsPath, "utf8"), ctx);
vm.runInContext(fs.readFileSync(visualSelectorPath, "utf8"), ctx);

const $canvas = makeElem();
const $includeFilters = makeElem("#custom-css-filter");
const $bg = makeElem();
const $xpath = makeElem();
const $wrapper = makeElem();
const $clear = makeElem();

const vs = window.initVisualSelector({
  $canvas,
  $includeFilters,
  $background: $bg,
  $xpathDisplay: $xpath,
  $wrapper,
  $clearButton: $clear,
  enableSelection: true,
});

const xpathData = {
  browser_width: 1000,
  size_pos: [
    { xpath: "//div[1]", left: 10, top: 10, width: 100, height: 50 },
    { xpath: "//div[2]", left: 200, top: 10, width: 100, height: 50 },
    { xpath: "//div[3]", left: 400, top: 10, width: 100, height: 50 },
  ],
};

vs.load({ screenshotSrc: "data:image/png;base64,AAAA", xpathData });
$bg.trigger("load");

// Initial load must preserve existing non-matching manual filters.
assert.strictEqual($includeFilters.val(), "#custom-css-filter");

function hoverAt(x, y) {
  $canvas.trigger("mousemove", { offsetX: x, offsetY: y, target: $canvas[0] });
}
function clickCanvas(opts = {}) {
  drawnRects = [];
  $canvas.trigger("mousedown", { button: 0, ctrlKey: false, metaKey: false, shiftKey: false, ...opts });
}

// Click before hovering should not crash or overwrite filters.
clickCanvas();
assert.strictEqual($includeFilters.val(), "#custom-css-filter");

// Plain click selects only the clicked element.
hoverAt(50, 30);
clickCanvas();
assert.strictEqual($includeFilters.val(), "//div[1]");
assert.strictEqual(drawnRects.length, 1);

// Ctrl+Click adds to selection.
hoverAt(250, 30);
clickCanvas({ ctrlKey: true });
assert.strictEqual($includeFilters.val(), "//div[1]\n//div[2]");
assert.strictEqual(drawnRects.length, 2);

// Cmd+Click (metaKey) adds to selection.
hoverAt(450, 30);
clickCanvas({ metaKey: true });
assert.strictEqual($includeFilters.val(), "//div[1]\n//div[2]\n//div[3]");
assert.strictEqual(drawnRects.length, 3);

// Non-primary mouse button (right-click) does not alter selection.
clickCanvas({ button: 2 });
assert.strictEqual($includeFilters.val(), "//div[1]\n//div[2]\n//div[3]");

// Ctrl+Click on an already-selected element removes it from selection.
hoverAt(250, 30);
clickCanvas({ ctrlKey: true });
assert.strictEqual($includeFilters.val(), "//div[1]\n//div[3]");
assert.strictEqual(drawnRects.length, 2);

// Shift+Click also toggles for backwards compatibility.
hoverAt(450, 30);
clickCanvas({ shiftKey: true });
assert.strictEqual($includeFilters.val(), "//div[1]");
assert.strictEqual(drawnRects.length, 1);

// Ctrl+Click on the last selected element clears the filter input as well.
hoverAt(50, 30);
clickCanvas({ ctrlKey: true });
assert.strictEqual($includeFilters.val(), "");
assert.strictEqual(drawnRects.length, 0);

// Plain click replaces any existing multi-selection with a single item.
hoverAt(50, 30);
clickCanvas({ ctrlKey: true });
hoverAt(450, 30);
clickCanvas({ ctrlKey: true });
assert.strictEqual($includeFilters.val(), "//div[1]\n//div[3]");
hoverAt(250, 30);
clickCanvas();
assert.strictEqual($includeFilters.val(), "//div[2]");
assert.strictEqual(drawnRects.length, 1);
"""


def test_visual_selector_ctrl_click_toggle_and_deselect():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed in this test environment")

    result = subprocess.run(
        [node, "-e", HARNESS_JS, str(PLUGINS_JS), str(VISUAL_SELECTOR_JS)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"Node harness failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"


def test_edit_template_documents_ctrl_click_toggle():
    html = EDIT_TEMPLATE.read_text(encoding="utf-8")
    assert "Ctrl+Click" in html
    assert "add or remove items from the selection" in html
