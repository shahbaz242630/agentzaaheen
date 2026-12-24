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
  up: "M12 19V5M6 11l6-6 6 6",
  menu: "M4 7h16M4 12h16M4 17h16",
  full: "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM8.500 12.200l2.400 2.400 4.600-5",
  half: "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM12 4v16M14.500 5v14M17 6.500v11",
  ring: "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16z",
};

export function icon(name) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(SVG, "path");
  path.setAttribute("d", ICONS[name] ?? ICONS.ring);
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
