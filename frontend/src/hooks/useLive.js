import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, refreshSession } from "../services/api";

export function liveUrl(path) {
  const address = new URL(api.defaults.baseURL, window.location.origin);
  address.protocol = address.protocol === "https:" ? "wss:" : "ws:";
  address.pathname = address.pathname.replace(/\/$/, "") + "/live" + path;
  address.search = "";
  address.hash = "";
  return address.toString();
}

export function useLive(account, path, queryRoutes) {
  const client = useQueryClient();
  const [connection, setConnection] = useState("connecting");
  const routesKey = queryRoutes.filter(Boolean).join("\n");
  const accountId = account?.id;

  useEffect(() => {
    if (!accountId || !path || typeof WebSocket === "undefined")
      return undefined;
    let active = true;
    let socket;
    let timer;
    let tries = 0;
    let lastId;

    function connect() {
      if (!active) return;
      socket = new WebSocket(liveUrl(path));
      socket.onmessage = (event) => {
        if (!active) return;
        try {
          const message = JSON.parse(event.data);
          if (message.type !== "snapshot" || typeof message.id !== "string")
            return;
          setConnection("live");
          tries = 0;
          if (lastId === message.id) return;
          lastId = message.id;
          for (const route of routesKey.split("\n").filter(Boolean)) {
            client.invalidateQueries({
              queryKey: ["tenant", accountId, route],
              exact: true,
            });
          }
        } catch {
          // Unrecognized frames cannot modify cached execution data.
        }
      };
      socket.onclose = async (event) => {
        if (!active) return;
        setConnection(event.code === 4403 ? "unavailable" : "reconnecting");
        if (event.code === 4403) {
          for (const route of routesKey.split("\n").filter(Boolean)) {
            client.resetQueries({
              queryKey: ["tenant", accountId, route],
              exact: true,
            });
          }
          return;
        }
        if (event.code === 4401) {
          try {
            await refreshSession();
          } catch {
            return;
          }
        }
        if (!active) return;
        lastId = undefined;
        const delay = Math.min(15000, 500 * 2 ** Math.min(tries++, 5));
        timer = setTimeout(connect, delay + Math.random() * 250);
      };
      socket.onerror = () => {
        if (active) setConnection("reconnecting");
      };
    }

    connect();
    return () => {
      active = false;
      clearTimeout(timer);
      socket?.close();
    };
  }, [accountId, client, path, routesKey]);

  return path ? connection : "idle";
}
