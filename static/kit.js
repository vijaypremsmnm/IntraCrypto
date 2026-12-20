export const $ = (id) => document.getElementById(id);

/* HTML-escape anything interpolated into a template string. */
export const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;")
  .replace(/>/g, "&gt;").replace(/"/g, "&quot;");

/* GET, or POST when `body` (JSON) is given. Never throws: failures come back as {ok:false, error}. */
export async function api(url, body) {
  const opt = body === undefined || body === null ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  try {
    return await (await fetch(url, opt)).json();
  } catch (e) {
    return { ok: false, error: String(e && e.message ? e.message : e) };
  }
}
