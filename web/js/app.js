/* Main frontend controller for JM Lens (v4.0 Gallery Overhaul) */

const ENGINE_LABELS = {
  yandex: "Yandex",
  ocr: "本地 OCR",
  bing: "Bing 视觉",
  baidu: "百度识图",
  vlm: "VLM 大脑",
  wd14: "WD14 角色",
  animetrace: "AnimeTrace",
  google_lens: "Google Lens",
  saucenao: "SauceNAO",
  ehentai: "E-Hentai",
  ascii2d: "ASCII2D",
  iqdb: "IQDB",
};

const state = {
  config: null,
  selectedFile: null,
  selectedImageUrl: null,
  sourceLabel: "",
  activeEngines: {
    yandex: true,
    ocr: true,
    bing: true,
    baidu: true,
    vlm: true,
    wd14: true,
    animetrace: true,
    google_lens: true,
    saucenao: true,
    ehentai: true,
  },
  searchMode: "deep",
  searching: false,
  currentEs: null,
  engineResults: {},
  clues: [],
  jmCandidates: [],
  upstreamFilter: "all",
  favoritesMap: new Map(),
  historyList: [],
  currentJobId: "",
  currentThumbUrl: "",
  verifyingIds: new Set(),
  prevScores: new Map(),
  lastHeroSource: null,
  workspaceOpen: false,
};

const $ = (id) => document.getElementById(id);

let cropper = null;

