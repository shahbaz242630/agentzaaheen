import { describe, expect, it } from "vitest";

import { parseInline, parseMarkdown } from "./chatMarkdown";

const text = (value: string) => ({ kind: "text", text: value });

describe("parseInline", () => {
  it("reads bold, italic and code", () => {
    expect(parseInline("a **b** *c* `d`")).toEqual([
      text("a "),
      { kind: "strong", children: [text("b")] },
      text(" "),
      { kind: "em", children: [text("c")] },
      text(" "),
      { kind: "code", text: "d" },
    ]);
  });

  it("reads italic inside bold and bold inside italic", () => {
    expect(parseInline("**a *b* c**")).toEqual([
      { kind: "strong", children: [text("a "), { kind: "em", children: [text("b")] }, text(" c")] },
    ]);
    expect(parseInline("*a **b** c*")).toEqual([
      { kind: "em", children: [text("a "), { kind: "strong", children: [text("b")] }, text(" c")] },
    ]);
  });

  it("keeps markers that are not closed as they are, as while an answer is still streaming", () => {
    expect(parseInline("This is **bol")).toEqual([text("This is **bol")]);
    expect(parseInline("an *ital")).toEqual([text("an *ital")]);
    expect(parseInline("run `npm")).toEqual([text("run `npm")]);
    expect(parseInline("**")).toEqual([text("**")]);
    expect(parseInline("*")).toEqual([text("*")]);
    expect(parseInline("ends with **a** and **")).toEqual([
      text("ends with "),
      { kind: "strong", children: [text("a")] },
      text(" and **"),
    ]);
  });

  it("leaves stars around spaces alone", () => {
    expect(parseInline("2 * 3 * 4")).toEqual([text("2 * 3 * 4")]);
    expect(parseInline("** not bold **")).toEqual([text("** not bold **")]);
  });

  it("keeps markdown inside code as code", () => {
    expect(parseInline("`**not bold**`")).toEqual([{ kind: "code", text: "**not bold**" }]);
    expect(parseInline("**a `**` b**")).toEqual([
      { kind: "strong", children: [text("a "), { kind: "code", text: "**" }, text(" b")] },
    ]);
  });

  it("keeps HTML-looking text as text", () => {
    expect(parseInline("<b>x</b> <script>alert(1)</script>")).toEqual([
      text("<b>x</b> <script>alert(1)</script>"),
    ]);
    expect(parseInline("**<img src=x onerror=alert(1)>**")).toEqual([
      { kind: "strong", children: [text("<img src=x onerror=alert(1)>")] },
    ]);
  });

  it("leaves links as plain text", () => {
    expect(parseInline("[site](https://example.com)")).toEqual([text("[site](https://example.com)")]);
  });
});

describe("parseMarkdown", () => {
  it("splits paragraphs on blank lines and keeps line breaks inside one", () => {
    expect(parseMarkdown("one\ntwo\n\nthree")).toEqual([
      { kind: "paragraph", lines: [[text("one")], [text("two")]] },
      { kind: "paragraph", lines: [[text("three")]] },
    ]);
  });

  it("reads bullet lists written with -, * or +", () => {
    expect(parseMarkdown("Intro:\n- a\n* **b**\n+ c")).toEqual([
      { kind: "paragraph", lines: [[text("Intro:")]] },
      {
        kind: "list",
        ordered: false,
        start: 1,
        items: [
          { depth: 0, number: null, content: [[text("a")]] },
          { depth: 0, number: null, content: [[{ kind: "strong", children: [text("b")] }]] },
          { depth: 0, number: null, content: [[text("c")]] },
        ],
      },
    ]);
  });

  it("reads numbered lists from the number they start at", () => {
    expect(parseMarkdown("3. c\n4) d")).toEqual([
      {
        kind: "list",
        ordered: true,
        start: 3,
        items: [
          { depth: 0, number: 3, content: [[text("c")]] },
          { depth: 0, number: 4, content: [[text("d")]] },
        ],
      },
    ]);
  });

  it("keeps nested items in their list, indented, and carries a following line on the item", () => {
    const [list] = parseMarkdown("1. first\n   - detail\n   more\n2. second");
    expect(list).toEqual({
      kind: "list",
      ordered: true,
      start: 1,
      items: [
        { depth: 0, number: 1, content: [[text("first")]] },
        { depth: 1, number: null, content: [[text("detail")], [text("more")]] },
        { depth: 0, number: 2, content: [[text("second")]] },
      ],
    });
  });

  it("shows headings as their own line", () => {
    expect(parseMarkdown("### Summary ##\ntext")).toEqual([
      { kind: "heading", content: [text("Summary")] },
      { kind: "paragraph", lines: [[text("text")]] },
    ]);
  });

  it("does not take a star inside a sentence for a list", () => {
    expect(parseMarkdown("*really* good")).toEqual([
      { kind: "paragraph", lines: [[{ kind: "em", children: [text("really")] }, text(" good")]] },
    ]);
  });

  it("copes with a half-written answer at every length", () => {
    const answer = "Here:\n\n1. **Revenue** is *up* by `3%`\n2. - nested\n\nDone **now**.";
    for (let end = 0; end <= answer.length; end += 1) {
      expect(() => parseMarkdown(answer.slice(0, end))).not.toThrow();
    }
  });
});
