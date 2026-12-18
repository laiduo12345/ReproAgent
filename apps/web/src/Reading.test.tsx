// @vitest-environment jsdom
import { afterEach, expect, it } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MarkdownMessage } from "./MarkdownMessage";
import { Transcript } from "./Transcript";

afterEach(cleanup);

it("renders incomplete fences, GFM and inert untrusted markup", () => {
  const {container, rerender} = render(<MarkdownMessage streaming text={"\u0060\u0060\u0060python\nprint(1)"} />);
  expect(container.querySelector("pre code")?.textContent).toContain("print(1)");
  rerender(<MarkdownMessage text={"| a | b |\n|---|---|\n|1|2|\n\n[x](javascript:alert(1))\n\n<script>alert(1)</script>"} />);
  expect(screen.getByRole("table")).toBeTruthy();
  expect(container.querySelector("script,a")).toBeNull();
});

it("keeps reading position across messages until the reader asks to follow", () => {
  const page = (n: number) => <Transcript><p>{n}</p></Transcript>;
  const {container, rerender} = render(page(1));
  const panel = container.querySelector("[data-transcript]")!;
  Object.defineProperties(panel, {scrollHeight:{value:1000}, clientHeight:{value:250}});
  panel.scrollTop = 200;
  fireEvent.scroll(panel);
  rerender(page(2));
  expect(panel.scrollTop).toBe(200);
  fireEvent.click(screen.getByRole("button", {name:"回到底部"}));
  expect(panel.scrollTop).toBe(1000);
});