function prefersReducedMotion() {
  return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function runWithViewTransition(fn) {
  if (typeof document.startViewTransition === "function" && !prefersReducedMotion()) {
    try {
      const vt = document.startViewTransition(fn);
      vt.ready.catch(() => {});
      vt.finished.catch(() => {});
    } catch (_) {
      fn();
    }
  } else {
    fn();
  }
}

const THEME_ORDER = ["light", "dark"];

function applyTheme(theme) {
  const clean = THEME_ORDER.includes(theme) ? theme : "light";
  document.documentElement.dataset.theme = clean;
  try {
    localStorage.setItem("jm_lens_theme", clean);
  } catch (_) {}
  const sun = $("themeIconSun");
  const moon = $("themeIconMoon");
  const btn = $("themeToggleBtn");
  if (sun) sun.classList.toggle("hidden", clean === "dark");
  if (moon) moon.classList.toggle("hidden", clean === "light");
  if (btn) {
    btn.title = clean === "dark" ? "切换为纸本浅色画廊" : "切换为暗房深色主题";
  }
  if (cropper) cropper.render();
}

function applyCoverScale(val) {
  const clamped = Math.max(165, Math.min(285, Number(val) || 200));
  document.querySelectorAll(".gallery-stage, .subview-shell").forEach((el) => {
    el.style.setProperty("--card-min", `${clamped}px`);
  });
  const slider = $("coverScaleSlider");
  if (slider) slider.value = String(clamped);
  try {
    localStorage.setItem("jm_lens_card_scale", String(clamped));
  } catch (_) {}
}

function setScanningVisual(active) {
  const wrap = document.querySelector(".canvas-wrap");
  if (wrap) wrap.classList.toggle("is-scanning", Boolean(active));
  const btn = $("startSearchBtn");
  if (btn) btn.classList.toggle("is-busy", Boolean(active));
  const dot = $("engineStatusDot");
  if (dot) dot.classList.toggle("is-busy", Boolean(active));
}

function showToast(message, kind = "info") {
  const container = $("toastContainer");
  const el = document.createElement("div");
  el.className = `toast ${kind === "ok" ? "toast-ok" : kind === "err" ? "toast-err" : ""}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transform = "translateY(4px)";
    el.style.transition = "all 0.2s ease";
    setTimeout(() => el.remove(), 200);
  }, 2600);
}

function formatJmCopyValue(albumId) {
  const fmt = state.config?.copy_format || "digits";
  return fmt === "jm_prefix" ? `JM${albumId}` : String(albumId);
}

function escapeHtml(str) {
  if (str === null || str === undefined) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatRelativeTime(iso) {
  if (!iso) return "";
  try {
    const dt = new Date(iso);
    return dt.toLocaleString("zh-CN", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch (_) {
    return iso;
  }
}

function formatCompactTime(iso) {
  if (!iso) return "";
  try {
    const dt = new Date(iso);
    const now = new Date();
    const sameDay =
      dt.getFullYear() === now.getFullYear() &&
      dt.getMonth() === now.getMonth() &&
      dt.getDate() === now.getDate();
    if (sameDay) {
      return dt.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
    }
    return dt.toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" });
  } catch (_) {
    return iso;
  }
}

/* ---------------- Landing / Workspace Transitions ---------------- */

function enterWorkspaceMode({ mode = "cropper", thumbUrl = "" } = {}) {
  state.workspaceOpen = true;
  $("searchLanding").classList.add("hidden");
  $("searchWorkspace").classList.remove("hidden");

  const isCropper = mode === "cropper";
  $("cropperStage").classList.toggle("hidden", !isCropper);
  $("specimenThumbStage").classList.toggle("hidden", isCropper);

  if (isCropper) {
    requestAnimationFrame(() => {
      if (cropper) cropper.render();
    });
  } else {
    $("cropSizeBadge").textContent = "";
    const thumbBox = $("specimenThumbBox");
    const thumbImg = $("specimenThumbImg");
    if (thumbUrl) {
      thumbImg.src = thumbUrl;
      thumbBox.classList.remove("hidden");
    } else {
      thumbImg.src = "";
      thumbBox.classList.add("hidden");
    }
  }
}

function returnToLandingMode() {
  if (state.searching) {
    showToast("正在识图搜索中，请稍候");
    return;
  }
  state.workspaceOpen = false;
  state.selectedFile = null;
  state.selectedImageUrl = null;
  state.sourceLabel = "";
  if (cropper) cropper.clear();
  $("startSearchBtn").disabled = true;
  $("cropSizeBadge").textContent = "";
  $("statusIsland").classList.add("hidden");
  $("searchWorkspace").classList.add("hidden");
  $("searchLanding").classList.remove("hidden");
}

function toggleEnginePopover(forceState) {
  const pop = $("enginePopover");
  const btn = $("enginePopoverBtn");
  if (!pop || !btn) return;
  const open = typeof forceState === "boolean" ? forceState : !pop.classList.contains("is-open");
  if (open) {
    const rect = btn.getBoundingClientRect();
    const rightOffset = Math.max(16, Math.round(window.innerWidth - rect.right));
    pop.style.right = `${rightOffset}px`;
  }
  pop.classList.toggle("is-open", open);
  btn.setAttribute("aria-expanded", String(open));
}

/* ---------------- Image Input & Cropper ---------------- */

function loadBlobIntoCropper(blob, label) {
  const objUrl = URL.createObjectURL(blob);
  const img = new Image();
  img.onload = () => {
    state.selectedFile = blob;
    state.selectedImageUrl = null;
    state.sourceLabel = label || "本地图片";
    $("startSearchBtn").disabled = false;
    enterWorkspaceMode({ mode: "cropper" });
    cropper.setImage(img);
    requestAnimationFrame(() => cropper.render());
    URL.revokeObjectURL(objUrl);
  };
  img.onerror = () => {
    URL.revokeObjectURL(objUrl);
    showToast("无法解码该图片格式", "err");
  };
  img.src = objUrl;
}

async function loadRemoteImageUrl(url) {
  const clean = (url || "").trim();
  if (!clean) return;
  if (!/^https?:\/\//i.test(clean)) {
    showToast("请输入有效的 http:// 或 https:// 图片链接", "err");
    return;
  }
  const btn = $("loadUrlBtn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "载入中...";
  }
  try {
    const resp = await fetch(`/api/proxy/image?url=${encodeURIComponent(clean)}`);
    if (!resp.ok) {
      const txt = await resp.text();
      throw new Error(txt || `HTTP ${resp.status}`);
    }
    const blob = await resp.blob();
    loadBlobIntoCropper(blob, clean);
    showToast("远程图片已载入，可框选后搜索", "ok");
  } catch (err) {
    showToast(`图片链接载入失败: ${err.message}`, "err");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "载入";
    }
  }
}

async function handleAutoTrim() {
  if (!state.selectedFile) return;
  const btn = $("autoTrimBtn");
  btn.disabled = true;
  try {
    const res = await ApiClient.previewPreprocess({
      file: state.selectedFile,
      autoTrim: true,
    });
    if (res.crop && res.crop.trimmed) {
      cropper.setNormalizedCrop(res.crop);
      showToast("已自动裁掉周边纯色边框", "ok");
    } else {
      cropper.resetCrop();
      showToast("未检测到明显黑边或白边");
    }
  } catch (err) {
    showToast(`去黑边失败: ${err.message}`, "err");
  } finally {
    btn.disabled = false;
  }
}

/* ---------------- Search Pipeline & Engine Status ---------------- */

function setStepperStage(stageName, text = "") {
  const pctMap = { upstream: "20%", clues: "38%", jm: "60%", deep: "80%", verify: "92%", complete: "100%" };
  const island = $("statusIsland");
  const fill = $("stepperProgressFill");
  const label = $("pipelineStatusText");

  if (!text && !state.searching) {
    island.classList.add("hidden");
    return;
  }

  island.classList.remove("hidden");
  island.classList.toggle("is-complete", stageName === "complete");
  if (fill) {
    fill.style.width = pctMap[stageName] || "0%";
    fill.classList.toggle("is-complete", stageName === "complete");
  }
  if (label) {
    label.textContent = text || "正在搜索...";
  }
}

function renderEnginePillsStatus(running = false) {
  const enabledKeys = Object.keys(ENGINE_LABELS).filter((k) => Boolean(state.activeEngines[k]));
  const totalEnabled = enabledKeys.length;
  let doneCount = 0;
  let okCount = 0;
  let errCount = 0;
  let totalHits = 0;

  document.querySelectorAll("#enginePills .engine-pill").forEach((pill) => {
    const eng = pill.dataset.engine;
    const enabled = Boolean(state.activeEngines[eng]);
    pill.classList.toggle("active", enabled);
    pill.classList.remove("is-running", "is-error");
    const meta = pill.querySelector(`[data-meta="${eng}"]`);
    const res = state.engineResults[eng];

    if (running && enabled && !res) {
      pill.classList.add("is-running");
      if (meta) meta.textContent = "检索中";
    } else if (res) {
      if (enabled) doneCount++;
      if (res.status === "ok") {
        okCount++;
        totalHits += res.hits.length;
        if (meta) meta.textContent = `${res.hits.length} 条`;
      } else if (res.status === "empty") {
        okCount++;
        if (meta) meta.textContent = "0 条";
      } else if (res.status === "skipped") {
        if (meta) meta.textContent = "未启用";
      } else if (res.status === "error") {
        errCount++;
        pill.classList.add("is-error");
        if (meta) meta.textContent = "异常";
      } else if (meta) {
        meta.textContent = enabled ? "待命" : "关闭";
      }
    } else if (meta) {
      meta.textContent = enabled ? "待命" : "关闭";
    }
  });

  const topCount = $("engineCountLabel");
  if (topCount) {
    topCount.textContent = running ? `检索 ${doneCount}/${totalEnabled}` : `${totalEnabled} 引擎`;
  }

  const summaryDot = $("specimenSummaryDot");
  if (summaryDot) {
    summaryDot.classList.toggle("is-busy", running);
  }

  const summaryLabel = $("specimenSummaryLabel");
  if (summaryLabel) {
    const modeLabel = state.searchMode === "fast" ? "极速" : "深度 3 波";
    if (running) {
      summaryLabel.textContent = `${doneCount}/${totalEnabled} 完成 · ${totalHits} 条线索`;
    } else if (Object.keys(state.engineResults).length > 0) {
      const errPart = errCount > 0 ? ` · ${errCount} 异常` : "";
      summaryLabel.textContent = `${okCount} 引擎完成${errPart} · ${totalHits} 线索`;
    } else {
      summaryLabel.textContent = `${totalEnabled} 引擎就绪 · ${modeLabel}`;
    }
  }
}

function showJmSkeleton(show) {
  $("jmSkeletonGrid").classList.toggle("hidden", !show);
  if (show && !$("jmSkeletonGrid").children.length) {
    $("jmSkeletonGrid").innerHTML = Array.from({ length: 8 })
      .map(() => `<div class="skeleton-card"><div class="skeleton-shimmer"></div></div>`)
      .join("");
  }
}

function renderCluesChips(clues) {
  const box = $("cluesChips");
  if (!clues || !clues.length) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const seenNorm = new Set();
  const deduped = [];
  for (const c of clues) {
    const norm = String(c.query || "").replace(/\s+/g, "").toLowerCase();
    if (!norm || seenNorm.has(norm)) continue;
    seenNorm.add(norm);
    deduped.push(c);
  }
  box.classList.remove("hidden");
  box.innerHTML = deduped
    .map(
      (c, idx) => `
      <button type="button" class="clue-chip" style="--chip-idx:${idx};" data-query="${escapeHtml(c.query)}" title="点击立即用此线索搜禁漫: ${escapeHtml(c.query)}">
        <span class="clue-chip-kind">${escapeHtml(c.label || c.kind)}</span>
        <span class="clue-chip-text">${escapeHtml(c.query)}</span>
      </button>`
    )
    .join("");
  box.querySelectorAll(".clue-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const q = btn.dataset.query;
      $("manualJmInput").value = q;
      runManualJmSearch(q);
    });
  });
}

function renderJmCandidates(candidates, opts = {}) {
  state.jmCandidates = candidates || [];
  $("jmCountPill").textContent = String(state.jmCandidates.length);

  const grid = $("jmResultsGrid");
  const empty = $("jmEmptyState");
  const isPartialWave = Boolean(opts.wave === 1 && !opts.is_final);

  if (!state.jmCandidates.length) {
    if (isPartialWave) {
      grid.classList.add("hidden");
      empty.classList.add("hidden");
      showJmSkeleton(true);
      return;
    }
    showJmSkeleton(false);
    grid.classList.add("hidden");
    empty.classList.remove("hidden");
    return;
  }

  showJmSkeleton(false);
  empty.classList.add("hidden");
  grid.classList.remove("hidden");

  const firstRects = new Map();
  grid.querySelectorAll(".jm-card[data-album-id]").forEach((card) => {
    firstRects.set(String(card.dataset.albumId), card.getBoundingClientRect());
  });

  const nextScores = new Map();
  state.jmCandidates.forEach((c) => {
    nextScores.set(String(c.album_id), Math.round(Number(c.score || 0)));
  });

  grid.innerHTML = state.jmCandidates
    .map((c, idx) => buildJmCardHtml(c, false, idx, !firstRects.has(String(c.album_id))))
    .join("");
  bindJmCardEvents(grid, state.jmCandidates);

  if (!prefersReducedMotion()) {
    if (firstRects.size > 0) {
      const moved = [];
      grid.querySelectorAll(".jm-card[data-album-id]").forEach((card) => {
        const prev = firstRects.get(String(card.dataset.albumId));
        if (!prev) return;
        const next = card.getBoundingClientRect();
        const dx = prev.left - next.left;
        const dy = prev.top - next.top;
        if (Math.abs(dx) > 1 || Math.abs(dy) > 1) {
          card.style.transition = "none";
          card.style.transform = `translate(${dx}px, ${dy}px)`;
          moved.push(card);
        }
      });
      if (moved.length) {
        void grid.offsetHeight;
        requestAnimationFrame(() => {
          moved.forEach((card) => {
            card.style.transition = "transform 0.38s cubic-bezier(0.22, 1, 0.36, 1)";
            card.style.transform = "";
          });
        });
      }
    }

    grid.querySelectorAll(".jm-card[data-album-id]").forEach((card) => {
      const aid = String(card.dataset.albumId);
      const badge = card.querySelector(".jm-score-badge");
      if (!badge) return;
      const target = nextScores.get(aid) || 0;
      const prevScore = state.prevScores.has(aid) ? state.prevScores.get(aid) : Math.max(0, Math.round(target * 0.55));
      if (target > 0 && target !== prevScore) {
        const startTs = performance.now();
        const dur = 420;
        const tick = (now) => {
          const t = Math.min(1, (now - startTs) / dur);
          const eased = 1 - Math.pow(1 - t, 3);
          const cur = Math.round(prevScore + (target - prevScore) * eased);
          badge.textContent = `${cur}%`;
          if (t < 1) requestAnimationFrame(tick);
        };
        requestAnimationFrame(tick);
      }
    });
  }
  state.prevScores = nextScores;
}

function buildJmCardHtml(c, isFavView = false, cardIdx = 0, isNew = false) {
  const isFav = state.favoritesMap.has(String(c.album_id)) || Boolean(c.is_favorite);
  const score = Number(c.score || 0);
  const copyVal = formatJmCopyValue(c.album_id);
  const reasons = (c.match_reasons || []).slice(0, 3);
  const pm = c.page_match || null;
  const isVerified = Boolean(pm && pm.verified);
  const isVerifying = state.verifyingIds.has(String(c.album_id));
  const altVersions = Array.isArray(c.alt_versions) ? c.alt_versions : [];
  const canVerify = !isFavView && Boolean(state.currentJobId || state.currentThumbUrl);

  const metaParts = [`<span class="meta-id">JM${escapeHtml(c.album_id)}</span>`];
  if (c.author) metaParts.push(escapeHtml(c.author));
  if (c.page_count) metaParts.push(`${escapeHtml(c.page_count)}P`);
  if (c.edition_label) metaParts.push(escapeHtml(c.edition_label));

  const badgeHtml = isVerified
    ? `<span class="jm-verified-badge" title="${escapeHtml(pm.note || "内页匹配确认")}">✓ 实锤 P${escapeHtml(pm.page_index)}</span>`
    : score > 0
      ? `<span class="jm-score-badge" title="${escapeHtml(reasons.join(" · "))}">${score.toFixed(0)}%</span>`
      : "";

  let verifyDockBtn = "";
  if (canVerify) {
    if (isVerified && pm.match_thumb_url) {
      verifyDockBtn = `<button type="button" class="dock-btn" data-compare-id="${escapeHtml(c.album_id)}" title="内页对照">对照</button>`;
    } else {
      verifyDockBtn = `<button type="button" class="dock-btn" data-verify-id="${escapeHtml(c.album_id)}" ${isVerifying ? "disabled" : ""} title="全本内页视觉比对">${isVerifying ? "核验中" : "核验"}</button>`;
    }
  }

  return `
    <article class="jm-card ${isNew ? "is-new" : ""} ${isVerified ? "is-verified" : ""} ${isVerifying ? "is-verifying" : ""}" style="--card-idx:${cardIdx};" data-album-id="${escapeHtml(c.album_id)}">
      <div class="jm-cover-box" data-zoom-src="${escapeHtml(c.cover_url)}">
        <div class="jm-cover-placeholder">
          <span>JM ${escapeHtml(c.album_id)}</span>
        </div>
        <img src="${escapeHtml(c.cover_url)}" alt="${escapeHtml(c.title)}" loading="lazy"
             onerror="this.style.display='none';" />
        ${badgeHtml}
        <button type="button" class="jm-fav-btn ${isFav ? "active" : ""}" data-fav-id="${escapeHtml(c.album_id)}" title="${isFav ? "取消收藏" : "收藏车牌"}">
          <svg viewBox="0 0 24 24" fill="${isFav ? "currentColor" : "none"}" stroke="currentColor" stroke-width="2" class="icon-xs">
            <path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/>
          </svg>
        </button>
        <div class="jm-hover-dock">
          <button type="button" class="dock-btn dock-btn-primary" data-copy-id="${escapeHtml(c.album_id)}" title="复制 ${escapeHtml(copyVal)}">
            复制 ${escapeHtml(c.album_id)}
          </button>
          ${verifyDockBtn}
          <button type="button" class="dock-btn dock-btn-icon" data-open-url="${escapeHtml(c.web_url)}" title="在浏览器中打开">↗</button>
        </div>
      </div>

      <div class="jm-card-caption">
        <div class="jm-title" title="${escapeHtml(c.title)}">${escapeHtml(c.title)}</div>
        <div class="jm-meta" title="${escapeHtml(reasons.join(" · "))}">${metaParts.join(" · ")}</div>
        ${altVersions.length ? `
          <div class="jm-alt-wrap">
            <button type="button" class="jm-alt-toggle" data-alt-toggle="${escapeHtml(c.album_id)}">
              <span>+${escapeHtml(altVersions.length)} 同作版本</span>
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" class="jm-alt-caret" style="width:11px;height:11px;">
                <polyline points="4 6 8 10 12 6"/>
              </svg>
            </button>
            <div class="jm-alt-list" data-alt-list="${escapeHtml(c.album_id)}">
              <div class="jm-alt-list-inner">
                ${altVersions.map((alt) => `
                  <div class="jm-alt-row">
                    <div class="jm-alt-info">
                      <div class="jm-alt-id">JM${escapeHtml(alt.album_id)}${alt.edition_label ? ` · ${escapeHtml(alt.edition_label)}` : ""}</div>
                      <div class="jm-alt-title" title="${escapeHtml(alt.title)}">${escapeHtml(alt.title)}</div>
                    </div>
                    <div class="jm-alt-actions">
                      ${canVerify ? `<button type="button" class="jm-mini-btn" data-verify-id="${escapeHtml(alt.album_id)}">${state.verifyingIds.has(String(alt.album_id)) ? "核验中" : "核验"}</button>` : ""}
                      <button type="button" class="jm-mini-btn" data-copy-id="${escapeHtml(alt.album_id)}">复制</button>
                      <button type="button" class="jm-mini-btn" data-open-url="${escapeHtml(alt.web_url)}">↗</button>
                    </div>
                  </div>
                `).join("")}
              </div>
            </div>
          </div>` : ""}
      </div>
    </article>`;
}

function bindJmCardEvents(container, candidatesList) {
  const byId = new Map(candidatesList.map((c) => [String(c.album_id), c]));

  container.querySelectorAll("[data-zoom-src]").forEach((box) => {
    box.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      openLightbox(box.dataset.zoomSrc, box.querySelector("img"));
    });
  });

  container.querySelectorAll("[data-copy-id]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const val = formatJmCopyValue(btn.dataset.copyId);
      await copyTextSafe(val);
      showToast(`已复制车牌号: ${val}`, "ok");
      if (!btn.dataset.origLabel) btn.dataset.origLabel = btn.textContent;
      btn.classList.add("is-copied");
      btn.textContent = "✓ 已复制";
      clearTimeout(btn._copyResetTimer);
      btn._copyResetTimer = setTimeout(() => {
        btn.classList.remove("is-copied");
        btn.textContent = btn.dataset.origLabel || btn.textContent;
      }, 1100);
    });
  });

  container.querySelectorAll("[data-open-url]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      try {
        await ApiClient.openExternal(btn.dataset.openUrl);
      } catch (err) {
        showToast(`打开链接失败: ${err.message}`, "err");
      }
    });
  });

  container.querySelectorAll("[data-fav-id]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const aid = btn.dataset.favId;
      const item = byId.get(String(aid));
      try {
        if (state.favoritesMap.has(String(aid))) {
          await ApiClient.removeFavorite(aid);
          state.favoritesMap.delete(String(aid));
          showToast(`已取消收藏 JM${aid}`);
        } else if (item) {
          const saved = await ApiClient.addFavorite({
            album_id: aid,
            title: item.title,
            author: item.author || "",
            category: item.category || "",
            tags: item.tags || [],
          });
          state.favoritesMap.set(String(aid), saved);
          showToast(`已收藏车牌 JM${aid}`, "ok");
        }
        updateBadges();
        const nowFav = state.favoritesMap.has(String(aid));
        btn.classList.toggle("active", nowFav);
        const svg = btn.querySelector("svg");
        if (svg) svg.setAttribute("fill", nowFav ? "currentColor" : "none");
      } catch (err) {
        showToast(`收藏操作失败: ${err.message}`, "err");
      }
    });
  });

  container.querySelectorAll("[data-alt-toggle]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const wrap = btn.closest(".jm-alt-wrap");
      if (wrap) wrap.classList.toggle("is-open");
    });
  });

  container.querySelectorAll("[data-compare-id]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const item = byId.get(String(btn.dataset.compareId));
      const coverEl = btn.closest(".jm-card")?.querySelector(".jm-cover-box img") || null;
      if (item) openCompareModal(item, coverEl);
    });
  });

  container.querySelectorAll("[data-verify-id]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const aid = String(btn.dataset.verifyId);
      if (state.verifyingIds.has(aid)) return;
      state.verifyingIds.add(aid);
      renderJmCandidates(state.jmCandidates);
      try {
        const thumbName = (state.currentThumbUrl || "").split("/").pop() || "";
        const res = await ApiClient.verifyJmAlbum(aid, state.currentJobId, thumbName, true);
        const pm = res.page_match || {};
        if (Array.isArray(res.candidates) && res.candidates.length) {
          state.jmCandidates = res.candidates;
        } else {
          const idx = state.jmCandidates.findIndex((x) => String(x.album_id) === aid);
          if (idx >= 0) {
            state.jmCandidates[idx].page_match = pm;
            if (pm.verified) {
              state.jmCandidates[idx].score = Math.max(Number(state.jmCandidates[idx].score || 0), 100.0);
              const reason = `内页实锤 · 第 ${pm.page_index} 页`;
              const prevReasons = (state.jmCandidates[idx].match_reasons || []).filter((r) => !r.startsWith("内页实锤"));
              state.jmCandidates[idx].match_reasons = [reason, ...prevReasons];
              const hitItem = state.jmCandidates.splice(idx, 1)[0];
              state.jmCandidates.unshift(hitItem);
            }
          }
        }
        const verifiedCard = state.jmCandidates.find((x) => String(x.album_id) === aid);
        if (pm.verified) {
          showToast(`实锤确认：JM${aid} 第 ${pm.page_index} 页吻合！`, "ok");
          if (verifiedCard) openCompareModal(verifiedCard);
        } else {
          showToast(`已完成 JM${aid} 扫描 (${pm.scanned_pages || 0}/${pm.total_pages || 0} 页)，未发现高置信匹配`);
        }
      } catch (err) {
        showToast(`内页核验失败: ${err.message}`, "err");
      } finally {
        state.verifyingIds.delete(aid);
        renderJmCandidates(state.jmCandidates);
      }
    });
  });
}

function renderUpstreamView() {
  const statusStrip = $("engineStatusStrip");
  const resultsList = Object.values(state.engineResults);

  statusStrip.innerHTML = resultsList
    .map((res) => {
      const label = ENGINE_LABELS[res.engine] || res.engine;
      let statusDesc = `${res.hits.length} 条结果 · ${res.elapsed_ms}ms`;
      if (res.status === "empty") statusDesc = `无匹配结果 · ${res.elapsed_ms}ms`;
      if (res.status === "skipped") statusDesc = "未启用";
      if (res.status === "error") statusDesc = res.error_message || "查询失败";

      return `
        <div class="eng-status-card">
          <div class="eng-status-top">
            <span class="engine-badge">${escapeHtml(label)}</span>
            ${res.search_url ? `<button type="button" class="btn btn-ghost btn-xs" data-open-ext="${escapeHtml(res.search_url)}">原站 ↗</button>` : ""}
          </div>
          <div class="eng-status-msg">${escapeHtml(statusDesc)}</div>
          ${res.hint ? `<div class="eng-status-hint">${escapeHtml(res.hint)}</div>` : ""}
        </div>`;
    })
    .join("");

  statusStrip.querySelectorAll("[data-open-ext]").forEach((btn) => {
    btn.addEventListener("click", () => ApiClient.openExternal(btn.dataset.openExt));
  });

  const allHits = [];
  for (const res of resultsList) {
    if (res.status !== "ok") continue;
    for (const h of res.hits) {
      if (state.upstreamFilter === "all" || h.engine === state.upstreamFilter) {
        allHits.push(h);
      }
    }
  }

  const totalHits = resultsList.reduce((acc, r) => acc + (r.hits ? r.hits.length : 0), 0);
  $("upstreamCountPill").textContent = String(totalHits);

  const listEl = $("upstreamList");
  if (!allHits.length) {
    listEl.innerHTML = `<div class="diag-placeholder" style="padding:36px;text-align:center;">暂无符合条件的外站结果</div>`;
    return;
  }

  listEl.innerHTML = allHits
    .map((h) => {
      const label = ENGINE_LABELS[h.engine] || h.engine;
      const thumbUrl = h.thumbnail ? `/api/proxy/image?url=${encodeURIComponent(h.thumbnail)}` : "";
      const displayTitle = h.title_jp || h.title || h.source_site || "未命名结果";
      const clueCandidate = h.title_jp || h.title || h.author || "";

      return `
        <div class="upstream-item">
          ${thumbUrl ? `<img class="upstream-thumb" src="${escapeHtml(thumbUrl)}" loading="lazy" data-zoom-src="${escapeHtml(thumbUrl)}" onerror="this.style.display='none';" />` : ""}
          <div class="upstream-info">
            <div class="upstream-top-line">
              <span class="engine-badge">${escapeHtml(label)}</span>
              ${h.similarity !== null && h.similarity !== undefined ? `<span class="mono-badge">相似度 ${h.similarity}%</span>` : ""}
              ${h.source_site ? `<span class="plain-tag">${escapeHtml(h.source_site)}</span>` : ""}
            </div>
            <div class="upstream-title">${escapeHtml(displayTitle)}</div>
            ${h.title && h.title_jp && h.title !== h.title_jp ? `<div class="upstream-sub">英文/副标题: ${escapeHtml(h.title)}</div>` : ""}
            <div class="upstream-sub">
              ${h.author ? `画师: ${escapeHtml(h.author)}` : ""}
              ${h.circle ? ` · 社团: ${escapeHtml(h.circle)}` : ""}
              ${h.material ? ` · 原作: ${escapeHtml(h.material)}` : ""}
            </div>
            <div class="upstream-actions">
              ${clueCandidate ? `<button type="button" class="btn btn-secondary btn-xs" data-clue-search="${escapeHtml(clueCandidate)}">用此线索反查禁漫</button>` : ""}
              ${h.author ? `<button type="button" class="btn btn-ghost btn-xs" data-clue-search="${escapeHtml(h.author)}">搜画师: ${escapeHtml(h.author)}</button>` : ""}
              ${h.url ? `<button type="button" class="btn btn-ghost btn-xs" data-open-ext="${escapeHtml(h.url)}">打开来源 ↗</button>` : ""}
            </div>
          </div>
        </div>`;
    })
    .join("");

  listEl.querySelectorAll("[data-zoom-src]").forEach((img) => {
    img.addEventListener("click", () => openLightbox(img.dataset.zoomSrc, img));
  });
  listEl.querySelectorAll("[data-open-ext]").forEach((btn) => {
    btn.addEventListener("click", () => ApiClient.openExternal(btn.dataset.openExt));
  });
  listEl.querySelectorAll("[data-clue-search]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const raw = btn.dataset.clueSearch;
      const cleaned = raw.replace(/^(\([^)]*\)\s*)?\[[^\]]+\]\s*/, "").split("|")[0].trim() || raw;
      $("manualJmInput").value = cleaned;
      switchResultTab("jm");
      runManualJmSearch(cleaned);
    });
  });
}

async function runImageSearch() {
  if (!state.selectedFile || state.searching) return;
  const enabledCount = Object.values(state.activeEngines).filter(Boolean).length;
  if (!enabledCount) {
    showToast("请至少启用一个识图引擎", "err");
    return;
  }

  if (state.currentEs) {
    state.currentEs.close();
    state.currentEs = null;
  }

  toggleEnginePopover(false);
  state.searching = true;
  state.engineResults = {};
  state.clues = [];
  state.jmCandidates = [];
  state.currentJobId = "";
  state.currentThumbUrl = "";
  state.verifyingIds.clear();
  state.prevScores.clear();
  $("startSearchBtn").disabled = true;
  $("startSearchLabel").textContent = "识图中...";
  setScanningVisual(true);
  $("jmResultsGrid").classList.add("hidden");
  $("jmEmptyState").classList.add("hidden");
  $("jmCountPill").textContent = "0";
  $("upstreamCountPill").textContent = "0";
  renderCluesChips([]);
  showJmSkeleton(true);
  renderEnginePillsStatus(true);
  setStepperStage("upstream", "提交图片中...");

  try {
    const hintAuthor = ($("hintAuthorInput")?.value || "").trim();
    const startRes = await ApiClient.startSearch({
      file: state.selectedFile,
      crop: cropper.getCropParams(),
      autoTrim: false,
      engines: state.activeEngines,
      sourceLabel: state.sourceLabel,
      searchMode: state.searchMode,
      hintAuthor,
    });
    state.currentJobId = startRes.job_id || "";
    state.currentThumbUrl = startRes.thumb_url || "";

    state.currentEs = ApiClient.streamSearch(startRes.job_id, {
      stage: (data) => {
        setStepperStage(data.stage, data.message || "");
      },
      engine_done: (res) => {
        state.engineResults[res.engine] = res;
        renderEnginePillsStatus(true);
        renderUpstreamView();
      },
      clues_ready: (data) => {
        state.clues = data.clues || [];
        renderCluesChips(state.clues);
      },
      jm_done: (data) => {
        renderJmCandidates(data.candidates || [], { wave: data.wave, is_final: data.is_final });
      },
      verify_progress: (prog) => {
        const msg = prog.status === "verified"
          ? `内页实锤：JM${prog.album_id} 第 ${prog.page_index} 页`
          : `第 3 波：核验 JM${prog.album_id} (${prog.scanned || 0}/${prog.total || "?"} 页)...`;
        setStepperStage("verify", msg);
      },
      complete: (payload) => {
        state.searching = false;
        setScanningVisual(false);
        $("startSearchBtn").disabled = false;
        $("startSearchLabel").textContent = "开始识图";
        renderEnginePillsStatus(false);
        setStepperStage("complete", `完成 · 命中 ${payload.jm_candidates?.length || 0} 个禁漫结果`);
        refreshHistory();
      },
      error: (errData) => {
        state.searching = false;
        setScanningVisual(false);
        showJmSkeleton(false);
        $("startSearchBtn").disabled = false;
        $("startSearchLabel").textContent = "开始识图";
        renderEnginePillsStatus(false);
        setStepperStage("complete", "搜索中断");
        showToast(errData.message || "搜索过程中出现错误", "err");
      },
      streamError: () => {
        if (state.searching) {
          state.searching = false;
          setScanningVisual(false);
          showJmSkeleton(false);
          $("startSearchBtn").disabled = false;
          $("startSearchLabel").textContent = "开始识图";
          renderEnginePillsStatus(false);
        }
      },
    });
  } catch (err) {
    state.searching = false;
    setScanningVisual(false);
    showJmSkeleton(false);
    $("startSearchBtn").disabled = false;
    $("startSearchLabel").textContent = "开始识图";
    renderEnginePillsStatus(false);
    showToast(`启动搜索失败: ${err.message}`, "err");
  }
}

async function runManualJmSearch(query) {
  const q = (query || $("manualJmInput").value || "").trim();
  if (!q) return;
  switchMainView("search");
  if (!state.workspaceOpen) {
    enterWorkspaceMode({ mode: state.selectedFile ? "cropper" : "manual", thumbUrl: state.currentThumbUrl });
  }
  switchResultTab("jm");
  showJmSkeleton(true);
  $("jmResultsGrid").classList.add("hidden");
  $("jmEmptyState").classList.add("hidden");
  setStepperStage("jm", `正在站内检索「${q}」...`);

  try {
    const res = await ApiClient.manualJmSearch(q, 1);
    renderJmCandidates(res.candidates || []);
    setStepperStage("complete", `站内搜索「${q}」命中 ${res.candidates?.length || 0} 条`);
  } catch (err) {
    showJmSkeleton(false);
    showToast(`站内搜索失败: ${err.message}`, "err");
  }
}

/* ---------------- History & Favorites ---------------- */

async function openHistoryRecord(id) {
  try {
    const rec = await ApiClient.getHistoryDetail(id);
    const payload = rec.payload || {};
    state.selectedFile = null;
    state.currentJobId = rec.id || "";
    state.currentThumbUrl = rec.thumb_path ? `/api/thumb/${encodeURIComponent(rec.thumb_path)}` : "";
    state.engineResults = {};
    for (const r of payload.engine_results || []) {
      state.engineResults[r.engine] = r;
    }
    state.clues = payload.clues || [];
    state.prevScores.clear();

    switchMainView("search");
    enterWorkspaceMode({ mode: "thumb", thumbUrl: state.currentThumbUrl });
    renderEnginePillsStatus(false);
    renderCluesChips(state.clues);
    renderUpstreamView();
    renderJmCandidates(payload.jm_candidates || []);
    switchResultTab("jm");
    setStepperStage("complete", `已载入历史存档 · ${formatRelativeTime(rec.created_at)}`);
  } catch (err) {
    showToast(`加载历史失败: ${err.message}`, "err");
  }
}

async function refreshHistory() {
  try {
    const res = await ApiClient.getHistory(60);
    state.historyList = res.items || [];
    renderHistoryGrid();
    updateBadges();
  } catch (_) {}
}

function renderHistoryGrid() {
  // 1. Render Landing Recent Wall (top 10 archival blocks)
  const landingSec = $("landingRecentSection");
  const landingGrid = $("landingRecentGrid");
  const landingCount = $("landingRecentCount");
  if (landingSec && landingGrid) {
    if (!state.historyList.length) {
      landingSec.classList.add("hidden");
      landingGrid.innerHTML = "";
    } else {
      landingSec.classList.remove("hidden");
      if (landingCount) landingCount.textContent = `· ${state.historyList.length}`;
      landingGrid.innerHTML = state.historyList
        .slice(0, 10)
        .map(
          (item, idx) => `
          <article class="recent-tile" style="--tile-idx:${idx};" data-history-id="${escapeHtml(item.id)}">
            <div class="recent-thumb-box">
              <img src="/api/thumb/${escapeHtml(item.thumb_path)}" loading="lazy" onerror="this.style.opacity='0.15';" />
            </div>
            <div class="recent-caption">
              <div class="recent-title" title="${escapeHtml(item.top_jm_title || item.source_label)}">${escapeHtml(item.top_jm_title || item.source_label || "识图记录")}</div>
              <div class="recent-sub" title="${escapeHtml(formatRelativeTime(item.created_at))}">${item.top_jm_id ? `JM${escapeHtml(item.top_jm_id)} · ` : ""}${item.jm_count} 条 · ${escapeHtml(formatCompactTime(item.created_at))}</div>
            </div>
          </article>`
        )
        .join("");

      landingGrid.querySelectorAll(".recent-tile").forEach((tile) => {
        tile.addEventListener("click", () => openHistoryRecord(tile.dataset.historyId));
      });
    }
  }

  // 2. Render Full History View Grid
  const grid = $("historyGrid");
  if (!grid) return;
  if (!state.historyList.length) {
    grid.innerHTML = `<div class="diag-placeholder" style="padding:48px;text-align:center;grid-column:1/-1;">暂无历史搜索记录</div>`;
    return;
  }
  grid.innerHTML = state.historyList
    .map(
      (item) => `
      <div class="history-card" data-history-id="${escapeHtml(item.id)}">
        <img class="history-thumb" src="/api/thumb/${escapeHtml(item.thumb_path)}" onerror="this.style.opacity='0.15';" />
        <div class="history-meta">
          <div class="history-title" title="${escapeHtml(item.top_jm_title || item.source_label)}">
            ${item.top_jm_id ? `JM${escapeHtml(item.top_jm_id)} · ${escapeHtml(item.top_jm_title || "")}` : escapeHtml(item.source_label || "识图记录")}
          </div>
          <div class="history-sub">
            禁漫命中 ${item.jm_count} 条 · 外站线索 ${item.upstream_count} 条
          </div>
          <div class="history-foot">
            <span class="history-sub">${escapeHtml(formatRelativeTime(item.created_at))}</span>
            <button type="button" class="btn btn-ghost btn-xs" data-del-history="${escapeHtml(item.id)}">删除</button>
          </div>
        </div>
      </div>`
    )
    .join("");

  grid.querySelectorAll("[data-del-history]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const id = btn.dataset.delHistory;
      await ApiClient.deleteHistory(id);
      await refreshHistory();
      showToast("已删除该历史记录");
    });
  });

  grid.querySelectorAll(".history-card").forEach((card) => {
    card.addEventListener("click", () => openHistoryRecord(card.dataset.historyId));
  });
}

async function refreshFavorites() {
  try {
    const res = await ApiClient.getFavorites();
    state.favoritesMap = new Map((res.items || []).map((it) => [String(it.album_id), it]));
    renderFavoritesGrid();
    updateBadges();
  } catch (_) {}
}

function renderFavoritesGrid() {
  const grid = $("favoritesGrid");
  const filter = ($("favFilterInput").value || "").trim().toLowerCase();
  const items = Array.from(state.favoritesMap.values()).filter((it) => {
    if (!filter) return true;
    return (
      String(it.album_id).includes(filter) ||
      (it.title || "").toLowerCase().includes(filter) ||
      (it.author || "").toLowerCase().includes(filter)
    );
  });

  if (!items.length) {
    grid.innerHTML = `<div class="diag-placeholder" style="padding:48px;text-align:center;grid-column:1/-1;">暂无收藏车牌，可在搜索结果卡片右上角点击书签收藏</div>`;
    return;
  }

  const pseudoCandidates = items.map((it) => ({
    ...it,
    score: 0,
    match_reasons: [],
    is_favorite: true,
  }));
  grid.innerHTML = pseudoCandidates.map((c, idx) => buildJmCardHtml(c, true, idx, false)).join("");
  bindJmCardEvents(grid, pseudoCandidates);
}

function updateBadges() {
  const hBadge = $("historyBadge");
  const fBadge = $("favoritesBadge");
  hBadge.textContent = String(state.historyList.length);
  hBadge.classList.toggle("hidden", state.historyList.length === 0);
  fBadge.textContent = String(state.favoritesMap.size);
  fBadge.classList.toggle("hidden", state.favoritesMap.size === 0);
}

/* ---------------- Settings & Diagnostics ---------------- */

function updateProxyIndicator(cfg) {
  const pill = $("proxyIndicator");
  if (!pill) return;
  pill.classList.remove("is-proxy", "is-direct");
  if (cfg.effective_proxy) {
    pill.classList.add("is-proxy");
    pill.title = `当前生效代理: ${cfg.effective_proxy}`;
    pill.querySelector(".proxy-label").textContent = "代理已连接";
  } else {
    pill.classList.add("is-direct");
    pill.title = "当前为直连模式（未检测到有效代理）";
    pill.querySelector(".proxy-label").textContent = "直连模式";
  }
}

function updateSearchModeSwitch() {
  document.querySelectorAll("#searchModeSwitch .mode-pill").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.mode === state.searchMode);
  });
  renderEnginePillsStatus(state.searching);
}

function populateSettingsForm(cfg) {
  $("cfgProxyMode").value = cfg.proxy_mode || "system";
  $("cfgCustomProxy").value = cfg.custom_proxy || "";
  $("cfgJmUseProxy").checked = Boolean(cfg.jm_use_proxy);
  $("cfgVlmProvider").value = cfg.vlm_provider || "openai";
  $("cfgVlmBaseUrl").value = cfg.vlm_base_url || "https://api.openai.com/v1";
  $("cfgVlmApiKey").value = cfg.vlm_api_key || "";
  $("cfgVlmModel").value = cfg.vlm_model || "gpt-4o-mini";
  if ($("cfgVlmFallbackModel")) $("cfgVlmFallbackModel").value = cfg.vlm_fallback_model || "";
  if ($("cfgVlmSystemPrompt")) $("cfgVlmSystemPrompt").value = cfg.vlm_system_prompt || "";
  $("cfgSaucenaoKey").value = cfg.saucenao_api_key || "";
  $("cfgEhentaiCookies").value = cfg.ehentai_cookies || "";
  $("cfgUseExhentai").checked = Boolean(cfg.use_exhentai);
  $("cfgBrowserExe").value = cfg.browser_executable || "";
  $("cfgSearchMode").value = cfg.search_mode || "deep";
  $("cfgCopyFormat").value = cfg.copy_format || "digits";
  $("cfgJmWebBase").value = cfg.jm_web_base || "https://18comic.vip";
  $("cfgJmDomains").value = (cfg.jm_domains || []).join("\n");
  $("cfgTimeout").value = cfg.request_timeout || 25;
  $("cfgEnablePageVerify").checked = cfg.enable_page_verify !== false;
  $("cfgGroupAltVersions").checked = cfg.group_alt_versions !== false;

  const detected = cfg.detected_system_proxy;
  $("detectedProxyHint").textContent = detected
    ? `当前检测到系统代理: ${detected}`
    : "当前未检测到系统环境变量或 Windows 系统代理";
}

let wd14PollTimer = null;

async function refreshWd14ModelStatus() {
  const hint = $("wd14StatusHint");
  const btn = $("wd14DownloadBtn");
  const prog = $("wd14ProgressText");
  if (!hint || !btn) return;
  try {
    const st = await ApiClient.getWd14Status();
    if (st.installed) {
      hint.textContent = `已安装 ${st.model_id} (${st.size_mb} MB)，离线角色识图已激活`;
      btn.textContent = "模型已就绪 ✓";
      btn.disabled = true;
      prog.textContent = "";
      if (wd14PollTimer) {
        clearInterval(wd14PollTimer);
        wd14PollTimer = null;
      }
      return;
    }
    if (st.downloading) {
      hint.textContent = "正在从 HuggingFace / 国内镜像后台下载 WD14 ONNX 模型...";
      btn.textContent = "下载中...";
      btn.disabled = true;
      prog.textContent = `${st.progress_pct || 0}% (${st.downloaded_mb || 0} / ${st.total_mb || 361} MB)`;
      if (!wd14PollTimer) {
        wd14PollTimer = setInterval(refreshWd14ModelStatus, 1200);
      }
      return;
    }
    if (st.error) {
      hint.textContent = `上次下载失败: ${st.error}`;
    } else {
      hint.textContent = "尚未下载（设置好代理后点击下方按钮即可后台自动拉取）";
    }
    btn.textContent = "一键下载 (~361MB)";
    btn.disabled = false;
    prog.textContent = "";
    if (wd14PollTimer) {
      clearInterval(wd14PollTimer);
      wd14PollTimer = null;
    }
  } catch (_) {}
}

async function triggerWd14Download() {
  try {
    await ApiClient.startWd14Download();
    await refreshWd14ModelStatus();
    if (!wd14PollTimer) {
      wd14PollTimer = setInterval(refreshWd14ModelStatus, 1200);
    }
    showToast("已启动后台下载 WD14 角色模型", "ok");
  } catch (err) {
    showToast(`启动下载失败: ${err.message}`, "err");
  }
}

async function triggerExhentaiLoginCookies() {
  const btn = $("ehLoginCookieBtn");
  const hint = $("ehLoginCookieHint");
  if (!btn) return;
  btn.disabled = true;
  if (hint) {
    hint.textContent = "正在打开本机浏览器，请登录 E-Hentai 账号（登录完成后会自动关闭并回填）...";
  }
  try {
    const opts = {
      browser_executable: $("cfgBrowserExe") ? $("cfgBrowserExe").value.trim() : "",
      proxy_mode: $("cfgProxyMode") ? $("cfgProxyMode").value : undefined,
      custom_proxy: $("cfgCustomProxy") ? $("cfgCustomProxy").value.trim() : undefined,
    };
    const res = await ApiClient.captureExhentaiCookies(opts);
    if (res && res.ok) {
      if (res.config) {
        state.config = res.config;
        $("cfgEhentaiCookies").value = res.config.ehentai_cookies || "";
        $("cfgUseExhentai").checked = Boolean(res.config.use_exhentai);
      }
      if (hint) hint.textContent = res.message || "已获取 Cookie";
      showToast(res.message || "已获取并保存 E站 Cookie", "ok");
    } else {
      const msg = (res && res.message) || "未获取到 Cookie";
      if (hint) hint.textContent = msg;
      showToast(msg, "err");
    }
  } catch (err) {
    const msg = err && err.message ? err.message : String(err);
    if (hint) hint.textContent = `获取失败: ${msg}`;
    showToast(`获取 E站 Cookie 失败: ${msg}`, "err");
  } finally {
    btn.disabled = false;
  }
}

function extractEhentaiCookiesClient(raw) {
  const text = String(raw || "").trim();
  if (!text) return null;
  const allowed = new Set(["ipb_member_id", "ipb_pass_hash", "igneous"]);
  const chosen = {};
  const record = (name, val, domain = "") => {
    if (!allowed.has(name)) return;
    const cleanVal = String(val || "").trim().replace(/^['"]+|['"]+$/g, "");
    if (!cleanVal || /\s|;/.test(cleanVal)) return;
    const isEx = String(domain || "").toLowerCase().includes("exhentai.org");
    const low = cleanVal.toLowerCase();
    const prio = (isEx && low !== "mystery") ? 2 : (low !== "mystery" ? 1 : 0);
    if (!chosen[name] || prio > chosen[name].prio) {
      chosen[name] = { prio, val: cleanVal };
    }
  };

  let parsedJson = false;
  if (text.startsWith("[") || text.startsWith("{")) {
    try {
      let data = JSON.parse(text);
      if (data && !Array.isArray(data) && Array.isArray(data.cookies)) data = data.cookies;
      if (Array.isArray(data)) {
        data.forEach((item) => {
          if (item && typeof item === "object") record(item.name, item.value, item.domain || "");
        });
        parsedJson = Object.keys(chosen).length > 0;
      }
    } catch (_) {}
  }

  if (!parsedJson && text.includes("\t")) {
    text.split(/\r?\n/).forEach((line) => {
      if (!line.includes("\t")) return;
      const cols = line.split("\t").map((s) => s.trim());
      if (cols.length >= 2 && allowed.has(cols[0])) {
        record(cols[0], cols[1], cols[2] || "");
      }
    });
  }

  if (!chosen.ipb_member_id || !chosen.ipb_pass_hash) {
    let cleaned = text.replace(/[\^\\]\r?\n/g, " ");
    if (/^\s*curl\b/i.test(cleaned) && (cleaned.includes('^"') || cleaned.includes("^&") || cleaned.includes("^^"))) {
      cleaned = cleaned.replace(/\^(["&%^;=<>|])/g, "$1");
    }
    const kvRe = /(?:^|[^A-Za-z0-9_])(ipb_member_id|ipb_pass_hash|igneous)\s*=\s*([^;\s'"\\^,\r\n]+)/g;
    let m;
    while ((m = kvRe.exec(cleaned)) !== null) {
      record(m[1], m[2], "");
    }
  }

  if (!chosen.ipb_member_id || !chosen.ipb_pass_hash) return null;
  const parts = [
    `ipb_member_id=${chosen.ipb_member_id.val}`,
    `ipb_pass_hash=${chosen.ipb_pass_hash.val}`,
  ];
  const ig = chosen.igneous ? chosen.igneous.val : "";
  if (ig) parts.push(`igneous=${ig}`);
  return {
    header: parts.join("; "),
    hasExhentai: Boolean(ig && ig.toLowerCase() !== "mystery"),
  };
}

function normalizeEhentaiCookiesInput() {
  const el = $("cfgEhentaiCookies");
  if (!el) return;
  const raw = el.value.trim();
  if (!raw) return;
  const parsed = extractEhentaiCookiesClient(raw);
  if (parsed && parsed.header !== raw) {
    el.value = parsed.header;
    if (parsed.hasExhentai && $("cfgUseExhentai")) {
      $("cfgUseExhentai").checked = true;
    }
    showToast(
      parsed.hasExhentai
        ? "已自动提取 ExHentai (里站) Cookie 并勾选里站"
        : "已自动提取 E-Hentai 基础 Cookie",
      "ok"
    );
  }
}

async function copyExhentaiSyncUrl() {
  const url = `${window.location.origin}/api/ehentai/import-cookies`;
  await copyTextSafe(url);
  showToast("已复制插件同步地址，可粘贴到 Chrome 扩展一键导入", "ok");
}

function openSettings() {
  toggleEnginePopover(false);
  if (state.config) populateSettingsForm(state.config);
  $("settingsBackdrop").classList.add("is-open");
  $("settingsDrawer").classList.add("is-open");
  refreshWd14ModelStatus();
  ApiClient.getConfig()
    .then((cfg) => {
      state.config = cfg;
      if ($("settingsDrawer").classList.contains("is-open")) {
        populateSettingsForm(cfg);
      }
    })
    .catch(() => {});
}

function closeSettings() {
  $("settingsBackdrop").classList.remove("is-open");
  $("settingsDrawer").classList.remove("is-open");
  if (wd14PollTimer) {
    clearInterval(wd14PollTimer);
    wd14PollTimer = null;
  }
}

async function saveSettings() {
  const btn = $("saveSettingsBtn");
  btn.disabled = true;
  try {
    const patch = {
      proxy_mode: $("cfgProxyMode").value,
      custom_proxy: $("cfgCustomProxy").value.trim(),
      jm_use_proxy: $("cfgJmUseProxy").checked,
      vlm_provider: $("cfgVlmProvider").value,
      vlm_base_url: $("cfgVlmBaseUrl").value.trim(),
      vlm_api_key: $("cfgVlmApiKey").value.trim(),
      vlm_model: $("cfgVlmModel").value.trim(),
      vlm_fallback_model: $("cfgVlmFallbackModel") ? $("cfgVlmFallbackModel").value.trim() : "",
      vlm_system_prompt: $("cfgVlmSystemPrompt") ? $("cfgVlmSystemPrompt").value.trim() : "",
      saucenao_api_key: $("cfgSaucenaoKey").value.trim(),
      ehentai_cookies: $("cfgEhentaiCookies").value.trim(),
      use_exhentai: $("cfgUseExhentai").checked,
      browser_executable: $("cfgBrowserExe").value.trim(),
      search_mode: $("cfgSearchMode").value,
      copy_format: $("cfgCopyFormat").value,
      jm_web_base: $("cfgJmWebBase").value.trim(),
      jm_domains: $("cfgJmDomains").value,
      request_timeout: Number($("cfgTimeout").value || 25),
      enable_page_verify: $("cfgEnablePageVerify").checked,
      group_alt_versions: $("cfgGroupAltVersions").checked,
      engines: state.activeEngines,
    };
    const updated = await ApiClient.saveConfig(patch);
    state.config = updated;
    state.searchMode = updated.search_mode || "deep";
    updateSearchModeSwitch();
    updateProxyIndicator(updated);
    populateSettingsForm(updated);
    if (state.jmCandidates.length) renderJmCandidates(state.jmCandidates);
    showToast("设置已保存", "ok");
    closeSettings();
  } catch (err) {
    showToast(`保存设置失败: ${err.message}`, "err");
  } finally {
    btn.disabled = false;
  }
}

async function runConnectivityTest() {
  const btn = $("testConnBtn");
  const box = $("diagResults");
  btn.disabled = true;
  btn.textContent = "测试中...";
  box.innerHTML = `<div class="diag-placeholder">正在并发探测禁漫与识图站连通性...</div>`;
  try {
    const res = await ApiClient.testConnection();
    box.innerHTML = (res.services || [])
      .map(
        (s) => `
        <div class="diag-row">
          <span>${escapeHtml(s.name)}</span>
          <span style="color:${s.ok ? "var(--ok)" : "var(--err)"};font-family:var(--font-mono);font-size:11.5px;">
            ${s.ok ? "✓" : "✕"} ${escapeHtml(s.message)} (${s.latency_ms}ms)
          </span>
        </div>`
      )
      .join("");
  } catch (err) {
    box.innerHTML = `<div class="diag-placeholder" style="color:var(--err);">测试失败: ${escapeHtml(err.message)}</div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "立即测试";
  }
}

