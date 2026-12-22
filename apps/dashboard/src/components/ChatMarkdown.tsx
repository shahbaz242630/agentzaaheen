import { Fragment, type ReactNode } from "react";

import { type Inline, type Line, parseMarkdown } from "../chatMarkdown";

// A model's words (the chat, agents' answers, chain results, agents' messages) with its simple markdown shown as formatting (bold, italic, code, lists). Every piece is
// React text: nothing from the answer becomes HTML or a link. The person's own messages never come here.

const DEPTH_INDENT = ["", "ml-4", "ml-8", "ml-12"] as const;

function renderInline(pieces: Inline[]): ReactNode[] {
  return pieces.map((piece, index) => {
    const key = String(index);
    switch (piece.kind) {
      case "text":
        return <Fragment key={key}>{piece.text}</Fragment>;
      case "code":
        return (
          <code key={key} className="rounded border border-line bg-well px-1 py-px font-mono text-[12.5px]">
            {piece.text}
          </code>
        );
      case "strong":
        return (
          <strong key={key} className="font-semibold">
            {renderInline(piece.children)}
          </strong>
        );
      case "em":
        return <em key={key}>{renderInline(piece.children)}</em>;
    }
  });
}

function renderLines(lines: Line[]): ReactNode[] {
  return lines.map((line, index) => (
    <Fragment key={String(index)}>
      {index > 0 && <br />}
      {renderInline(line)}
    </Fragment>
  ));
}

export function ChatMarkdown({ text }: { text: string }) {
  const blocks = parseMarkdown(text);
  return (
    <div className="flex flex-col gap-2 whitespace-normal">
      {blocks.map((block, index) => {
        const key = String(index);
        if (block.kind === "paragraph") {
          return (
            <p key={key} className="whitespace-pre-wrap">
              {renderLines(block.lines)}
            </p>
          );
        }
        if (block.kind === "heading") {
          return (
            <p key={key} className="font-semibold">
              {renderInline(block.content)}
            </p>
          );
        }
        const items = block.items.map((item, itemIndex) => {
          const indent = DEPTH_INDENT[item.depth] ?? "";
          if (block.ordered) {
            // Each numbered item carries its own number; a nested bullet inside shows a dot instead.
            return item.number === null ? (
              <li key={String(itemIndex)} className={`list-disc pl-0.5 ${indent}`}>
                {renderLines(item.content)}
              </li>
            ) : (
              <li key={String(itemIndex)} value={item.number} className={`pl-0.5 ${indent}`}>
                {renderLines(item.content)}
              </li>
            );
          }
          // A numbered item nested in a bullet list shows its number as text.
          return (
            <li key={String(itemIndex)} className={`pl-0.5 ${indent} ${item.number === null ? "" : "list-none"}`}>
              {item.number !== null && `${String(item.number)}. `}
              {renderLines(item.content)}
            </li>
          );
        });
        return block.ordered ? (
          <ol key={key} start={block.start} className="list-decimal space-y-1 pl-5">
            {items}
          </ol>
        ) : (
          <ul key={key} className="list-disc space-y-1 pl-5">
            {items}
          </ul>
        );
      })}
    </div>
  );
}
