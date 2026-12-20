/* Breakfast Strategy - flicker-free DOM patching. Part of static/breakfast.js (the page controller). */

/* Flicker-free re-render. Replacing innerHTML every few seconds tears the whole section down and rebuilds it (and
   enrich.js then re-adds its Copy/CSV bars 300 ms later), which is what flickered. bfMorph() patches the existing DOM
   instead: only text/attributes that really changed are touched, so unchanged rows, scroll, open <details>, focus and
   the Copy/CSV bars stay put. */
function bfKids(n) { return Array.from(n.childNodes).filter((c) => !(c.nodeType === 1 && c.classList.contains("enr-bar"))); }
function bfSyncAttrs(a, b) {
  const ours = (c) => c.startsWith("enr-");                      // classes added by enrich.js (sort arrows etc.)
  const cls = [...b.classList, ...[...a.classList].filter(ours)].join(" ");
  if (cls) { if (a.getAttribute("class") !== cls) a.setAttribute("class", cls); } else if (a.hasAttribute("class")) a.removeAttribute("class");
  for (const at of Array.from(b.attributes)) {
    if (at.name === "class" || at.name === "open") continue;      // open: the user's own toggle state
    if (a.getAttribute(at.name) !== at.value) a.setAttribute(at.name, at.value);
  }
  for (const at of Array.from(a.attributes)) {
    if (["class", "open", "data-enriched"].includes(at.name) || (at.name === "title" && a.tagName === "TH")) continue;
    if (!b.hasAttribute(at.name)) a.removeAttribute(at.name);
  }
  if (a.tagName === "INPUT") {
    if (a.type === "checkbox") a.checked = b.hasAttribute("checked");          // the server's state always wins
    else if (a !== document.activeElement) a.value = b.getAttribute("value") ?? "";   // never overwrite what is being typed
  }
}
function bfPatch(oldN, newN) {
  const o = bfKids(oldN), n = Array.from(newN.childNodes);
  n.forEach((b, i) => {
    const a = o[i];
    if (!a) { oldN.appendChild(b.cloneNode(true)); return; }
    if (a.nodeType !== b.nodeType || a.nodeName !== b.nodeName) { a.replaceWith(b.cloneNode(true)); return; }
    if (a.nodeType !== 1) { if (a.nodeValue !== b.nodeValue) a.nodeValue = b.nodeValue; return; }
    bfSyncAttrs(a, b);
    if (!a.hasAttribute("data-keep")) bfPatch(a, b);
  });
  for (let i = o.length - 1; i >= n.length; i--) o[i].remove();
}
export function bfMorph(host, html) {
  const tpl = document.createElement(host.tagName);
  tpl.innerHTML = html;
  bfPatch(host, tpl);
}
export const bfSetText = (el, html) => { if (el && el.innerHTML !== html) el.innerHTML = html; };