/* ---------------- View Switching, Lightbox & Compare Modal ---------------- */

function switchMainView(viewName) {
  runWithViewTransition(() => {
    document.querySelectorAll(".top-nav .nav-tab[data-view]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === viewName);
    });
    document.querySelectorAll(".main-content > .view").forEach((v) => {
      v.classList.toggle("active", v.id === `view-${viewName}`);
    });
  });
  if (viewName === "history") refreshHistory();
  if (viewName === "favorites") refreshFavorites();
}

function switchResultTab(tabName) {
  runWithViewTransition(() => {
    document.querySelectorAll(".tab-btn[data-tab]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-pane").forEach((pane) => {
      pane.classList.toggle("active", pane.id === `tab-${tabName}`);
    });
  });
}

function openLightbox(src, sourceEl = null) {
  if (!src) return;
  const modal = $("lightboxModal");
  const targetImg = $("lightboxImg");
  const canMorph = Boolean(
    sourceEl && document.contains(sourceEl) && typeof document.startViewTransition === "function" && !prefersReducedMotion()
  );
  targetImg.src = src;
  if (!canMorph) {
    state.lastHeroSource = null;
    modal.classList.add("is-open");
    return;
  }
  state.lastHeroSource = sourceEl;
  sourceEl.style.viewTransitionName = "hero-cover";
  const vt = document.startViewTransition(() => {
    sourceEl.style.viewTransitionName = "";
    targetImg.style.viewTransitionName = "hero-cover";
    modal.classList.add("is-open");
  });
  vt.ready.catch(() => {});
  vt.finished.catch(() => {}).finally(() => {
    sourceEl.style.viewTransitionName = "";
    targetImg.style.viewTransitionName = "";
  });
}

