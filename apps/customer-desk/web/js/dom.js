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
  compare: "M8 4v16M8 4 4.500 8M8 4l3.500 4M16 20V4M16 20l-3.500-4M16 20l3.500-4",
  globe: "M12 3.500a8.500 8.500 0 1 0 0 17 8.500 8.500 0 0 0 0-17zM3.500 12h17M12 3.500c2.500 2.400 3.700 5.200 3.700 8.500s-1.200 6.100-3.700 8.500c-2.500-2.400-3.700-5.200-3.700-8.500s1.200-6.100 3.700-8.500z",
  chart: "M4 20h16M7 20v-7M12 20V5M17 20v-10",
  file: "M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6",
  team: "M12 3.500a2.500 2.500 0 1 0 0 5 2.500 2.500 0 0 0 0-5zM12 8.500V12M5 17v-3h14v3M12 12v5M5 17a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM12 17a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM19 17a2 2 0 1 0 0 4 2 2 0 0 0 0-4z",
  code: "M8.500 7 3.500 12l5 5M15.500 7l5 5-5 5",
  pulse: "M3 12h4l2.500-6 4.500 12 2.500-6H21",
  tag: "M3.500 12.500V4h8.500l8.500 8.500-8 8zM8 8v.1",
  megaphone: "M4 10v4h3l8 4.500v-13L7 10zM18.500 9.500a4 4 0 0 1 0 5M7 14l1.500 5.500",
  map: "M4 6l5.500-2 5 2L20 4v14l-5.500 2-5-2L4 20zM9.500 4v14M14.500 6v14",
  link: "M10 14a4 4 0 0 0 5.700 0l3-3A4 4 0 0 0 13 5.300l-1 1M14 10a4 4 0 0 0-5.700 0l-3 3A4 4 0 0 0 11 18.700l1-1",
  info: "M12 3.500a8.500 8.500 0 1 0 0 17 8.500 8.500 0 0 0 0-17zM12 11v5.500M12 7.700v.1",
  menu: "M4 7h16M4 12h16M4 17h16",
  full: "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM8.500 12.200l2.400 2.400 4.600-5",
  half: "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM12 4v16M14.500 5v14M17 6.500v11",
  ring: "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16z",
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

// The Zaaheen mark: one file for the tab, the header and the sign-in page. The name is always written beside it.
export const brandMark = () => h("img.mark", { src: "favicon.svg", alt: "", width: "28", height: "28" });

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
