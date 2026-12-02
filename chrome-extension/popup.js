const SYNC_URL_STORAGE_KEY = "jm_lens_sync_url";

let detectedHeader = "";
let detectedHasEx = false;

function selectBestCookies(allCookies) {
  const allowed = new Set(["ipb_member_id", "ipb_pass_hash", "igneous"]);
  const chosen = {};
  for (const c of allCookies || []) {
    if (!c || !allowed.has(c.name)) continue;
    const val = String(c.value || "").trim();
    if (!val || /\s|;/.test(val)) continue;
    const isEx = String(c.domain || "").toLowerCase().includes("exhentai.org");
    const low = val.toLowerCase();
    const prio = isEx && low !== "mystery" ? 2 : low !== "mystery" ? 1 : 0;
    if (!chosen[c.name] || prio > chosen[c.name].prio) {
      chosen[c.name] = { prio, val };
    }
  }
  const mid = chosen.ipb_member_id ? chosen.ipb_member_id.val : "";
  const ph = chosen.ipb_pass_hash ? chosen.ipb_pass_hash.val : "";
  if (!mid || !ph) {
    return { header: "", hasEx: false, names: [] };
  }
  const ig = chosen.igneous ? chosen.igneous.val : "";
  const parts = [`ipb_member_id=${mid}`, `ipb_pass_hash=${ph}`];
  const names = ["ipb_member_id", "ipb_pass_hash"];
  if (ig) {
    parts.push(`igneous=${ig}`);
    names.push("igneous");
  }
  return {
    header: parts.join("; "),
    hasEx: Boolean(ig && ig.toLowerCase() !== "mystery"),
    names,
  };
}

function normalizeSyncUrl(raw) {
  let val = String(raw || "").trim();
  if (!val) return "";
  if (!/^https?:\/\//i.test(val)) {
    val = `http://${val}`;
  }
  let parsed;
  try {
    parsed = new URL(val);
  } catch (_) {
    return "";
  }
  if (parsed.hostname !== "127.0.0.1" && parsed.hostname !== "localhost") {
    return "";
  }
  if (!parsed.pathname || parsed.pathname === "/") {
    parsed.pathname = "/api/ehentai/import-cookies";
  }
  return parsed.toString();
}

function setHint(text, cls = "") {
  const el = document.getElementById("hint");
  el.textContent = text;
  el.className = cls ? `hint ${cls}` : "hint";
}

async function detectCookies() {
  const titleEl = document.getElementById("statusTitle");
  const detailEl = document.getElementById("statusDetail");
  const copyBtn = document.getElementById("copyBtn");
  const syncBtn = document.getElementById("syncBtn");

  try {
    const [ehCookies, exCookies] = await Promise.all([
      chrome.cookies.getAll({ domain: "e-hentai.org" }),
      chrome.cookies.getAll({ domain: "exhentai.org" }),
    ]);
    const picked = selectBestCookies([...ehCookies, ...exCookies]);
    detectedHeader = picked.header;
    detectedHasEx = picked.hasEx;

    if (!picked.header) {
      titleEl.textContent = "未检测到登录 Cookie";
      titleEl.className = "status-title err";
      detailEl.textContent = "请先在当前 Chrome 打开并登录 E-Hentai 与 ExHentai，再点此扩展图标。";
      copyBtn.disabled = true;
      syncBtn.disabled = true;
      return;
    }

    copyBtn.disabled = false;
    syncBtn.disabled = false;
    if (picked.hasEx) {
      titleEl.textContent = "✓ 已检测到完整 ExHentai (里站) Cookie";
      titleEl.className = "status-title ok";
      detailEl.textContent = `字段完整: ${picked.names.join(", ")}（含 HttpOnly 凭据，界面不展示明文）`;
    } else {
      titleEl.textContent = "⚠ 仅检测到基础 E-Hentai Cookie";
      titleEl.className = "status-title warn";
      detailEl.textContent = "未找到有效 igneous（或当前为 mystery），请先访问一次 https://exhentai.org/ 确认可进里站。";
    }
  } catch (err) {
    titleEl.textContent = "读取 Cookie 失败";
    titleEl.className = "status-title err";
    detailEl.textContent = String(err && err.message ? err.message : err);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  const syncInput = document.getElementById("syncUrl");
  try {
    syncInput.value = localStorage.getItem(SYNC_URL_STORAGE_KEY) || "";
  } catch (_) {}

  syncInput.addEventListener("input", () => {
    try {
      localStorage.setItem(SYNC_URL_STORAGE_KEY, syncInput.value.trim());
    } catch (_) {}
  });

  document.getElementById("copyBtn").addEventListener("click", async () => {
    if (!detectedHeader) return;
    try {
      await navigator.clipboard.writeText(detectedHeader);
      setHint(
        detectedHasEx
          ? "已复制完整 ExHentai Cookie，回到 JM Lens 设置文本框直接粘贴即可。"
          : "已复制基础 Cookie 到剪贴板。",
        "ok"
      );
    } catch (err) {
      setHint(`复制失败: ${err && err.message ? err.message : err}`, "err");
    }
  });

  document.getElementById("syncBtn").addEventListener("click", async () => {
    if (!detectedHeader) return;
    const targetUrl = normalizeSyncUrl(syncInput.value);
    if (!targetUrl) {
      setHint("请先在 JM Lens 设置里点「复制插件同步地址」并粘贴到上方输入框。", "warn");
      return;
    }
    syncInput.value = targetUrl;
    try {
      localStorage.setItem(SYNC_URL_STORAGE_KEY, targetUrl);
    } catch (_) {}

    const syncBtn = document.getElementById("syncBtn");
    syncBtn.disabled = true;
    setHint("正在同步到 JM Lens...");
    try {
      const resp = await fetch(targetUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cookies: detectedHeader }),
      });
      const data = await resp.json();
      if (data && data.ok) {
        setHint(data.message || "已成功同步到 JM Lens！", "ok");
      } else {
        setHint((data && data.message) || `同步失败 (HTTP ${resp.status})`, "err");
      }
    } catch (err) {
      setHint(`无法连接 JM Lens（请确认程序正在运行且同步地址端口一致）: ${err && err.message ? err.message : err}`, "err");
    } finally {
      syncBtn.disabled = !detectedHeader;
    }
  });

  detectCookies();
});