function closeLightbox() {
  const modal = $("lightboxModal");
  if (!modal.classList.contains("is-open")) return;
  const targetImg = $("lightboxImg");
  const sourceEl = state.lastHeroSource && document.contains(state.lastHeroSource) ? state.lastHeroSource : null;
  state.lastHeroSource = null;
  if (sourceEl && typeof document.startViewTransition === "function" && !prefersReducedMotion()) {
    targetImg.style.viewTransitionName = "hero-cover";
    const vt = document.startViewTransition(() => {
      targetImg.style.viewTransitionName = "";
      modal.classList.remove("is-open");
      sourceEl.style.viewTransitionName = "hero-cover";
    });
    vt.ready.catch(() => {});
    vt.finished.catch(() => {}).finally(() => {
      sourceEl.style.viewTransitionName = "";
      targetImg.style.viewTransitionName = "";
      if (!modal.classList.contains("is-open")) targetImg.src = "";
    });
    return;
  }
  modal.classList.remove("is-open");
  setTimeout(() => {
    if (!modal.classList.contains("is-open")) {
      targetImg.src = "";
    }
  }, 240);
}

function setCompareMode(mode) {
  const isCurtain = mode === "curtain";
  $("compareSideGrid").classList.toggle("hidden", isCurtain);
  $("compareCurtainPane").classList.toggle("hidden", !isCurtain);
  document.querySelectorAll("#compareModeSwitch .compare-mode-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.compareMode === (isCurtain ? "curtain" : "side"));
  });
}

