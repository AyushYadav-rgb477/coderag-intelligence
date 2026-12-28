import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { App } from "./App";

describe("App", () => {
  it("names the product in the main heading", () => {
    render(<App />);

    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("CodeRAG Intelligence");
  });

  it("says that indexing and chat are not available yet", () => {
    render(<App />);

    expect(screen.getByText(/indexing and chat are not available yet/i)).toBeVisible();
  });

  it("links to the project repository", () => {
    render(<App />);

    expect(screen.getByRole("link", { name: /github/i })).toHaveAttribute(
      "href",
      "https://github.com/AyushYadav-rgb477/coderag-intelligence",
    );
  });
});
