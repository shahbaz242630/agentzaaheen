// The page's whole "framework": build elements, then change the live page to match them.
// Text only ever becomes a text node, so an email holding HTML shows as the characters it is made of.

const SVG = "http://www.w3.org/2000/svg";

// h("button.btn.primary", { act: "run", id: "e1" }, "Run") . `act` and `id` become data attributes,
// read by the one click listener in main.js. `off` greys a control without dropping keyboard focus.
export function h(spec, attrs, ...children) {
  const [tag, ...classes] = spec.split(".");
  const node = document.createElement(tag);
  if (classes.length) node.className = classes.join(" ");
  for (const [name, value] of Object.entries(attrs ?? {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name === "act" || name === "id" || name === "key") node.dataset[name] = value;
    else if (name === "domId") node.id = value;
    else if (name === "off") node.setAttribute("aria-disabled", "true");
    else if (name === "value") node.value = value;
    else if (name === "class") node.classList.add(...value.split(" ").filter(Boolean));
    else if (/^on|^style$|^srcdoc$/i.test(name)) throw new Error(`not allowed: ${name}`);
    else node.setAttribute(name, value === true ? "" : String(value));
  }
  add(node, children);
  return node;
}

function add(node, children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false || child === "") continue;
    if (Array.isArray(child)) add(node, child);
    else node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
}

// One stroke, one weight. Each entry is a path on a 24 grid.
const ICONS = {
  read: "M3 6h18v12H3zM3 7l9 7 9-7",
  sort: "M4 6h16M7 12h10M10 18h4",
  lookup: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM16 16l4.5 4.5",
  decide: "M12 3v6M12 9 5 15v6M12 9l7 6v6",
  draft: "M4 20h4L19.5 8.5l-4-4L4 16zM13.5 6.5l4 4",
  check: "M12 3 5 6v5c0 4.6 2.9 8.2 7 10 4.1-1.8 7-5.4 7-10V6zM9 12l2.2 2.2L15.2 10",
  wait: "M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17zM12 7.5V12l3 2",
  approve: "M4.5 12.5l5 5 10-11",
  act: "M4 8l8-4.5L20 8v8l-8 4.5L4 16zM4 8l8 4.5L20 8M12 12.5v8",
  send: "M21 3 3 10.5l7 3.500 3.500 7zM21 3 10 14",
  stop: "M8.300 3h7.400L21 8.300v7.400L15.700 21H8.300L3 15.700V8.300zM12 7.500v5.500M12 16.400v.1",
  warn: "M12 4 2.800 20h18.400zM12 10v4.500M12 17.200v.1",
  minus: "M6 12h12",
  dot: "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z",
  play: "M7 4.500v15l12-7.500z",
  back: "M19 12H5M11 6l-6 6 6 6",
  next: "M5 12h14M13 6l6 6-6 6",
  down: "M6 9l6 6 6-6",
  person: "M12 4a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM4.500 20.500c.8-3.900 3.700-6 7.500-6s6.700 2.100 7.500 6",
  learn: "M12 3.500a6 6 0 0 0-3.500 10.900V17h7v-2.600A6 6 0 0 0 12 3.500zM9.500 20.500h5",
  sun: "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM12 2.500v2M12 19.500v2M2.500 12h2M19.500 12h2M5.300 5.300l1.400 1.400M17.300 17.300l1.400 1.400M5.300 18.700l1.400-1.400M17.300 6.700l1.400-1.400",
  moon: "M20 14.500A8.500 8.500 0 1 1 9.500 4a6.800 6.800 0 0 0 10.500 10.500z",
  again: "M4.500 12a7.500 7.500 0 1 0 2.400-5.500L4 9M4 4v5h5",
};

export function icon(name) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(SVG, "path");
  path.setAttribute("d", ICONS[name] ?? ICONS.dot);
  svg.append(path);
  return svg;
}

export function brandMark() {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 28 28");
  svg.setAttribute("class", "mark");
  svg.setAttribute("aria-hidden", "true");
  const parts = [
    ["rect", { x: 0.5, y: 0.5, width: 27, height: 27, rx: 7, class: "mark-ground" }],
    ["path", { d: "M5 14c2.6-4.2 5.6-6.2 9-6.2s6.4 2 9 6.2c-2.6 4.2-5.6 6.2-9 6.2S7.6 18.2 5 14z", class: "mark-eye" }],
    ["circle", { cx: 14, cy: 14, r: 2.6, class: "mark-pupil" }],
  ];
  for (const [tag, attrs] of parts) {
    const part = document.createElementNS(SVG, tag);
    for (const [name, value] of Object.entries(attrs)) part.setAttribute(name, value);
    svg.append(part);
  }
  return svg;
}

const keyOf = (node) => (node.nodeType === 1 ? node.getAttribute("data-key") : null);
const sameKind = (a, b) => a.nodeType === b.nodeType && a.nodeName === b.nodeName && keyOf(a) === keyOf(b);

// Makes `old` match `fresh` while keeping every element that is still there, so focus, the text
// cursor, scrolling and half-typed words live through a refresh.
export function morph(old, fresh) {
  if (old.nodeType === 3) {
    if (old.data !== fresh.data) old.data = fresh.data;
    return;
  }
  for (const { name } of [...old.attributes]) if (!fresh.hasAttribute(name)) old.removeAttribute(name);
  for (const { name, value } of fresh.attributes) if (old.getAttribute(name) !== value) old.setAttribute(name, value);
  if (old.nodeName === "TEXTAREA" || old.nodeName === "INPUT") {
    if (old.value !== fresh.value) old.value = fresh.value;
    return;
  }
  const keyed = new Map();
  for (const child of old.childNodes) if (keyOf(child)) keyed.set(keyOf(child), child);
  let cursor = old.firstChild;
  for (const child of [...fresh.childNodes]) {
    const key = keyOf(child);
    const found = key ? keyed.get(key) : cursor;
    if (!found || !sameKind(found, child)) {
      old.insertBefore(child, cursor);
      continue;
    }
    if (found === cursor) cursor = cursor.nextSibling;
    else old.insertBefore(found, cursor);
    morph(found, child);
  }
  while (cursor) {
    const gone = cursor;
    cursor = cursor.nextSibling;
    gone.remove();
  }
}