function openCompareModal(cand, sourceEl = null) {
  const pm = cand?.page_match;
  if (!pm || !pm.match_thumb_url) return;
  const methodNames = { visual: "SIFT/ORB 几何实锤", ocr: "画面台词实锤", vlm: "VLM 视觉确认" };
  $("compareTitle").textContent = `JM${cand.album_id} · ${methodNames[pm.method] || "内页对照"}`;
  $("compareSubtitle").textContent = `第 ${pm.page_index} / ${pm.total_pages || "?"} 页 · 内点 ${pm.inliers || 0} · 置信度 ${Number(pm.confidence || 0).toFixed(1)}%${pm.note ? ` · ${pm.note}` : ""}`;
  $("compareTargetLabel").textContent = `JM${cand.album_id} 第 ${pm.page_index} 页`;
  $("compareCurtainTargetLabel").textContent = `右侧：JM${cand.album_id} 第 ${pm.page_index} 页 →`;
  const qSrc = state.currentThumbUrl || cand.cover_url || "";
  $("compareQueryImg").src = qSrc;
  $("comparePageImg").src = pm.match_thumb_url;
  $("compareCurtainBase").src = pm.match_thumb_url;
  $("compareCurtainTop").src = qSrc;
  const stage = $("compareCurtainStage");
  if (stage) stage.style.setProperty("--curtain", "50%");
  const slider = $("compareCurtainSlider");
  if (slider) slider.value = "50";
  setCompareMode("side");

  const modal = $("compareModal");
  const canMorph = Boolean(
    sourceEl && document.contains(sourceEl) && typeof document.startViewTransition === "function" && !prefersReducedMotion()
  );
  if (canMorph) {
    const targetImg = $("comparePageImg");
    sourceEl.style.viewTransitionName = "hero-cover";
    const vt = document.startViewTransition(() => {
      sourceEl.style.viewTransitionName = "";
      targetImg.style.viewTransitionName = "hero-cover";
      modal.classList.add("is-open");
    });
    vt.ready.catch(() => {});
    vt.finished.catch(() => {}).finally(() => {
      sourceEl.style.viewTransitionName = "";
      targetImg.style.viewTransitionName = "";
    });
  } else {
    modal.classList.add("is-open");
  }
}

