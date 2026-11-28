/* Interactive Canvas Image Cropper with 8-handle resize & normalized coordinates */

class ImageCropper {
  constructor(canvas, onChange) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.onChange = onChange || (() => {});
    this.img = null;
    this.crop = { x: 0, y: 0, w: 1, h: 1 };
    this.drawRect = { x: 0, y: 0, w: 0, h: 0 };
    this.dragMode = null;
    this.dragStart = { x: 0, y: 0 };
    this.cropStart = null;

    this._bindEvents();
    this._resizeObserver = new ResizeObserver(() => this.render());
    this._resizeObserver.observe(this.canvas.parentElement);
  }

  setImage(imgEl) {
    this.img = imgEl;
    this.resetCrop();
  }

  clear() {
    this.img = null;
    this.crop = { x: 0, y: 0, w: 1, h: 1 };
    this.render();
  }

  resetCrop() {
    this.crop = { x: 0, y: 0, w: 1, h: 1 };
    this.render();
    this._emitChange();
  }

  setNormalizedCrop(box) {
    const x = Math.max(0, Math.min(0.95, Number(box.x || 0)));
    const y = Math.max(0, Math.min(0.95, Number(box.y || 0)));
    const w = Math.max(0.04, Math.min(1 - x, Number(box.w || 1)));
    const h = Math.max(0.04, Math.min(1 - y, Number(box.h || 1)));
    this.crop = { x, y, w, h };
    this.render();
    this._emitChange();
  }

  isFullImage() {
    return (
      Math.abs(this.crop.x) < 0.005 &&
      Math.abs(this.crop.y) < 0.005 &&
      Math.abs(this.crop.w - 1) < 0.005 &&
      Math.abs(this.crop.h - 1) < 0.005
    );
  }

  getCropParams() {
    if (!this.img || this.isFullImage()) return null;
    return { ...this.crop };
  }

  getCroppedPixelSize() {
    if (!this.img) return { w: 0, h: 0 };
    return {
      w: Math.max(1, Math.round(this.img.naturalWidth * this.crop.w)),
      h: Math.max(1, Math.round(this.img.naturalHeight * this.crop.h)),
    };
  }

  _emitChange() {
    this.onChange(this.getCroppedPixelSize(), this.crop);
  }

  _bindEvents() {
    this.canvas.addEventListener("pointerdown", (e) => this._onDown(e));
    window.addEventListener("pointermove", (e) => this._onMove(e));
    window.addEventListener("pointerup", () => this._onUp());
  }

  _canvasPoint(e) {
    const rect = this.canvas.getBoundingClientRect();
    return {
      x: e.clientX - rect.left,
      y: e.clientY - rect.top,
    };
  }

  _cropBoxPixels() {
    const r = this.drawRect;
    return {
      x: r.x + this.crop.x * r.w,
      y: r.y + this.crop.y * r.h,
      w: this.crop.w * r.w,
      h: this.crop.h * r.h,
    };
  }

  _hitTest(px, py) {
    const b = this._cropBoxPixels();
    const tol = 11;
    const handles = {
      nw: [b.x, b.y],
      n: [b.x + b.w / 2, b.y],
      ne: [b.x + b.w, b.y],
      e: [b.x + b.w, b.y + b.h / 2],
      se: [b.x + b.w, b.y + b.h],
      s: [b.x + b.w / 2, b.y + b.h],
      sw: [b.x, b.y + b.h],
      w: [b.x, b.y + b.h / 2],
    };
    for (const [name, [hx, hy]] of Object.entries(handles)) {
      if (Math.abs(px - hx) <= tol && Math.abs(py - hy) <= tol) {
        return name;
      }
    }
    if (px >= b.x && px <= b.x + b.w && py >= b.y && py <= b.y + b.h) {
      return "move";
    }
    return "draw";
  }

  _cursorForMode(mode) {
    const map = {
      nw: "nwse-resize",
      se: "nwse-resize",
      ne: "nesw-resize",
      sw: "nesw-resize",
      n: "ns-resize",
      s: "ns-resize",
      e: "ew-resize",
      w: "ew-resize",
      move: "move",
      draw: "crosshair",
    };
    return map[mode] || "crosshair";
  }

  _onDown(e) {
    if (!this.img) return;
    const pt = this._canvasPoint(e);
    const mode = this._hitTest(pt.x, pt.y);
    this.dragMode = mode;
    this.dragStart = pt;
    this.cropStart = { ...this.crop };
    if (mode === "draw") {
      const nx = Math.max(0, Math.min(1, (pt.x - this.drawRect.x) / Math.max(1, this.drawRect.w)));
      const ny = Math.max(0, Math.min(1, (pt.y - this.drawRect.y) / Math.max(1, this.drawRect.h)));
      this.drawAnchor = { nx, ny };
    }
  }

  _onMove(e) {
    if (!this.img) return;
    const pt = this._canvasPoint(e);
    if (!this.dragMode) {
      const hover = this._hitTest(pt.x, pt.y);
      this.canvas.style.cursor = this._cursorForMode(hover);
      return;
    }

    const r = this.drawRect;
    if (r.w <= 1 || r.h <= 1) return;
    const dx = (pt.x - this.dragStart.x) / r.w;
    const dy = (pt.y - this.dragStart.y) / r.h;
    const minSize = 0.04;
    const s = this.cropStart;

    if (this.dragMode === "move") {
      const nx = Math.max(0, Math.min(1 - s.w, s.x + dx));
      const ny = Math.max(0, Math.min(1 - s.h, s.y + dy));
      this.crop = { x: nx, y: ny, w: s.w, h: s.h };
    } else if (this.dragMode === "draw") {
      const curX = Math.max(0, Math.min(1, (pt.x - r.x) / r.w));
      const curY = Math.max(0, Math.min(1, (pt.y - r.y) / r.h));
      const x1 = Math.min(this.drawAnchor.nx, curX);
      const y1 = Math.min(this.drawAnchor.ny, curY);
      const x2 = Math.max(this.drawAnchor.nx, curX);
      const y2 = Math.max(this.drawAnchor.ny, curY);
      if (x2 - x1 >= minSize && y2 - y1 >= minSize) {
        this.crop = { x: x1, y: y1, w: x2 - x1, h: y2 - y1 };
      }
    } else {
      let left = s.x;
      let top = s.y;
      let right = s.x + s.w;
      let bottom = s.y + s.h;

      if (this.dragMode.includes("w")) left = Math.max(0, Math.min(right - minSize, s.x + dx));
      if (this.dragMode.includes("e")) right = Math.min(1, Math.max(left + minSize, s.x + s.w + dx));
      if (this.dragMode.includes("n")) top = Math.max(0, Math.min(bottom - minSize, s.y + dy));
      if (this.dragMode.includes("s")) bottom = Math.min(1, Math.max(top + minSize, s.y + s.h + dy));

      this.crop = { x: left, y: top, w: right - left, h: bottom - top };
    }

    this.render();
    this._emitChange();
  }

  _onUp() {
    this.dragMode = null;
    this.cropStart = null;
  }

  render() {
    const parent = this.canvas.parentElement;
    if (!parent) return;
    const cssW = parent.clientWidth;
    const cssH = parent.clientHeight;
    if (cssW <= 0 || cssH <= 0) return;

    const dpr = window.devicePixelRatio || 1;
    this.canvas.width = Math.round(cssW * dpr);
    this.canvas.height = Math.round(cssH * dpr);
    const ctx = this.ctx;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);

    if (!this.img) return;

    const pad = 12;
    const availW = Math.max(20, cssW - pad * 2);
    const availH = Math.max(20, cssH - pad * 2);
    const scale = Math.min(availW / this.img.naturalWidth, availH / this.img.naturalHeight);
    const dw = this.img.naturalWidth * scale;
    const dh = this.img.naturalHeight * scale;
    const dx = (cssW - dw) / 2;
    const dy = (cssH - dh) / 2;
    this.drawRect = { x: dx, y: dy, w: dw, h: dh };

    ctx.drawImage(this.img, dx, dy, dw, dh);

    const b = this._cropBoxPixels();

    const theme = document.documentElement.dataset.theme || "studio";
    const isStudio = theme === "studio";
    const isDark = theme === "dark";
    const inkColor = isStudio ? "#22d3ee" : isDark ? "#ecece8" : "#141413";
    const contrastFill = isStudio ? "#090a0d" : isDark ? "#141412" : "#ffffff";

    // Dimmed exterior mask
    ctx.save();
    ctx.fillStyle = isDark || isStudio ? "rgba(8, 9, 13, 0.62)" : "rgba(20, 20, 19, 0.44)";
    ctx.beginPath();
    ctx.rect(dx, dy, dw, dh);
    ctx.rect(b.x, b.y, b.w, b.h);
    ctx.fill("evenodd");
    ctx.restore();

    // Crop box double hairline + rule-of-thirds guides
    ctx.save();
    ctx.strokeStyle = "rgba(255, 255, 255, 0.85)";
    ctx.lineWidth = 1.6;
    ctx.strokeRect(b.x, b.y, b.w, b.h);

    ctx.strokeStyle = inkColor;
    ctx.lineWidth = 1;
    ctx.strokeRect(b.x + 1, b.y + 1, Math.max(2, b.w - 2), Math.max(2, b.h - 2));

    ctx.strokeStyle = "rgba(255, 255, 255, 0.25)";
    ctx.lineWidth = 0.75;
    ctx.setLineDash([3, 4]);
    for (let i = 1; i <= 2; i++) {
      const gx = b.x + (b.w * i) / 3;
      const gy = b.y + (b.h * i) / 3;
      ctx.beginPath();
      ctx.moveTo(gx, b.y);
      ctx.lineTo(gx, b.y + b.h);
      ctx.stroke();

      ctx.beginPath();
      ctx.moveTo(b.x, gy);
      ctx.lineTo(b.x + b.w, gy);
      ctx.stroke();
    }
    ctx.restore();

    // Crisp L-shaped archival corner marks + 8 Square Drafting Handles
    const mark = Math.min(12, b.w * 0.22, b.h * 0.22);
    ctx.save();
    ctx.strokeStyle = inkColor;
    ctx.lineWidth = 2.2;
    const corners = [
      [b.x, b.y, 1, 1],
      [b.x + b.w, b.y, -1, 1],
      [b.x + b.w, b.y + b.h, -1, -1],
      [b.x, b.y + b.h, 1, -1],
    ];
    for (const [cx, cy, sx, sy] of corners) {
      ctx.beginPath();
      ctx.moveTo(cx, cy + sy * mark);
      ctx.lineTo(cx, cy);
      ctx.lineTo(cx + sx * mark, cy);
      ctx.stroke();
    }

    const pts = [
      [b.x, b.y],
      [b.x + b.w / 2, b.y],
      [b.x + b.w, b.y],
      [b.x + b.w, b.y + b.h / 2],
      [b.x + b.w, b.y + b.h],
      [b.x + b.w / 2, b.y + b.h],
      [b.x, b.y + b.h],
      [b.x, b.y + b.h / 2],
    ];
    ctx.fillStyle = contrastFill;
    ctx.strokeStyle = inkColor;
    ctx.lineWidth = 1.4;
    for (const [hx, hy] of pts) {
      ctx.fillRect(hx - 3.5, hy - 3.5, 7, 7);
      ctx.strokeRect(hx - 3.5, hy - 3.5, 7, 7);
    }
    ctx.restore();
  }
}
