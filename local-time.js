// Shows timestamps in the viewer's own time zone and locale.
// scripts/track.py writes UTC ISO times as <time datetime="..."> (or passes them to fmtTime in table cells).
function fmtTime(iso, opts) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return iso || "";  // hand-typed values that aren't timestamps are shown as-is
  return d.toLocaleString(undefined, opts || {month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short"});
}
function localizeTimes(root) {
  (root || document).querySelectorAll("time[datetime]").forEach(t => {
    t.textContent = fmtTime(t.getAttribute("datetime"), t.dataset.fmt === "date" ? {month: "short", day: "numeric"} : undefined);
    t.title = t.getAttribute("datetime");  // hover shows the original UTC time
  });
}
document.addEventListener("DOMContentLoaded", () => localizeTimes());
