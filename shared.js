// Shared formatting and table rendering for the dashboard and platform pages.
const esc = s => s.replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const n0 = x => x == null ? "—" : Math.round(x).toLocaleString();
const pct = x => x == null ? "—" : (x * 100).toFixed(1) + "%";
const sgn = x => x == null ? "—" : `<span class="${x > 0 ? "up" : x < 0 ? "down" : "muted"}">${x > 0 ? "+" : ""}${Math.round(x).toLocaleString()}</span>`;
const short = r => {
  const title = r.title.split(":")[0];
  const region = r.region.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&");
  return title.replace(new RegExp(",\\s*" + region + "\\s+Region$"), "");
};
const parts = r => {
  const p = short(r).split(",").map(x => x.trim());
  return {name: p[0], field: p[1] || "", country: p.slice(2).join(", ")};
};
const TXT = new Set(["name", "field", "country", "region"]);

function renderPlatformTable(data, platform) {
  const reels = platform === "facebook" || platform === "instagram";
  const name = {youtube: "YouTube", tiktok: "TikTok", facebook: "Facebook", instagram: "Instagram"}[platform];
  const columns = [
    ["rank", "#"], ["name", "Name"], ["field", "Field"], ["country", "Country"],
    ["region", "Region"], ["likes", reels ? data.metric : `${name} likes`],
    ["views", "Total views"],
    ...(reels ? [["updated", "Updated"]] : [
      ["likes_d", "Pace"], ["pace", "Likes/day"], ["lpv", "Likes/view"],
      ...(platform === "tiktok" ? [["shares", "Shares"]] : []),
    ]),
  ];
  let sortKey = reels ? "rank" : "likes";
  const postUrl = r => reels ? r.url : platform === "youtube"
    ? `https://www.youtube.com/watch?v=${r.id}`
    : `https://www.tiktok.com/@breakthroughprize/video/${r.id}`;
  const cell = (r, k) => {
    if (k === "name") {
      const url = postUrl(r), label = esc(parts(r).name);
      return `<td class="l" title="${esc(r.title)}">${/^https?:\/\//.test(url)
        ? `<a href="${esc(url)}" target="_blank">${label}</a>` : label}</td>`;
    }
    if (k === "field" || k === "country") return `<td class="l">${esc(parts(r)[k])}</td>`;
    if (k === "region") return `<td class="l"><span class="tag">${esc(r.region)}</span></td>`;
    if (k === "updated") return `<td class="muted" title="${esc(r.updated)}">${esc(fmtTime(r.updated)) || "—"}</td>`;
    if (reels && k === "rank") return `<td>${r.likes == null ? "—" : r.rank}</td>`;
    return `<td>${k === "likes_d" ? sgn(r[k]) : k === "lpv" ? pct(r[k]) : n0(r[k])}</td>`;
  };
  function table() {
    const t = document.getElementById("t");
    if (!data) { t.innerHTML = `<tr><td>No ${name} data yet.</td></tr>`; return; }
    const cols = columns.filter(([k]) => k !== "likes_d" || data.hasRecent);
    const asc = sortKey === "rank" || TXT.has(sortKey);
    const rows = [...data.rows].sort((a, b) => sortKey === "region"
      ? a.region.localeCompare(b.region) || a.rank - b.rank
      : TXT.has(sortKey) ? parts(a)[sortKey].localeCompare(parts(b)[sortKey]) || a.rank - b.rank
      : sortKey === "updated" ? b.updated.localeCompare(a.updated) || a.rank - b.rank
      : a[sortKey] == null ? 1 : b[sortKey] == null ? -1
      : asc ? a[sortKey] - b[sortKey] : b[sortKey] - a[sortKey]);
    t.innerHTML = `<tr>${cols.map(([k, label]) =>
      `<th class="sort${TXT.has(k) ? " l" : ""}" data-k="${k}">${label}${k === sortKey ? (asc ? " ▲" : " ▼") : ""}</th>`
    ).join("")}</tr>` + rows.map(r =>
      "<tr>" + cols.map(([k]) => cell(r, k)).join("") + "</tr>"
    ).join("");
    t.querySelectorAll("th.sort").forEach(th => th.onclick = () => {
      sortKey = th.dataset.k;
      table();
    });
  }
  table();
}