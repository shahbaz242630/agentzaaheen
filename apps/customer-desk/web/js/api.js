// Talking to the desk's server: one place for fetch, its errors and the live updates.

export class Problem extends Error {
  constructor(status, code) {
    super(code ?? `http ${status}`);
    this.status = status;
    this.code = code;
  }
}

export async function call(path, { method = "GET", body, raw } = {}) {
  const headers = { Accept: "application/json" };
  if (method !== "GET") headers["X-AgentZaaheen-Request"] = "1";
  if (raw !== undefined) headers["Content-Type"] = "application/octet-stream";
  else if (body !== undefined) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(`/api/${path}`, {
      method,
      headers,
      body: raw ?? (body === undefined ? undefined : JSON.stringify(body)),
      credentials: "same-origin",
      cache: "no-store",
      signal: AbortSignal.timeout(20_000),
    });
  } catch {
    throw new Problem(0, "net.lost");
  }
  const text = await response.text().catch(() => "");
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    // Not JSON: a proxy's own error page, or an empty answer. The status says enough.
  }
  if (!response.ok) throw new Problem(response.status, typeof data?.detail === "string" ? data.detail : null);
  if (method === "GET" && data === null) throw new Problem(response.status, null);
  return data;
}

export const post = (path, body = {}) => call(path, { method: "POST", body });
// The file itself is the body: the server, not the browser, judges whether it is plain text.
export const upload = (path, raw) => call(path, { method: "POST", raw });
export const part = encodeURIComponent;

// Calls `changed` whenever the desk may have moved: at once on a server event, and by asking again
// on a timer when events are not getting through (some networks hold them back).
export function follow(changed, isRunning) {
  let source = null;
  let live = false;
  let last = Date.now();
  let retryAt = 0;

  function open() {
    source = new EventSource("/api/events");
    source.onopen = () => {
      live = true;
    };
    source.addEventListener("desk", () => {
      last = Date.now();
      changed();
    });
    source.onerror = () => {
      live = false;
      if (source.readyState === EventSource.CLOSED) retryAt = Date.now() + 10_000;
    };
  }

  const timer = setInterval(() => {
    if (document.hidden) return;
    const now = Date.now();
    if (source.readyState === EventSource.CLOSED && now > retryAt) open();
    const wait = isRunning() ? (live ? 5_000 : 1_800) : live ? 45_000 : 8_000;
    if (now - last > wait) {
      last = now;
      changed();
    }
  }, 600);
  const back = () => {
    if (!document.hidden) changed();
  };
  document.addEventListener("visibilitychange", back);
  window.addEventListener("online", back);
  open();

  return () => {
    clearInterval(timer);
    source.close();
    document.removeEventListener("visibilitychange", back);
    window.removeEventListener("online", back);
  };
}
