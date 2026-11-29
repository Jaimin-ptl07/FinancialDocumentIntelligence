import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";

import { renderWithQuery as render } from "@/test/render";

import { Composer } from "./Composer";

function Harness(props: { running?: boolean; onSend?: (t: string) => void; onStop?: () => void; initial?: string }) {
  const [value, setValue] = useState(props.initial ?? "");
  return (
    <Composer
      value={value}
      onChange={setValue}
      onSend={props.onSend ?? (() => {})}
      onStop={props.onStop}
      running={props.running ?? false}
      scope={[]}
      onScopeChange={() => {}}
    />
  );
}

describe("Composer", () => {
  it("sends on Enter, trimmed", async () => {
    const onSend = vi.fn();
    render(<Harness onSend={onSend} />);
    await userEvent.type(screen.getByLabelText("Your question"), "  What was revenue?  {Enter}");
    expect(onSend).toHaveBeenCalledWith("What was revenue?");
  });

  it("adds a new line on Shift+Enter instead of sending", async () => {
    const onSend = vi.fn();
    render(<Harness onSend={onSend} />);
    const box = screen.getByLabelText("Your question");
    await userEvent.type(box, "Line one{Shift>}{Enter}{/Shift}Line two");
    expect(onSend).not.toHaveBeenCalled();
    expect(box).toHaveValue("Line one\nLine two");
  });

  it("never sends while an IME is composing", () => {
    const onSend = vi.fn();
    render(<Harness onSend={onSend} initial="收入" />);
    fireEvent.keyDown(screen.getByLabelText("Your question"), { key: "Enter", isComposing: true });
    expect(onSend).not.toHaveBeenCalled();
  });

  it("will not send an empty question", async () => {
    const onSend = vi.fn();
    render(<Harness onSend={onSend} />);
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Your question"), "   {Enter}");
    expect(onSend).not.toHaveBeenCalled();
  });

  it("offers Stop instead of Send while a run is answering, and does not send", async () => {
    const onSend = vi.fn();
    const onStop = vi.fn();
    render(<Harness running onSend={onSend} onStop={onStop} initial="Next question" />);
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull();
    await userEvent.type(screen.getByLabelText("Your question"), "{Enter}");
    expect(onSend).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: /Stop/ }));
    expect(onStop).toHaveBeenCalled();
  });
});