function closeCompareModal() {
  const modal = $("compareModal");
  if (!modal.classList.contains("is-open")) return;
  modal.classList.remove("is-open");
  setTimeout(() => {
    if (!modal.classList.contains("is-open")) {
      $("compareQueryImg").src = "";
      $("comparePageImg").src = "";
      $("compareCurtainBase").src = "";
      $("compareCurtainTop").src = "";
    }
  }, 240);
}

/* ---------------- Raycast Command Palette (Ctrl+K) ---------------- */

let cmdItems = [];
let cmdSelectedIdx = 0;

function buildCommandCatalog(queryRaw) {
  const q = (queryRaw || "").trim();
  const base = [
    { group: "主题", title: "切换为 Paper Gallery 纸本浅色画廊", hint: "Light", action: () => runWithViewTransition(() => applyTheme("light")) },
    { group: "主题", title: "切换为 Darkroom 暗房深色画廊", hint: "Dark", action: () => runWithViewTransition(() => applyTheme("dark")) },
    { group: "画廊", title: "封面尺寸：紧凑高密度视图 (175px)", hint: "Compact", action: () => applyCoverScale(175) },
    { group: "画廊", title: "封面尺寸：标准画廊视图 (200px)", hint: "Standard", action: () => applyCoverScale(200) },
    { group: "画廊", title: "封面尺寸：大封面精选视图 (265px)", hint: "Large", action: () => applyCoverScale(265) },
    { group: "模式", title: "切换为「深度冗余」3 波搜索", hint: "Deep", action: () => { state.searchMode = "deep"; updateSearchModeSwitch(); ApiClient.saveConfig({ search_mode: "deep" }).catch(() => {}); } },
    { group: "模式", title: "切换为「极速」单波并发搜索", hint: "Fast", action: () => { state.searchMode = "fast"; updateSearchModeSwitch(); ApiClient.saveConfig({ search_mode: "fast" }).catch(() => {}); } },
    { group: "导航", title: "前往「首页画廊」", hint: "Home", action: () => { switchMainView("search"); returnToLandingMode(); } },
    { group: "导航", title: "前往「搜索历史」", hint: "History", action: () => switchMainView("history") },
    { group: "导航", title: "前往「车牌收藏夹」", hint: "Favorites", action: () => switchMainView("favorites") },
    { group: "工具", title: "打开设置与网络 / WD14 模型面板", hint: "Settings", action: () => openSettings() },
    { group: "工具", title: "立即运行全引擎连通性诊断", hint: "Test", action: () => { openSettings(); runConnectivityTest(); } },
  ];
  if (state.selectedFile && !state.searching) {
    base.unshift({ group: "执行", title: "立即开始当前截图识图 (Ctrl+Enter)", hint: "Run", action: () => runImageSearch() });
  }
  if (state.selectedFile) {
    base.push({ group: "画布", title: "自动去黑边 / 手机阅读器边框", hint: "Trim", action: () => handleAutoTrim() });
  }
  for (const [eng, label] of Object.entries(ENGINE_LABELS)) {
    const on = Boolean(state.activeEngines[eng]);
    base.push({
      group: "引擎",
      title: `${on ? "关闭" : "启用"}引擎：${label}`,
      hint: on ? "ON" : "OFF",
      action: () => {
        state.activeEngines[eng] = !state.activeEngines[eng];
        renderEnginePillsStatus(state.searching);
        ApiClient.saveConfig({ engines: state.activeEngines }).catch(() => {});
      },
    });
  }

  const ql = q.toLowerCase();
  const filtered = ql
    ? base.filter((it) => it.title.toLowerCase().includes(ql) || it.group.toLowerCase().includes(ql) || it.hint.toLowerCase().includes(ql))
    : base;

  if (q) {
    filtered.unshift({
      group: "直搜",
      title: `在禁漫站内直接搜索：「${q}」`,
      hint: "Enter",
      action: () => {
        $("manualJmInput").value = q;
        runManualJmSearch(q);
      },
    });
  }
  return filtered;
}

