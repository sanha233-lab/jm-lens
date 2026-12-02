/* Frontend REST & SSE client for JM Lens */

const ApiClient = {
  async request(path, options = {}) {
    const resp = await fetch(path, options);
    const contentType = resp.headers.get("content-type") || "";
    const body = contentType.includes("application/json")
      ? await resp.json()
      : await resp.text();
    if (!resp.ok) {
      const msg = (body && body.detail) ? body.detail : (typeof body === "string" ? body : `HTTP ${resp.status}`);
      throw new Error(msg);
    }
    return body;
  },

  getConfig() {
    return this.request("/api/config");
  },

  saveConfig(patch) {
    return this.request("/api/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
  },

  testConnection() {
    return this.request("/api/test-connection", { method: "POST" });
  },

  previewPreprocess({ file, imageUrl, autoTrim = true }) {
    const fd = new FormData();
    if (file) fd.append("file", file);
    if (imageUrl) fd.append("image_url", imageUrl);
    fd.append("auto_trim", String(Boolean(autoTrim)));
    return this.request("/api/preview-preprocess", { method: "POST", body: fd });
  },

  startSearch({ file, imageUrl, crop, autoTrim, engines, sourceLabel, searchMode, hintAuthor }) {
    const fd = new FormData();
    if (file) fd.append("file", file);
    if (imageUrl) fd.append("image_url", imageUrl);
    if (crop) {
      fd.append("crop_x", String(crop.x));
      fd.append("crop_y", String(crop.y));
      fd.append("crop_w", String(crop.w));
      fd.append("crop_h", String(crop.h));
    }
    fd.append("auto_trim", String(Boolean(autoTrim)));
    if (engines) fd.append("engines_json", JSON.stringify(engines));
    if (sourceLabel) fd.append("source_label", sourceLabel);
    if (searchMode) fd.append("search_mode", searchMode);
    if (hintAuthor) fd.append("hint_author", hintAuthor);
    return this.request("/api/search", { method: "POST", body: fd });
  },

  streamSearch(jobId, handlers) {
    const es = new EventSource(`/api/search/stream/${encodeURIComponent(jobId)}`);
    const bind = (eventName) => {
      es.addEventListener(eventName, (ev) => {
        let parsed = {};
        try {
          parsed = JSON.parse(ev.data);
        } catch (_) {
          parsed = {};
        }
        if (handlers[eventName]) handlers[eventName](parsed);
        if (eventName === "complete" || eventName === "error") {
          es.close();
        }
      });
    };
    ["stage", "engine_done", "clues_ready", "jm_done", "verify_progress", "complete", "error"].forEach(bind);
    es.onerror = () => {
      es.close();
      if (handlers.streamError) handlers.streamError();
    };
    return es;
  },

  manualJmSearch(query, page = 1) {
    return this.request("/api/jm/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query, page }),
    });
  },

  verifyJmAlbum(albumId, jobId = "", thumbFilename = "", fullScan = true) {
    return this.request("/api/jm/verify-album", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        album_id: String(albumId),
        job_id: jobId || "",
        thumb_filename: thumbFilename || "",
        full_scan: Boolean(fullScan),
      }),
    });
  },

  getWd14Status() {
    return this.request("/api/models/wd14/status");
  },

  startWd14Download() {
    return this.request("/api/models/wd14/download", { method: "POST" });
  },

  captureExhentaiCookies(opts = null) {
    if (opts && typeof opts === "object") {
      return this.request("/api/ehentai/login-cookies", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(opts),
      });
    }
    return this.request("/api/ehentai/login-cookies", { method: "POST" });
  },

  getHistory(limit = 60) {
    return this.request(`/api/history?limit=${limit}`);
  },

  getHistoryDetail(id) {
    return this.request(`/api/history/${encodeURIComponent(id)}`);
  },

  deleteHistory(id) {
    return this.request(`/api/history/${encodeURIComponent(id)}`, { method: "DELETE" });
  },

  clearHistory() {
    return this.request("/api/history", { method: "DELETE" });
  },

  getFavorites() {
    return this.request("/api/favorites");
  },

  addFavorite(item) {
    return this.request("/api/favorites", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(item),
    });
  },

  removeFavorite(albumId) {
    return this.request(`/api/favorites/${encodeURIComponent(albumId)}`, { method: "DELETE" });
  },

  openExternal(url) {
    return this.request("/api/open-external", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
  },
};

async function copyTextSafe(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_) {
      // Fallback below
    }
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.left = "-9999px";
  document.body.appendChild(ta);
  ta.select();
  const ok = document.execCommand("copy");
  document.body.removeChild(ta);
  return ok;
}
