(() => {
  const state = {
    meta: { providers: {}, categories: [] },
    settings: {},
    worker: { paused: false, pause_reason: "", cooldown_remaining: 0, current_task_id: null, progress: {}, review: {} },
    queue: [],
    history: [],
    historyFilter: "",
    activeReviewId: null,
    reviewDirty: false,
  };

  const STATUS_LABELS = {
    pending: ["等待中", "badge-muted"],
    extracting: ["提取元数据", "badge-info"],
    rewriting: ["AI 改写中", "badge-info"],
    awaiting_review: ["待审核", "badge-warn"],
    downloading: ["下载中", "badge-info"],
    uploading: ["上传中", "badge-info"],
    done: ["已上传", "badge-ok"],
    failed: ["失败", "badge-danger"],
    skipped: ["已跳过", "badge-muted"],
  };

  const $ = (id) => document.getElementById(id);

  function esc(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  let toastTimer = null;
  function toast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || data.error || `请求失败 (${res.status})`);
    }
    return data;
  }

  function categoryOptionsHtml(selectedTid) {
    return state.meta.categories
      .map(
        (g) =>
          `<optgroup label="${esc(g.label)}">${g.children
            .map(
              (c) =>
                `<option value="${c.tid}" ${Number(c.tid) === Number(selectedTid) ? "selected" : ""}>${esc(c.name)} (${c.tid})</option>`
            )
            .join("")}</optgroup>`
      )
      .join("");
  }

  function switchTab(name) {
    document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${name}`));
    if (name === "history") loadHistory();
    if (name === "settings") {
      loadSettings();
      loadCookies();
    }
  }

  // ---------- renderers ----------

  function renderTopbar() {
    const w = state.worker;
    const badge = $("worker-badge");
    const btn = $("btn-toggle-pause");

    if (w.paused) {
      badge.textContent = "已暂停";
      badge.className = "badge badge-danger";
      btn.textContent = "恢复队列";
    } else if (w.cooldown_remaining > 0) {
      badge.textContent = `冷却 ${w.cooldown_remaining}s`;
      badge.className = "badge badge-warn";
      btn.textContent = "暂停队列";
    } else if (w.current_task_id) {
      badge.textContent = "处理中";
      badge.className = "badge badge-info";
      btn.textContent = "暂停队列";
    } else {
      badge.textContent = "空闲就绪";
      badge.className = "badge badge-ok";
      btn.textContent = "暂停队列";
    }

    const alert = $("alert-banner");
    if (w.paused && w.pause_reason) {
      $("alert-text").textContent = w.pause_reason;
      alert.classList.remove("hidden");
    } else {
      alert.classList.add("hidden");
    }

    const cd = $("cooldown-banner");
    if (!w.paused && w.cooldown_remaining > 0) {
      const m = Math.floor(w.cooldown_remaining / 60);
      const s = w.cooldown_remaining % 60;
      $("cooldown-text").textContent = `B 站投稿防风控冷却中：还剩 ${m > 0 ? `${m} 分 ` : ""}${s} 秒`;
      cd.classList.remove("hidden");
    } else {
      cd.classList.add("hidden");
    }

    $("queue-count").textContent = String(state.queue.length);
  }

  function renderQueue() {
    renderTopbar();
    const active = state.queue.find((t) => t.status !== "pending") || null;
    const pending = state.queue.filter((t) => t.status === "pending");

    const activeBox = $("active-task-box");
    if (!active) {
      state.activeReviewId = null;
      state.reviewDirty = false;
      activeBox.classList.add("hidden");
      activeBox.innerHTML = "";
    } else if (active.status === "awaiting_review" && state.activeReviewId === active.id && state.reviewDirty) {
      // Preserve user edits in-place; only refresh countdown indicator.
      updateReviewCountdownLabel();
    } else {
      activeBox.classList.remove("hidden");
      const [label, cls] = STATUS_LABELS[active.status] || [active.status, "badge-muted"];
      const prog = state.worker.progress && state.worker.progress.task_id === active.id ? state.worker.progress : null;
      const pct = prog ? prog.percent : 0;
      const msg = prog ? prog.message : label;

      let reviewHtml = "";
      if (active.status === "awaiting_review") {
        state.activeReviewId = active.id;
        state.reviewDirty = false;
        const tagsStr = (active.review_tags || []).join(" ");
        reviewHtml = `
          <div class="review-box">
            <div class="review-header">
              <strong>人工审核与编辑</strong>
              <div class="row gap-8">
                <span id="review-countdown-label" class="badge badge-warn"></span>
                <button type="button" class="btn btn-sm btn-ghost" id="btn-pause-timer">暂停倒计时</button>
              </div>
            </div>
            <div class="form-grid">
              <label class="field span-2">
                <span>投稿标题（≤80字）</span>
                <input id="rv-title" class="input" maxlength="80" value="${esc(active.review_title || active.original_title)}" />
              </label>
              <label class="field span-2">
                <span>简介</span>
                <textarea id="rv-desc" class="input textarea" rows="4">${esc(active.review_description || active.original_description)}</textarea>
              </label>
              <label class="field">
                <span>标签（空格或逗号分隔，6~10 个）</span>
                <input id="rv-tags" class="input" value="${esc(tagsStr)}" />
              </label>
              <label class="field">
                <span>B 站分区 ${active.tid_reason ? `<span class="muted">· AI 理由：${esc(active.tid_reason)}</span>` : ""}</span>
                <select id="rv-tid" class="input">${categoryOptionsHtml(active.review_tid)}</select>
              </label>
            </div>
            <div class="row justify-end gap-8 mt-12">
              <button type="button" class="btn btn-ghost" id="btn-rv-skip">跳过此视频</button>
              <button type="button" class="btn btn-ghost" id="btn-rv-regen">重新 AI 生成</button>
              <button type="button" class="btn btn-primary" id="btn-rv-approve">确认并上传</button>
            </div>
          </div>
        `;
      } else {
        state.activeReviewId = null;
        state.reviewDirty = false;
      }

      activeBox.innerHTML = `
        <div class="card active-card">
          <div class="card-header">
            <div class="row gap-8">
              <span class="badge ${cls}">${esc(label)}</span>
              <strong>${esc(active.review_title || active.original_title || active.url)}</strong>
            </div>
            <button type="button" class="btn btn-sm btn-danger" id="btn-cancel-active">取消任务</button>
          </div>
          <div class="small muted"><a href="${esc(active.url)}" target="_blank">${esc(active.url)}</a></div>
          <div class="progress-track"><div class="progress-fill" id="active-progress-fill" style="width:${pct}%"></div></div>
          <div class="small muted" id="active-progress-msg">${esc(msg)}</div>
          ${reviewHtml}
        </div>
      `;

      $("btn-cancel-active").onclick = () => cancelTask(active.id);
      if (active.status === "awaiting_review") {
        bindReviewEvents(active.id);
        updateReviewCountdownLabel();
      }
    }

    const pendingEl = $("pending-list");
    $("btn-clear-pending").classList.toggle("hidden", pending.length === 0);
    if (!pending.length) {
      pendingEl.innerHTML = `<div class="empty">队列为空，粘贴 YouTube 链接开始搬运</div>`;
      return;
    }

    pendingEl.innerHTML = pending
      .map((t) => {
        const retryHint = t.next_retry_at ? `<span>重试计划: ${esc(t.next_retry_at.replace("T", " "))}</span>` : "";
        return `
          <div class="task-row">
            <div class="task-main">
              <div class="task-title">${esc(t.review_title || t.original_title || t.url)}</div>
              <div class="task-meta">
                <span>#${t.id}</span>
                <span>${esc(t.video_id)}</span>
                ${retryHint}
              </div>
              ${t.error ? `<div class="task-error">${esc(t.error)}</div>` : ""}
            </div>
            <div class="task-actions">
              <button class="btn btn-sm btn-ghost" data-pin="${t.id}">置顶</button>
              <button class="btn btn-sm btn-danger" data-del="${t.id}">删除</button>
            </div>
          </div>
        `;
      })
      .join("");

    pendingEl.querySelectorAll("[data-pin]").forEach((b) => {
      b.onclick = async () => {
        await api(`/api/tasks/${b.dataset.pin}/pin`, { method: "POST" });
        loadState();
      };
    });
    pendingEl.querySelectorAll("[data-del]").forEach((b) => {
      b.onclick = async () => {
        await api(`/api/tasks/${b.dataset.del}`, { method: "DELETE" });
        loadState();
      };
    });
  }

  function updateProgressBarOnly() {
    const w = state.worker;
    const fill = $("active-progress-fill");
    const msg = $("active-progress-msg");
    if (fill && msg && w.progress && w.progress.task_id === w.current_task_id) {
      fill.style.width = `${w.progress.percent || 0}%`;
      msg.textContent = w.progress.message || "";
    }
    updateReviewCountdownLabel();
  }

  function updateReviewCountdownLabel() {
    const el = $("review-countdown-label");
    if (!el) return;
    const rv = state.worker.review || {};
    if (rv.countdown_paused || rv.remaining === null || rv.remaining === undefined) {
      el.textContent = "手动等待确认中";
      el.className = "badge badge-info";
    } else {
      el.textContent = `${rv.remaining}s 后自动上传`;
      el.className = "badge badge-warn";
    }
  }

  function bindReviewEvents(taskId) {
    let timerPausedSent = false;
    const lockTimer = () => {
      state.reviewDirty = true;
      if (timerPausedSent) return;
      timerPausedSent = true;
      api(`/api/tasks/${taskId}/review/pause-timer`, { method: "POST" }).catch(() => {});
    };

    ["rv-title", "rv-desc", "rv-tags", "rv-tid"].forEach((id) => {
      const el = $(id);
      if (el) {
        el.addEventListener("focus", lockTimer);
        el.addEventListener("input", lockTimer);
        el.addEventListener("change", lockTimer);
      }
    });

    $("btn-pause-timer").onclick = () => {
      lockTimer();
      toast("已暂停倒计时，请编辑后手动点击「确认并上传」");
    };

    $("btn-rv-approve").onclick = async () => {
      const tags = $("rv-tags").value.split(/[\s,，、]+/).map((s) => s.trim()).filter(Boolean);
      try {
        await api(`/api/tasks/${taskId}/review`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            action: "approve",
            title: $("rv-title").value.trim(),
            description: $("rv-desc").value.trim(),
            tags,
            tid: Number($("rv-tid").value),
          }),
        });
        state.reviewDirty = false;
        toast("审核通过，开始下载上传");
      } catch (err) {
        toast(err.message);
      }
    };

    $("btn-rv-skip").onclick = async () => {
      await api(`/api/tasks/${taskId}/review`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "skip" }),
      });
      state.reviewDirty = false;
      toast("已跳过该视频");
    };

    $("btn-rv-regen").onclick = async () => {
      const btn = $("btn-rv-regen");
      btn.disabled = true;
      btn.textContent = "生成中...";
      try {
        const res = await api(`/api/tasks/${taskId}/regenerate-ai`, { method: "POST" });
        const t = res.task;
        $("rv-title").value = t.review_title || "";
        $("rv-desc").value = t.review_description || "";
        $("rv-tags").value = (t.review_tags || []).join(" ");
        $("rv-tid").value = String(t.review_tid || 171);
        toast("AI 已重新生成");
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = "重新 AI 生成";
      }
    };
  }

  function renderHistory() {
    const list = $("history-list");
    if (!state.history.length) {
      list.innerHTML = `<div class="empty">暂无历史记录</div>`;
      return;
    }
    list.innerHTML = state.history
      .map((t) => {
        const [label, cls] = STATUS_LABELS[t.status] || [t.status, "badge-muted"];
        const bvidLink = t.bvid
          ? `<a href="https://www.bilibili.com/video/${esc(t.bvid)}" target="_blank">${esc(t.bvid)}</a>`
          : "";
        const retryBtn =
          t.status === "failed" || t.status === "skipped"
            ? `<button class="btn btn-sm btn-primary" data-retry="${t.id}">重试</button>`
            : "";
        return `
          <div class="task-row">
            <div class="task-main">
              <div class="task-title">
                <span class="badge ${cls}">${esc(label)}</span>
                ${esc(t.review_title || t.original_title || t.url)}
              </div>
              <div class="task-meta">
                <span>${esc((t.finished_at || t.updated_at || "").replace("T", " "))}</span>
                ${bvidLink}
                <a href="${esc(t.url)}" target="_blank">原视频</a>
              </div>
              ${t.error ? `<div class="task-error">${esc(t.error)}</div>` : ""}
            </div>
            <div class="task-actions">
              ${retryBtn}
              <button class="btn btn-sm btn-ghost" data-hdel="${t.id}">删除</button>
            </div>
          </div>
        `;
      })
      .join("");

    list.querySelectorAll("[data-retry]").forEach((b) => {
      b.onclick = async () => {
        await api(`/api/tasks/${b.dataset.retry}/retry`, { method: "POST" });
        toast("已重新加入队列");
        switchTab("queue");
        loadState();
      };
    });
    list.querySelectorAll("[data-hdel]").forEach((b) => {
      b.onclick = async () => {
        await api(`/api/tasks/${b.dataset.hdel}`, { method: "DELETE" });
        loadHistory();
      };
    });
  }

  // ---------- loaders ----------

  async function loadMeta() {
    state.meta = await api("/api/meta");
    $("s-provider").innerHTML = Object.entries(state.meta.providers)
      .map(([k, v]) => `<option value="${esc(k)}">${esc(v.label)}</option>`)
      .join("");
    $("s-fallback_tid").innerHTML = categoryOptionsHtml(171);
  }

  async function loadState() {
    const data = await api("/api/state");
    state.worker = data.worker;
    state.queue = data.queue;
    renderQueue();
  }

  async function loadHistory() {
    const qs = state.historyFilter ? `?status=${encodeURIComponent(state.historyFilter)}` : "";
    const data = await api(`/api/history${qs}`);
    state.history = data.items;
    renderHistory();
  }

  async function loadSettings() {
    const s = await api("/api/settings");
    state.settings = s;
    $("batch-limit").value = String(s.default_batch_limit ?? 0);
    for (const [k, v] of Object.entries(s)) {
      const el = $(`s-${k}`);
      if (!el) continue;
      if (el.type === "checkbox") el.checked = Boolean(v);
      else el.value = v ?? "";
    }
  }

  async function loadCookies() {
    const data = await api("/api/cookies");
    const fmt = (c) =>
      c.exists ? `已导入 ${c.filename}（${c.size_bytes} B · 更新于 ${c.updated_at.replace("T", " ")}）` : "尚未导入";
    $("cookie-bili-meta").textContent = fmt(data.bilibili);
    $("cookie-yt-meta").textContent = fmt(data.youtube);
  }

  async function cancelTask(id) {
    await api(`/api/tasks/${id}/cancel`, { method: "POST" });
    toast("已发送取消请求");
    loadState();
  }

  function connectSSE() {
    const es = new EventSource("/api/events");
    es.addEventListener("state", (ev) => {
      try {
        state.worker = JSON.parse(ev.data);
        renderTopbar();
        updateProgressBarOnly();
      } catch {}
    });
    es.addEventListener("refresh", () => {
      loadState();
      if ($("tab-history").classList.contains("active")) loadHistory();
    });
  }

  // ---------- event wiring ----------

  document.querySelectorAll("#nav-tabs .tab").forEach((b) => {
    b.onclick = () => switchTab(b.dataset.tab);
  });

  $("btn-toggle-pause").onclick = async () => {
    const ep = state.worker.paused ? "/api/queue/resume" : "/api/queue/pause";
    state.worker = await api(ep, { method: "POST" });
    renderTopbar();
  };
  $("btn-alert-resume").onclick = async () => {
    state.worker = await api("/api/queue/resume", { method: "POST" });
    renderTopbar();
    toast("队列已恢复");
  };
  $("btn-alert-settings").onclick = () => switchTab("settings");
  $("btn-skip-cooldown").onclick = async () => {
    state.worker = await api("/api/queue/skip-cooldown", { method: "POST" });
    renderTopbar();
  };
  $("btn-clear-pending").onclick = async () => {
    const res = await api("/api/queue/pending", { method: "DELETE" });
    toast(`已清空 ${res.removed} 条待处理任务`);
    loadState();
  };

  $("enqueue-form").onsubmit = async (e) => {
    e.preventDefault();
    const url = $("url-input").value.trim();
    if (!url) return;
    const btn = $("btn-enqueue");
    btn.disabled = true;
    btn.textContent = "解析中...";
    try {
      const rawLimit = $("batch-limit").value.trim();
      const parsedLimit = rawLimit === "" ? 0 : Math.max(0, Number(rawLimit) || 0);
      const res = await api("/api/tasks", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url, limit: parsedLimit }),
      });
      $("url-input").value = "";
      toast(`已加入 ${res.added_count} 条，跳过重复 ${res.skipped_count} 条`);
      loadState();
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "加入队列";
    }
  };

  document.querySelectorAll("#history-filters button").forEach((b) => {
    b.onclick = () => {
      state.historyFilter = b.dataset.filter;
      document.querySelectorAll("#history-filters button").forEach((x) => x.classList.toggle("active", x === b));
      loadHistory();
    };
  });

  $("s-provider").onchange = () => {
    const p = state.meta.providers[$("s-provider").value];
    if (p && p.default_base_url) $("s-api_base_url").value = p.default_base_url;
    if (p && p.default_model) $("s-model_name").value = p.default_model;
  };

  $("settings-form").onsubmit = async (e) => {
    e.preventDefault();
    const payload = {
      provider: $("s-provider").value,
      model_name: $("s-model_name").value.trim(),
      api_base_url: $("s-api_base_url").value.trim(),
      api_key: $("s-api_key").value.trim(),
      fallback_tid: Number($("s-fallback_tid").value),
      proxy: $("s-proxy").value.trim(),
      require_review: $("s-require_review").checked,
      review_timeout_seconds: Number($("s-review_timeout_seconds").value),
      default_batch_limit: Number($("s-default_batch_limit").value),
      upload_interval_minutes: Number($("s-upload_interval_minutes").value),
      jitter_ratio: Number($("s-jitter_ratio").value),
      max_retries: Number($("s-max_retries").value),
      download_timeout_seconds: Number($("s-download_timeout_seconds").value),
      auto_cleanup_files: $("s-auto_cleanup_files").checked,
      rewrite_prompt: $("s-rewrite_prompt").value,
    };
    try {
      await api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      $("batch-limit").value = String(payload.default_batch_limit);
      toast("设置已保存");
    } catch (err) {
      toast(err.message);
    }
  };

  function bindCookieUploader(btnId, fileId, kind, testOutId) {
    $(btnId).onclick = () => $(fileId).click();
    $(fileId).onchange = async (e) => {
      const file = e.target.files[0];
      if (!file) return;
      const fd = new FormData();
      fd.append("kind", kind);
      fd.append("file", file);
      try {
        await api("/api/cookies/upload", { method: "POST", body: fd });
        toast(`${kind === "bilibili" ? "B 站" : "YouTube"} Cookies 已导入`);
        $(testOutId).textContent = "";
        loadCookies();
      } catch (err) {
        toast(err.message);
      } finally {
        e.target.value = "";
      }
    };
  }
  bindCookieUploader("btn-upload-bili", "file-bili", "bilibili", "cookie-bili-test");
  bindCookieUploader("btn-upload-yt", "file-yt", "youtube", "cookie-yt-test");

  async function runCookieTest(kind, outId) {
    const out = $(outId);
    out.textContent = "检测中...";
    out.style.color = "var(--muted)";
    try {
      const res = await api(`/api/cookies/test/${kind}`, { method: "POST" });
      out.textContent = res.ok ? `✅ ${res.message}` : `❌ ${res.error}`;
      out.style.color = res.ok ? "var(--ok)" : "var(--danger)";
    } catch (err) {
      out.textContent = `❌ ${err.message}`;
      out.style.color = "var(--danger)";
    }
  }
  $("btn-test-bili").onclick = () => runCookieTest("bilibili", "cookie-bili-test");
  $("btn-test-yt").onclick = () => runCookieTest("youtube", "cookie-yt-test");

  (async function boot() {
    await loadMeta();
    await loadSettings();
    await loadState();
    connectSSE();
  })();
})();
