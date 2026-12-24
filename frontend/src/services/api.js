import axios from "axios";

export const api = axios.create({
  baseURL: process.env.REACT_APP_API_URL || "http://localhost:8100/api/v1",
  withCredentials: true,
  timeout: 15000,
});

let csrfRequest;
let refreshing;

export function authConfig() {
  if (!csrfRequest) {
    csrfRequest = api
      .get("/auth/csrf")
      .then(({ data }) => data)
      .finally(() => {
        csrfRequest = undefined;
      });
  }
  return csrfRequest;
}

async function send(method, url, data, headers) {
  const { token } = await authConfig();
  return (
    await api.request({
      method,
      url,
      data,
      headers: { ...headers, "X-CSRF-Token": token },
    })
  ).data;
}

export function refreshSession() {
  if (!refreshing) {
    const refresh = async () => {
      // A different tab may have refreshed while this tab waited.
      try {
        return (await api.get("/auth/me")).data;
      } catch (error) {
        if (!isUnauthorized(error)) throw error;
      }
      await send("POST", "/auth/refresh");
      return (await api.get("/auth/me")).data;
    };
    refreshing = (
      navigator.locks
        ? navigator.locks.request("flowengine-refresh", refresh)
        : refresh()
    ).finally(() => {
      refreshing = undefined;
    });
  }
  return refreshing;
}

export function isUnauthorized(error) {
  return error.response?.status === 401;
}

async function authenticated(operation) {
  try {
    return await operation();
  } catch (error) {
    if (!isUnauthorized(error)) throw error;
    try {
      await refreshSession();
    } catch (refreshError) {
      if (isUnauthorized(refreshError))
        window.dispatchEvent(new Event("flowengine-signed-out"));
      throw refreshError;
    }
    return operation();
  }
}

export function write(method, url, data, options = {}) {
  const operation = () => send(method, url, data, options.headers);
  return options.private ? authenticated(operation) : operation();
}

export function getPrivate(url, config) {
  return authenticated(async () => (await api.get(url, config)).data);
}

export function errorMessage(error) {
  const { detail, fields } = error.response?.data || {};
  return (
    fields?.[0]?.message ||
    (typeof detail === "string"
      ? detail
      : "Unable to complete the request. Try again.")
  );
}
