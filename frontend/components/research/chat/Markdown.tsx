"use client";

/** An answer's Markdown, drawn with React elements only (lib/markdown):
 *  headings, paragraphs, lists, tables (figures right-aligned in tabular
 *  numerals) and inline `[n]` reference marks -- a mark is drawn only for a
 *  number in `known`, i.e. a verified, cited Claim. Given the Claims by
 *  number, a mark that follows its Claim's printed figure is handed that
 *  figure, so the two can be drawn as one citation chip. */

import { Fragment, type ReactNode, useMemo } from "react";

import { type FigureClaim, segmentAnswer } from "@/lib/claims";
import { type Block, isFigure, parseInline, parseMarkdown } from "@/lib/markdown";
import { cn } from "@/components/ui";

const NO_MARKS: ReadonlySet<number> = new Set();

const ALIGN = { left: "text-left", right: "text-right", center: "text-center" } as const;

export function Markdown({
  text,
  known,
  claims,
  renderMark,
}: {
  text: string;
  /** The Claim numbers that may be drawn as reference marks. */
  known: ReadonlySet<number>;
  /** The verified Claims by number, to find the figure a mark follows. */
  claims?: ReadonlyMap<number, FigureClaim>;
  renderMark?: (n: number, key: string, figure?: string) => ReactNode;
}) {
  const blocks = useMemo(() => parseMarkdown(text), [text]);
  const inline = (value: string, key: string) => (
    <Inline text={value} known={known} claims={claims} renderMark={renderMark} prefix={key} />
  );
  return (
    <div className="flex flex-col gap-3 text-base leading-relaxed text-fg">
      {blocks.map((b, i) => (
        <BlockView key={i} block={b} inline={(t, k) => inline(t, `${i}-${k}`)} />
      ))}
    </div>
  );
}

function BlockView({ block, inline }: { block: Block; inline: (text: string, key: string) => ReactNode }) {
  switch (block.kind) {
    case "heading": {
      const Tag = `h${block.level + 2}` as "h3" | "h4" | "h5";
      return <Tag className="mt-1 text-base font-semibold text-fg">{inline(block.text, "h")}</Tag>;
    }
    case "paragraph":
      return <p>{inline(block.text, "p")}</p>;
    case "list": {
      const Tag = block.ordered ? "ol" : "ul";
      return (
        <Tag className={cn("flex flex-col gap-1 pl-5", block.ordered ? "list-decimal" : "list-disc")}>
          {block.items.map((item, i) => (
            <li key={i}>{inline(item, `li${i}`)}</li>
          ))}
        </Tag>
      );
    }
    case "table":
      return (
        <div className="overflow-x-auto rounded-md border border-line">
          <table className="w-full border-collapse text-sm">
            <thead>
              <tr>
                {block.header.map((h, c) => (
                  <th
                    key={c}
                    scope="col"
                    className={cn("bg-surface-2 px-3 py-2 font-medium text-fg-muted", ALIGN[block.align[c] ?? "left"])}
                  >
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
                        className={cn(
                          "border-t border-line px-3 py-2",
                          figure && "tabular",
                          ALIGN[block.align[c] ?? (figure ? "right" : "left")],
                        )}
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
  claims,
  renderMark,
  prefix,
}: {
  text: string;
  known: ReadonlySet<number>;
  claims?: ReadonlyMap<number, FigureClaim>;
  renderMark?: (n: number, key: string, figure?: string) => ReactNode;
  prefix: string;
}) {
  const lines = text.split("\n");
  return (
    <>
      {lines.map((line, l) => (
        <Fragment key={l}>
          {l > 0 ? <br /> : null}
          {segmentAnswer(line, renderMark ? known : NO_MARKS, claims).map((seg, s) =>
            "mark" in seg ? (
              <Fragment key={s}>{renderMark?.(seg.mark, `${prefix}-${l}-${s}`, seg.figure)}</Fragment>
            ) : (
              parseInline(seg.text).map((t, k) => {
                const key = `${s}-${k}`;
                if (t.kind === "strong") return <strong key={key} className="font-semibold">{t.text}</strong>;
                if (t.kind === "em") return <em key={key}>{t.text}</em>;
                if (t.kind === "code") {
                  return (
                    <code key={key} className="rounded-sm bg-surface-2 px-1 font-mono text-sm">
                      {t.text}
                    </code>
                  );
                }
                return <Fragment key={key}>{t.text}</Fragment>;
              })
            ),
          )}
        </Fragment>
      ))}
    </>
  );
}
