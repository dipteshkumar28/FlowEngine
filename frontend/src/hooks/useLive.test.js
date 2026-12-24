import { act, renderHook } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useLive } from "./useLive";

test("deduplicates snapshots, resynchronizes on reconnect, and clears the socket on unmount", () => {
  const original = window.WebSocket;
  const sockets = [];
  jest.useFakeTimers();
  window.WebSocket = class FakeSocket {
    constructor(url) {
      this.url = url;
      this.close = jest.fn();
      sockets.push(this);
    }
  };
  const client = new QueryClient();
  const invalidate = jest
    .spyOn(client, "invalidateQueries")
    .mockResolvedValue();
  const wrapper = ({ children }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  try {
    const { result, unmount } = renderHook(
      () => useLive({ id: "actor" }, "/inbox", ["/notifications"]),
      { wrapper },
    );
    const frame = {
      data: JSON.stringify({ type: "snapshot", id: "revision-1" }),
    };
    expect(sockets[0].url).toMatch(/^ws:\/\/.*\/api\/v1\/live\/inbox$/);
    act(() => {
      sockets[0].onmessage(frame);
      sockets[0].onmessage(frame);
    });
    expect(result.current).toBe("live");
    expect(invalidate).toHaveBeenCalledTimes(1);
    act(() => {
      sockets[0].onclose({ code: 1013 });
      jest.advanceTimersByTime(1000);
    });
    expect(sockets).toHaveLength(2);
    act(() => sockets[1].onmessage(frame));
    expect(invalidate).toHaveBeenCalledTimes(2);
    unmount();
    expect(sockets[1].close).toHaveBeenCalledTimes(1);
  } finally {
    window.WebSocket = original;
    jest.useRealTimers();
  }
});