function renderCmdPaletteList() {
  const listEl = $("cmdPaletteList");
  const q = $("cmdPaletteInput")?.value || "";
  cmdItems = buildCommandCatalog(q);
  if (cmdSelectedIdx >= cmdItems.length) cmdSelectedIdx = Math.max(0, cmdItems.length - 1);
  if (!cmdItems.length) {
    listEl.innerHTML = `<div class="diag-placeholder" style="padding:18px;text-align:center;">无匹配命令</div>`;
    return;
  }
  listEl.innerHTML = cmdItems
    .map(
      (it, idx) => `
      <button type="button" class="cmd-item ${idx === cmdSelectedIdx ? "is-selected" : ""}" data-cmd-idx="${idx}">
        <span class="cmd-item-main">
          <span class="cmd-item-group">${escapeHtml(it.group)}</span>
          <span class="cmd-item-title">${escapeHtml(it.title)}</span>
        </span>
        <span class="cmd-item-hint">${escapeHtml(it.hint)}</span>
      </button>`
    )
    .join("");
  listEl.querySelectorAll(".cmd-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.dataset.cmdIdx);
      const chosen = cmdItems[idx];
      closeCmdPalette();
      if (chosen) chosen.action();
    });
  });
}

function openCmdPalette() {
  toggleEnginePopover(false);
  const modal = $("cmdPaletteModal");
  if (!modal) return;
  cmdSelectedIdx = 0;
  const input = $("cmdPaletteInput");
  if (input) input.value = "";
  renderCmdPaletteList();
  modal.classList.add("is-open");
  requestAnimationFrame(() => input && input.focus());
}

function closeCmdPalette() {
  const modal = $("cmdPaletteModal");
  if (modal) modal.classList.remove("is-open");
}

/* ---------------- Bootstrap ---------------- */

