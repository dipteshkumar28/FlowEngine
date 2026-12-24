import { render, screen } from "@testing-library/react";
import Avatar, { defaultAvatar } from "./Avatar";

test("uses the first initial with a stable color for any account", () => {
  const account = { id: "abc", name: "  Ada Lovelace", google_linked: true };
  render(<Avatar account={account} />);
  expect(screen.getByText("A")).toBeInTheDocument();
  expect(defaultAvatar(account.name, account.id).color).toBe(
    defaultAvatar("Alice", account.id).color,
  );
  expect(defaultAvatar("Émile", "owner").initial).toBe("É");
});

jest.mock("../services/api", () => ({ getPrivate: jest.fn() }));
