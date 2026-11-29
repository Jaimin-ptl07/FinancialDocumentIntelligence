"use client";

/** An answer's Markdown, drawn with React elements only (lib/markdown):
 *  headings, paragraphs, lists, ledger-style tables (figures right-aligned in
 *  the data face) and inline `[n]` reference marks -- a mark is drawn only
 *  for a number in `known`, i.e. a verified, cited Claim. */

import { Fragment, type ReactNode, useMemo } from "react";

import { segmentAnswer } from "@/lib/claims";
import { type Block, isFigure, parseInline, parseMarkdown } from "@/lib/markdown";

export function Markdown({
  text,
  known,
  renderMark,
}: {
  text: string;
  /** The Claim numbers that may be drawn as reference marks. */
  known: ReadonlySet<number>;
  renderMark?: (n: number, key: string) => ReactNode;
}) {
  const blocks = useMemo(() => parseMarkdown(text), [text]);
  const inline = (value: string, key: string) => <Inline text={value} known={known} renderMark={renderMark} prefix={key} />;
  return (
    <div className="chat-md">
      {blocks.map((b, i) => (
        <BlockView key={i} block={b} inline={(t, k) => inline(t, `${i}-${k}`)} />
      ))}
    </div>
  );
}

function BlockView({ block, inline }: { block: Block; inline: (text: string, key: string) => ReactNode }) {
  switch (block.kind) {
    case "heading": {
      const Tag = (`h${block.level + 2}` as "h3" | "h4" | "h5");
      return <Tag className="chat-md-heading">{inline(block.text, "h")}</Tag>;
    }
    case "paragraph":
      return <p>{inline(block.text, "p")}</p>;
    case "list": {
      const Tag = block.ordered ? "ol" : "ul";
      return (
        <Tag className={block.ordered ? "chat-md-ol" : "chat-md-ul"}>
          {block.items.map((item, i) => (
            <li key={i}>{inline(item, `li${i}`)}</li>
          ))}
        </Tag>
      );
    }
    case "table":
      return (
        <div className="chat-md-table">
          <table>
            <thead>
              <tr>
                {block.header.map((h, c) => (
                  <th key={c} scope="col" style={{ textAlign: block.align[c] ?? "left" }}>
                    {inline(h, `th${c}`)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, r) => (
                <tr key={r}>
                  {row.map((cell, c) => {
                    const figure = isFigure(cell.replace(/\[\d+(?:\s*,\s*\d+)*\]/g, ""));
                    return (
                      <td
                        key={c}
                        className={figure ? "data" : undefined}
                        style={{ textAlign: block.align[c] ?? (figure ? "right" : "left") }}
                      >
                        {inline(cell, `td${r}-${c}`)}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
  }
}

function Inline({
  text,
  known,
  renderMark,
  prefix,
}: {
  text: string;
  known: ReadonlySet<number>;
  renderMark?: (n: number, key: string) => ReactNode;
  prefix: string;
}) {
  const lines = text.split("\n");
  return (
    <>
      {lines.map((line, l) => (
        <Fragment key={l}>
          {l > 0 ? <br /> : null}
          {segmentAnswer(line, renderMark ? known : new Set()).map((seg, s) =>
            "mark" in seg ? (
              <Fragment key={s}>{renderMark?.(seg.mark, `${prefix}-${l}-${s}`)}</Fragment>
            ) : (
              parseInline(seg.text).map((t, k) => {
                const key = `${s}-${k}`;
                if (t.kind === "strong") return <strong key={key}>{t.text}</strong>;
                if (t.kind === "em") return <em key={key}>{t.text}</em>;
                if (t.kind === "code") return <code key={key} className="data">{t.text}</code>;
                return <Fragment key={key}>{t.text}</Fragment>;
              })
            ),
          )}
        </Fragment>
      ))}
    </>
  );
}