async function initApp() {
  let savedTheme = "light";
  try {
    const raw = localStorage.getItem("jm_lens_theme");
    if (THEME_ORDER.includes(raw)) savedTheme = raw;
  } catch (_) {}
  applyTheme(savedTheme);

  let savedScale = 200;
  try {
    const rawScale = Number(localStorage.getItem("jm_lens_card_scale"));
    if (rawScale >= 165 && rawScale <= 285) savedScale = rawScale;
  } catch (_) {}
  applyCoverScale(savedScale);

  const themeBtn = $("themeToggleBtn");
  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const cur = document.documentElement.dataset.theme || "light";
      const next = cur === "dark" ? "light" : "dark";
      runWithViewTransition(() => applyTheme(next));
    });
  }

  cropper = new ImageCropper($("cropCanvas"), (size) => {
    $("cropSizeBadge").textContent = size.w > 0 ? `${size.w} × ${size.h}` : "";
  });

  // Topbar Brand & Navigation
  $("brandHomeBtn").addEventListener("click", () => {
    switchMainView("search");
    returnToLandingMode();
  });
  document.querySelectorAll(".top-nav .nav-tab[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => switchMainView(btn.dataset.view));
  });
  $("backToLandingBtn").addEventListener("click", returnToLandingMode);
  $("landingViewAllHistoryBtn").addEventListener("click", () => switchMainView("history"));
  $("uploadNewBtn").addEventListener("click", () => $("fileInput").click());
  $("dismissStatusBtn").addEventListener("click", () => $("statusIsland").classList.add("hidden"));

  // Engine Popover
  $("enginePopoverBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    toggleEnginePopover();
  });
  $("specimenEngineSummary").addEventListener("click", (e) => {
    e.stopPropagation();
    toggleEnginePopover();
  });
  $("popoverSettingsLink").addEventListener("click", openSettings);
  document.addEventListener("click", (e) => {
    const pop = $("enginePopover");
    if (
      pop &&
      pop.classList.contains("is-open") &&
      !pop.contains(e.target) &&
      !$("enginePopoverBtn").contains(e.target) &&
      !$("specimenEngineSummary").contains(e.target)
    ) {
      toggleEnginePopover(false);
    }
  });

  // Cover Scale Slider
  $("coverScaleSlider").addEventListener("input", (e) => {
    applyCoverScale(e.target.value);
  });

  // Result tabs & upstream filter chips
  document.querySelectorAll(".tab-btn[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchResultTab(btn.dataset.tab));
  });
  document.querySelectorAll("#upstreamFilters .filter-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.upstreamFilter = btn.dataset.filter;
      document.querySelectorAll("#upstreamFilters .filter-chip").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      renderUpstreamView();
    });
  });

  // File & URL input
  $("chooseFileArea").addEventListener("click", (e) => {
    if (e.target.closest("button")) return;
    $("fileInput").click();
  });
  $("pickFileBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    $("fileInput").click();
  });
  $("toggleUrlBarBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    const row = $("urlLoaderRow");
    row.classList.toggle("hidden");
    if (!row.classList.contains("hidden")) {
      $("imageUrlInput").focus();
    }
  });
  $("fileInput").addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    if (file) {
      switchMainView("search");
      loadBlobIntoCropper(file, file.name);
    }
    e.target.value = "";
  });

  $("loadUrlBtn").addEventListener("click", () => loadRemoteImageUrl($("imageUrlInput").value));
  $("imageUrlInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadRemoteImageUrl($("imageUrlInput").value);
  });

  // Omnibox (smart URL vs manual JM search)
  const omniInput = $("manualJmInput");
  const omniGoBtn = $("manualJmBtn");
  const handleOmniSubmit = () => {
    const val = omniInput.value.trim();
    if (!val) return;
    if (/^https?:\/\//i.test(val)) {
      omniInput.value = "";
      omniGoBtn.classList.add("hidden");
      switchMainView("search");
      loadRemoteImageUrl(val);
    } else {
      runManualJmSearch(val);
    }
  };
  omniInput.addEventListener("input", () => {
    omniGoBtn.classList.toggle("hidden", !omniInput.value.trim());
  });
  omniInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      handleOmniSubmit();
    }
  });
  omniGoBtn.addEventListener("click", handleOmniSubmit);

  // Cropper actions
  $("autoTrimBtn").addEventListener("click", handleAutoTrim);
  $("resetCropBtn").addEventListener("click", () => cropper.resetCrop());
  $("clearImageBtn").addEventListener("click", () => $("fileInput").click());

  // Engine pills toggle
  document.querySelectorAll("#enginePills .engine-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      const eng = pill.dataset.engine;
      state.activeEngines[eng] = !state.activeEngines[eng];
      renderEnginePillsStatus(state.searching);
      ApiClient.saveConfig({ engines: state.activeEngines }).catch(() => {});
    });
  });

  // Search mode switch
  document.querySelectorAll("#searchModeSwitch .mode-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.searchMode = btn.dataset.mode === "fast" ? "fast" : "deep";
      updateSearchModeSwitch();
      ApiClient.saveConfig({ search_mode: state.searchMode }).catch(() => {});
    });
  });

  // Search CTA
  $("startSearchBtn").addEventListener("click", runImageSearch);

  // History & Favorites controls
  $("clearHistoryBtn").addEventListener("click", async () => {
    if (!state.historyList.length) return;
    await ApiClient.clearHistory();
    await refreshHistory();
    showToast("已清空全部搜索历史");
  });
  $("favFilterInput").addEventListener("input", renderFavoritesGrid);

  // Settings drawer
  $("openSettingsBtn").addEventListener("click", openSettings);
  $("closeSettingsBtn").addEventListener("click", closeSettings);
  $("settingsBackdrop").addEventListener("click", closeSettings);
  $("saveSettingsBtn").addEventListener("click", saveSettings);
  $("testConnBtn").addEventListener("click", runConnectivityTest);
  if ($("wd14DownloadBtn")) $("wd14DownloadBtn").addEventListener("click", triggerWd14Download);
  if ($("ehLoginCookieBtn")) $("ehLoginCookieBtn").addEventListener("click", triggerExhentaiLoginCookies);
  if ($("copyEhSyncUrlBtn")) $("copyEhSyncUrlBtn").addEventListener("click", copyExhentaiSyncUrl);
  if ($("cfgEhentaiCookies")) {
    $("cfgEhentaiCookies").addEventListener("paste", () => setTimeout(normalizeEhentaiCookiesInput, 0));
    $("cfgEhentaiCookies").addEventListener("blur", normalizeEhentaiCookiesInput);
  }

  // Lightbox & Compare Modal
  $("specimenThumbBox").addEventListener("click", () => {
    const src = $("specimenThumbImg").src;
    if (src) openLightbox(src, $("specimenThumbImg"));
  });
  $("closeLightboxBtn").addEventListener("click", closeLightbox);
  $("lightboxModal").addEventListener("click", (e) => {
    if (e.target === $("lightboxModal")) closeLightbox();
  });
  $("closeCompareBtn").addEventListener("click", closeCompareModal);
  $("compareModal").addEventListener("click", (e) => {
    if (e.target === $("compareModal")) closeCompareModal();
  });
  document.querySelectorAll("#compareModeSwitch .compare-mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => setCompareMode(btn.dataset.compareMode));
  });
  if ($("compareCurtainSlider")) {
    $("compareCurtainSlider").addEventListener("input", (e) => {
      const stage = $("compareCurtainStage");
      if (stage) stage.style.setProperty("--curtain", `${e.target.value}%`);
    });
  }

  // Global clipboard paste (Ctrl+V — skip when typing text URL unless image data is on clipboard)
  window.addEventListener("paste", (e) => {
    const items = e.clipboardData?.items || [];
    for (const item of items) {
      if (item.type && item.type.startsWith("image/")) {
        const blob = item.getAsFile();
        if (blob) {
          e.preventDefault();
          switchMainView("search");
          loadBlobIntoCropper(blob, "剪贴板截图");
          showToast("已从剪贴板载入截图", "ok");
          return;
        }
      }
    }
  });

  // Global Drag & Drop
  let dragDepth = 0;
  window.addEventListener("dragenter", (e) => {
    if (e.dataTransfer?.types?.includes("Files")) {
      e.preventDefault();
      dragDepth++;
      $("dropOverlay").classList.add("is-open");
    }
  });
  window.addEventListener("dragover", (e) => {
    if (e.dataTransfer?.types?.includes("Files")) e.preventDefault();
  });
  window.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) $("dropOverlay").classList.remove("is-open");
  });
  window.addEventListener("drop", (e) => {
    e.preventDefault();
    dragDepth = 0;
    $("dropOverlay").classList.remove("is-open");
    const file = e.dataTransfer?.files?.[0];
    if (file && file.type.startsWith("image/")) {
      switchMainView("search");
      loadBlobIntoCropper(file, file.name);
    } else if (file) {
      showToast("请拖入图片文件 (JPG / PNG / WebP)", "err");
    }
  });

  // Command Palette
  $("openCmdPaletteBtn").addEventListener("click", openCmdPalette);
  $("cmdPaletteModal").addEventListener("click", (e) => {
    if (e.target === $("cmdPaletteModal")) closeCmdPalette();
  });
  $("cmdPaletteInput").addEventListener("input", () => {
    cmdSelectedIdx = 0;
    renderCmdPaletteList();
  });
  $("cmdPaletteInput").addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (cmdItems.length) {
        cmdSelectedIdx = (cmdSelectedIdx + 1) % cmdItems.length;
        renderCmdPaletteList();
      }
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (cmdItems.length) {
        cmdSelectedIdx = (cmdSelectedIdx - 1 + cmdItems.length) % cmdItems.length;
        renderCmdPaletteList();
      }
    } else if (e.key === "Enter") {
      e.preventDefault();
      const chosen = cmdItems[cmdSelectedIdx];
      closeCmdPalette();
      if (chosen) chosen.action();
    }
  });

  // Keyboard shortcuts
  window.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if ($("cmdPaletteModal")?.classList.contains("is-open")) {
        closeCmdPalette();
      } else {
        openCmdPalette();
      }
      return;
    }
    if (e.key === "Escape") {
      toggleEnginePopover(false);
      closeCmdPalette();
      closeLightbox();
      closeCompareModal();
      closeSettings();
    }
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && state.selectedFile && !state.searching) {
      runImageSearch();
    }
  });

  // Load initial data
  try {
    const cfg = await ApiClient.getConfig();
    state.config = cfg;
    if (cfg.engines) state.activeEngines = { ...state.activeEngines, ...cfg.engines };
    state.searchMode = cfg.search_mode || "deep";
    updateSearchModeSwitch();
    updateProxyIndicator(cfg);
    renderEnginePillsStatus(false);
  } catch (err) {
    showToast(`读取配置失败: ${err.message}`, "err");
  }

  await Promise.all([refreshHistory(), refreshFavorites()]);
}

window.addEventListener("DOMContentLoaded", initApp);
