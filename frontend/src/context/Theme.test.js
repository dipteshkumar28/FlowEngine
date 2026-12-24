import { act, renderHook } from "@testing-library/react";
import { applyTheme, readTheme, useTheme } from "./Theme";

let listener;
let media;
beforeEach(() => {
  localStorage.clear();
  media = {
    matches: false,
    addEventListener: jest.fn((event, callback) => {
      listener = callback;
    }),
    removeEventListener: jest.fn(),
  };
  window.matchMedia = jest.fn(() => media);
});
afterEach(() => {
  document.documentElement.classList.remove("dark");
  document.documentElement.style.colorScheme = "";
});

test("applies the system theme and responds to operating system changes", () => {
  const { unmount } = renderHook(() => useTheme(null));
  expect(document.documentElement).not.toHaveClass("dark");
  media.matches = true;
  act(() => listener());
  expect(document.documentElement).toHaveClass("dark");
  unmount();
  expect(media.removeEventListener).toHaveBeenCalledWith("change", listener);
});

test("persists explicit themes and applies the signed-in account preference", () => {
  const { result, rerender, unmount } = renderHook(
    ({ account }) => useTheme(account),
    {
      initialProps: { account: null },
    },
  );
  act(() => result.current[1]("dark"));
  expect(readTheme()).toBe("dark");
  expect(document.documentElement).toHaveClass("dark");
  rerender({ account: { theme: "system" } });
  expect(document.documentElement).toHaveClass("dark");
  rerender({ account: { theme: "light" } });
  expect(readTheme()).toBe("light");
  expect(document.documentElement).not.toHaveClass("dark");
  unmount();
  const reread = renderHook(() => useTheme(null));
  expect(reread.result.current[0]).toBe("light");
  applyTheme("dark", media);
  expect(document.documentElement.style.colorScheme).toBe("dark");
});
