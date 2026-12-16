// A small, safe reading of the markdown a model writes in its answers: **bold**, *italic*, `code`, bullet
// and numbered lists, headings (shown as bold lines) and paragraphs. It only splits the text into pieces;
// the pieces are shown as React text, so nothing in an answer ever becomes HTML, a script or a link. Any
// marker that is not closed (a half-streamed "**bol") stays as the characters it is.

export type Inline =
  | { kind: "text"; text: string }
  | { kind: "code"; text: string }
  | { kind: "strong"; children: Inline[] }
  | { kind: "em"; children: Inline[] };

// One line of a paragraph, or one list item, as inline pieces.
export type Line = Inline[];

// `number` is the number the model wrote (null for a bullet), so a nested list of the other kind keeps its marks.
export type ListItem = { depth: number; number: number | null; content: Line[] };

export type Block =
  | { kind: "paragraph"; lines: Line[] }
  | { kind: "heading"; content: Line }
  | { kind: "list"; ordered: boolean; start: number; items: ListItem[] };

const BULLET = /^( *)[-*+][ \t]+(.*)$/;
const NUMBERED = /^( *)(\d{1,9})[.)][ \t]+(.*)$/;
const HEADING = /^ {0,3}#{1,6}[ \t]+(.*?)[ \t#]*$/;
const MAX_DEPTH = 3;

// Where `marker` closes, from `from` on: skips code spans and, for a single "*", any "**".
// The closing marker must follow a non-space character, as in markdown.
function findClose(text: string, from: number, marker: "**" | "*"): number {
  let at = from;
  while (at < text.length) {
    const char = text[at];
    if (char === "`") {
      const end = text.indexOf("`", at + 1);
      if (end !== -1) {
        at = end + 1;
        continue;
      }
    }
    if (marker === "*" && text.startsWith("**", at)) {
      at += 2;
      continue;
    }
    if (text.startsWith(marker, at) && at > from && !/\s/.test(text[at - 1] ?? " ")) return at;
    at += 1;
  }
  return -1;
}

export function parseInline(text: string): Inline[] {
  const out: Inline[] = [];
  let plain = "";
  const flush = (): void => {
    if (plain !== "") out.push({ kind: "text", text: plain });
    plain = "";
  };
  let at = 0;
  while (at < text.length) {
    const char = text[at];
    if (char === "`") {
      const end = text.indexOf("`", at + 1);
      if (end > at + 1) {
        flush();
        out.push({ kind: "code", text: text.slice(at + 1, end) });
        at = end + 1;
        continue;
      }
    }
    if (char === "*") {
      const marker = text.startsWith("**", at) ? "**" : "*";
      const inner = at + marker.length;
      // An opening marker is followed by a non-space character ("2 * 3" stays as it is).
      if (inner < text.length && !/\s/.test(text[inner] ?? " ")) {
        const end = findClose(text, inner, marker);
        if (end !== -1) {
          flush();
          const children = parseInline(text.slice(inner, end));
          out.push(marker === "**" ? { kind: "strong", children } : { kind: "em", children });
          at = end + marker.length;
          continue;
        }
      }
      plain += marker;
      at += marker.length;
      continue;
    }
    plain += char ?? "";
    at += 1;
  }
  flush();
  return out;
}

type ListBlock = Extract<Block, { kind: "list" }>;

export function parseMarkdown(text: string): Block[] {
  const blocks: Block[] = [];
  let paragraph: Line[] | null = null;
  let list: ListBlock | null = null;
  for (const raw of text.replace(/\r\n?/g, "\n").split("\n")) {
    const line = raw.replace(/\t/g, "    ");
    if (line.trim() === "") {
      paragraph = null;
      list = null;
      continue;
    }
    const bullet = BULLET.exec(line);
    const numbered = bullet ? null : NUMBERED.exec(line);
    if (bullet || numbered) {
      const ordered = numbered !== null;
      const indent = (bullet ? bullet[1] : numbered?.[1]) ?? "";
      const body = (bullet ? bullet[2] : numbered?.[3]) ?? "";
      const depth = Math.min(Math.floor(indent.length / 2), MAX_DEPTH);
      // A nested list of the other kind stays in the list it sits in, so the numbering is not broken.
      if (list === null || (list.ordered !== ordered && depth === 0)) {
        list = { kind: "list", ordered, start: numbered ? Number(numbered[2]) : 1, items: [] };
        blocks.push(list);
        paragraph = null;
      }
      list.items.push({ depth, number: numbered ? Number(numbered[2]) : null, content: [parseInline(body)] });
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      paragraph = null;
      list = null;
      blocks.push({ kind: "heading", content: parseInline(heading[1] ?? "") });
      continue;
    }
    if (list !== null) {
      // A line straight under a list item carries on that item.
      list.items[list.items.length - 1]?.content.push(parseInline(line.trim()));
      continue;
    }
    if (paragraph === null) {
      paragraph = [];
      blocks.push({ kind: "paragraph", lines: paragraph });
    }
    paragraph.push(parseInline(line));
  }
  return blocks;
}
