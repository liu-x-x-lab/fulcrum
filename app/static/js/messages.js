/* 消息中心真工作台：局部异步切会话、搜索、草稿、未读角标、气泡操作、触屏长按、阅读保护与断网重连。 */
(function () {
  "use strict";
  var center = document.getElementById("msg-center");
  if (!center) return;

  var threadEl = center.querySelector(".wechat-thread");
  var threadHead = document.getElementById("msg-thread-head");
  var threadTitle = document.getElementById("msg-thread-title");
  var threadKind = document.getElementById("msg-thread-kind");
  var threadRoomSep = document.getElementById("msg-thread-room-sep");
  var threadRoomLink = document.getElementById("msg-thread-room-link");
  var totalWrap = document.querySelector("[data-thread-total-wrap]");
  var totalValue = document.querySelector("[data-thread-total]");
  var backBtn = document.getElementById("msg-back-btn");
  var body = document.getElementById("wechat-thread-body");
  var hint = document.getElementById("wechat-load-hint");
  var form = document.getElementById("wechat-composer");
  var readonlyBar = document.getElementById("msg-readonly-bar");
  var readonlyText = document.getElementById("msg-readonly-text");
  var readonlyRenew = document.getElementById("msg-readonly-renew");
  var connBanner = document.getElementById("msg-conn-banner");
  var connRetry = document.getElementById("msg-conn-retry");
  var threadError = document.getElementById("msg-thread-error");
  var threadErrorText = document.getElementById("msg-thread-error-text");
  var threadRetry = document.getElementById("msg-thread-retry");
  var newPill = document.getElementById("msg-new-pill");
  var newPillText = document.getElementById("msg-new-pill-text");
  var conversations = center.querySelector(".wechat-conversation-list");
  var convScroll = document.getElementById("msg-conv-scroll") || conversations;
  var searchInput = document.getElementById("wechat-conversation-search") || document.getElementById("msg-conv-search");
  var countButton = document.getElementById("message-count-button");
  var countStatus = document.getElementById("message-count-status");
  var searchClear = document.getElementById("msg-conv-search-clear");
  var searchEmpty = document.getElementById("msg-search-empty");
  var searchEmptyText = searchEmpty ? searchEmpty.querySelector("[data-search-empty-text]") : null;
  var searchReset = document.getElementById("msg-search-reset");
  var menu = document.getElementById("wechat-context-menu");

  var tenantId = center.dataset.tenantId || "0";
  var conversationId = center.dataset.conversationId || "";
  var hasMore = center.dataset.hasMore === "1";
  var canSend = center.dataset.canSend !== "0";
  var readonlyReason = center.dataset.readonlyReason || "";
  var loading = false, stickToBottom = true, refreshPromise = null, pollTimer = null, stopped = false;
  var pendingNewCount = 0;
  var switchSeq = 0, switchController = null, pendingRetryConvId = "";
  var pollFailures = 0, listFailures = 0, retryingConn = false;
  var seenMap = new Map();
  var unreadMap = new Map();
  var listTimer = null, listRequest = null;

  var textarea = form ? form.querySelector("textarea") : null;
  var sendButton = form ? form.querySelector(".wechat-send") : null;
  var tip = document.getElementById("wechat-composer-hint");
  var defaultTip = tip ? tip.textContent : "";
  var fileInput = document.getElementById("wechat-media-input");
  var attachment = document.getElementById("wechat-attachment");
  var reply = document.getElementById("wechat-reply");
  var attachmentType = document.getElementById("wechat-attachment-type");
  var attachmentImage = document.getElementById("wechat-attachment-image");
  var mentionList = document.getElementById("wechat-mentions");
  var mentionPicker = document.getElementById("wechat-mention-picker");
  var toolButtons = form ? Array.from(form.querySelectorAll("[data-send-media]")) : [];

  var sending = false, tipTimer = null, file = null, mediaType = "file", pickedType = "file";
  var attachmentUrl = "";
  var replyTo = "", mentions = [], menuRow = null, capabilitiesPromise = null;
  var previousText = textarea ? textarea.value : "";
  var mentionQuery = null, mentionTimer = null, mentionSequence = 0;
  var mentionMembers = [], mentionActive = -1;
  var draftTimer = null;
  var invPolls = new Map();

  // ---- 外链封面失效保护 ----
  function hideFailedCover(image) {
    if (image && image.matches && image.matches("img[data-card-cover]")) image.hidden = true;
  }
  function scanCovers(root) {
    if (!root) return;
    root.querySelectorAll("img[data-card-cover]").forEach(function (image) {
      if (image.complete && !image.naturalWidth) hideFailedCover(image);
    });
  }
  if (body) {
    body.addEventListener("error", function (event) { hideFailedCover(event.target); }, true);
    scanCovers(body);
  }

  // ---- 视口自适应高度 ----
  function fit() {
    var workspace = center.closest(".workspace");
    var padding = workspace ? parseFloat(getComputedStyle(workspace).paddingBottom) || 0 : 24;
    var top = center.getBoundingClientRect().top + window.scrollY;
    center.style.height = Math.max(460, window.innerHeight - top - padding) + "px";
  }
  window.addEventListener("resize", fit);
  fit();

  // ---- 请求封装（支持 AbortController 与超时） ----
  async function request(url, options, timeoutMs) {
    var externalSignal = options && options.signal;
    var controller = new AbortController();
    var onExternalAbort = function () { controller.abort(); };
    if (externalSignal) {
      if (externalSignal.aborted) controller.abort();
      else externalSignal.addEventListener("abort", onExternalAbort, { once: true });
    }
    var timeout = setTimeout(function () { controller.abort(); }, timeoutMs || 20000);
    try {
      var opts = Object.assign({ credentials: "same-origin", headers: { Accept: "application/json" } }, options, { signal: controller.signal });
      var response = await fetch(url, opts);
      var data = await response.json().catch(function () { return {}; });
      if (!response.ok) {
        var err = new Error(data.notice || (typeof data.detail === "string" ? data.detail : "请求失败，请稍后重试"));
        err.status = response.status;
        throw err;
      }
      return data;
    } finally {
      clearTimeout(timeout);
      if (externalSignal) externalSignal.removeEventListener("abort", onExternalAbort);
    }
  }

  // ---- 草稿（按租户 + 会话隔离存于 sessionStorage） ----
  function draftKey(convId) {
    return "fulcrum:msg-draft:" + tenantId + ":" + String(convId);
  }
  function readDraft(convId) {
    if (!convId) return "";
    try { return sessionStorage.getItem(draftKey(convId)) || ""; } catch (_err) { return ""; }
  }
  function writeDraft(convId, text) {
    if (!convId) return;
    try {
      if (text && text.trim()) sessionStorage.setItem(draftKey(convId), text);
      else sessionStorage.removeItem(draftKey(convId));
    } catch (_err) {}
  }
  function clearDraft(convId) {
    if (!convId) return;
    try { sessionStorage.removeItem(draftKey(convId)); } catch (_err) {}
  }
  function scheduleDraftSave() {
    if (!textarea || !conversationId || !canSend) return;
    clearTimeout(draftTimer);
    draftTimer = setTimeout(function () {
      writeDraft(conversationId, textarea.value);
    }, 200);
  }

  // ---- 列表预览与未读角标 ----
  function renderItemPreview(link, serverPreview) {
    if (!link) return;
    var previewEl = link.querySelector(".wechat-conversation-preview");
    if (!previewEl) return;
    var id = link.dataset.conversationId || "";
    var base = typeof serverPreview === "string" ? serverPreview : (link.dataset.previewText || previewEl.textContent || "");
    link.dataset.previewText = base;
    var draft = id !== conversationId ? readDraft(id) : "";
    if (draft && draft.trim()) {
      var tag = document.createElement("span");
      tag.className = "msg-draft-tag";
      tag.textContent = "[草稿]";
      previewEl.replaceChildren(tag, document.createTextNode(draft.trim().replace(/\s+/g, " ")));
    } else {
      previewEl.textContent = base;
    }
  }
  function renderUnread(link, id) {
    if (!link) return;
    var badge = link.querySelector("[data-unread-badge]");
    if (!badge) return;
    var count = unreadMap.get(String(id)) || 0;
    if (count > 0 && String(id) !== conversationId) {
      badge.textContent = count > 99 ? "99+" : String(count);
      badge.hidden = false;
      badge.setAttribute("aria-label", count + " 条未读消息");
    } else {
      badge.hidden = true;
      badge.textContent = "";
      badge.removeAttribute("aria-label");
    }
  }
  function initConversationBaselines() {
    if (!convScroll) return;
    convScroll.querySelectorAll(".wechat-conversation-item").forEach(function (link) {
      var id = link.dataset.conversationId || "";
      var latestId = Number(link.dataset.latestMessageId || 0);
      seenMap.set(id, latestId);
      if (id === conversationId) unreadMap.delete(id);
      renderItemPreview(link);
      renderUnread(link, id);
    });
  }
  initConversationBaselines();


  function resetMessageCount() {
    if (countStatus) {
      countStatus.textContent = "";
      countStatus.hidden = !conversationId;
    }
    if (countButton) {
      countButton.textContent = "查看消息总数";
      countButton.disabled = false;
      countButton.hidden = !conversationId;
    }
  }
  if (countButton && countStatus) {
    countButton.addEventListener("click", async function () {
      if (countButton.disabled || !conversationId) return;
      var reqConv = conversationId;
      countButton.disabled = true;
      countStatus.hidden = false;
      countStatus.textContent = "正在统计…";
      try {
        var data = await request("/messages/count?conversation_id=" + encodeURIComponent(reqConv), { cache: "no-store" }, 120000);
        if (reqConv !== conversationId) return;
        if (!Number.isSafeInteger(data.total) || data.total < 0) throw new Error();
        countStatus.textContent = "本次统计：" + data.total + " 条";
        countButton.textContent = "重新统计";
      } catch (_error) {
        if (reqConv !== conversationId) return;
        countStatus.textContent = "统计未完成";
        countButton.textContent = "重试统计";
      } finally {
        if (reqConv === conversationId) countButton.disabled = false;
      }
    });
  }

  // ---- 断网 / 异常提示条 ----
  function updateConnBanner() {
    if (!connBanner) return;
    var show = Math.max(pollFailures, listFailures) >= 3;
    connBanner.hidden = !show;
  }

  // ---- 左侧会话搜索过滤（轮询后自动重应用） ----
  function applyConvFilter() {
    if (!convScroll) return;
    var raw = searchInput ? searchInput.value : "";
    var kw = raw.trim().toLowerCase();
    if (searchClear) searchClear.hidden = !raw;
    var items = Array.from(convScroll.querySelectorAll(".wechat-conversation-item"));
    var matched = 0;
    items.forEach(function (link) {
      if (!kw) {
        link.hidden = false;
        matched += 1;
        return;
      }
      var name = (link.querySelector(".wechat-conversation-name") || {}).textContent || "";
      var preview = (link.dataset.previewText || "") + " " + readDraft(link.dataset.conversationId || "");
      var ok = name.toLowerCase().indexOf(kw) !== -1 || preview.toLowerCase().indexOf(kw) !== -1;
      link.hidden = !ok;
      if (ok) matched += 1;
    });
    if (searchEmpty) {
      var showEmpty = !!kw && items.length > 0 && matched === 0;
      var realEmpty = convScroll.querySelector(".wechat-empty:not(.msg-search-empty)");
      if (realEmpty) realEmpty.hidden = items.length > 0;
      searchEmpty.hidden = !showEmpty;
      if (showEmpty && searchEmptyText) {
        searchEmptyText.textContent = "未找到匹配「" + raw.trim() + "」的会话";
      }
    }
  }
  if (searchInput) {
    searchInput.addEventListener("input", applyConvFilter);
    searchInput.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && searchInput.value) {
        event.preventDefault();
        searchInput.value = "";
        applyConvFilter();
        searchInput.focus();
      }
    });
  }
  if (searchClear) {
    searchClear.addEventListener("click", function () {
      if (!searchInput) return;
      searchInput.value = "";
      applyConvFilter();
      searchInput.focus();
    });
  }
  if (searchReset) {
    searchReset.addEventListener("click", function () {
      if (!searchInput) return;
      searchInput.value = "";
      applyConvFilter();
      searchInput.focus();
    });
  }

  // ---- 会话列表轮询 ----
  function conversationFilters() {
    var query = new URLSearchParams();
    if (center.dataset.botId) query.set("bot_id", center.dataset.botId);
    if (center.dataset.channelId) query.set("channel_id", center.dataset.channelId);
    if (center.dataset.filterChatType) query.set("chat_type", center.dataset.filterChatType);
    return query;
  }
  function buildThreadUrl(id) {
    var query = conversationFilters();
    if (id) query.set("conversation_id", String(id));
    var returnTo = new URLSearchParams(window.location.search).get("return_to");
    if (returnTo) query.set("return_to", returnTo);
    var qs = query.toString();
    return "/messages" + (qs ? "?" + qs : "");
  }
  function refreshConversations() {
    if (listRequest || !convScroll) return listRequest || Promise.resolve();
    listRequest = request("/messages/conversations?" + conversationFilters().toString()).then(function (data) {
      listFailures = 0;
      updateConnBanner();
      if (!Array.isArray(data.conversations)) return;
      var top = convScroll.scrollTop;
      var present = new Set();
      var position = 0;
      data.conversations.forEach(function (item) {
        var id = String(item.id);
        present.add(id);
        var link = Array.from(convScroll.querySelectorAll(".wechat-conversation-item")).find(function (node) { return node.dataset.conversationId === id; });
        if (!link) {
          link = document.createElement("a");
          link.className = "wechat-conversation-item";
          link.dataset.conversationId = id;
          link.innerHTML = '<span class="wechat-avatar"></span><span class="wechat-conversation-copy"><span class="wechat-conversation-head"><strong class="wechat-conversation-name"></strong><time class="wechat-conversation-time"></time></span><span class="wechat-conversation-foot"><span class="wechat-conversation-preview"></span><span class="msg-unread-badge" data-unread-badge hidden></span></span></span>';
        }
        link.href = buildThreadUrl(id);
        var isActive = id === conversationId;
        link.classList.toggle("active", isActive);
        if (isActive) link.setAttribute("aria-current", "page");
        else link.removeAttribute("aria-current");
        if (item.chat_type) link.dataset.chatType = item.chat_type;
        var latestId = Number(item.latest_message_id || 0);
        link.dataset.latestMessageId = String(latestId);
        if (!seenMap.has(id)) {
          if (!isActive && latestId > 0) unreadMap.set(id, 1);
          seenMap.set(id, latestId);
        } else if (isActive) {
          seenMap.set(id, Math.max(seenMap.get(id), latestId));
          unreadMap.delete(id);
        } else if (latestId > seenMap.get(id)) {
          unreadMap.set(id, (unreadMap.get(id) || 0) + 1);
          seenMap.set(id, latestId);
        }
        var nameEl = link.querySelector(".wechat-conversation-name");
        nameEl.textContent = item.display_name;
        if (item.kind === "official") {
          var badge = document.createElement("span");
          badge.className = "i i-newspaper msg-kind-badge";
          badge.title = "公众号";
          badge.setAttribute("aria-label", "公众号");
          nameEl.prepend(badge);
        }
        var timeEl = link.querySelector(".wechat-conversation-time");
        timeEl.textContent = item.time || "-";
        timeEl.title = item.time_title || "";
        renderItemPreview(link, item.preview);
        renderUnread(link, id);
        var avatar = link.querySelector(".wechat-avatar");
        if (item.avatar_url) {
          var image = avatar.querySelector("img");
          if (!image) { image = document.createElement("img"); image.alt = ""; image.referrerPolicy = "no-referrer"; avatar.replaceChildren(image); }
          if (image.getAttribute("src") !== item.avatar_url) image.src = item.avatar_url;
        } else avatar.textContent = item.initial || "?";
        if (convScroll.children[position] !== link) convScroll.insertBefore(link, convScroll.children[position] || null);
        position += 1;
      });
      convScroll.querySelectorAll(".wechat-conversation-item").forEach(function (link) {
        if (!present.has(link.dataset.conversationId)) link.remove();
      });
      var empty = convScroll.querySelector(".wechat-empty:not(.msg-search-empty)");
      if (empty && present.size) empty.remove();
      if (!empty && !present.size) {
        empty = document.createElement("div");
        empty.className = "wechat-empty";
        empty.textContent = "暂无会话消息";
        convScroll.insertBefore(empty, searchEmpty || null);
      }
      applyConvFilter();
      convScroll.scrollTop = top;
    }).catch(function () {
      listFailures += 1;
      updateConnBanner();
    }).finally(function () { listRequest = null; });
    return listRequest;
  }
  function scheduleList() {
    clearTimeout(listTimer);
    if (stopped) return;
    listTimer = setTimeout(async function () {
      if (!document.hidden) { try { await refreshConversations(); } catch (_error) {} }
      scheduleList();
    }, 10000);
  }

  // ---- 消息行与阅读保护 ----
  function rows() { return body ? Array.from(body.querySelectorAll(".wechat-message-row")) : []; }
  function distanceFromBottom() {
    return body ? Math.max(0, body.scrollHeight - body.scrollTop - body.clientHeight) : 0;
  }
  function toBottom(smooth) {
    if (!body) return;
    var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (smooth && !reduce && typeof body.scrollTo === "function") {
      body.scrollTo({ top: body.scrollHeight, behavior: "smooth" });
    } else {
      body.scrollTop = body.scrollHeight;
    }
  }
  function updateNewPill() {
    if (!newPill || !newPillText) return;
    var dist = distanceFromBottom();
    if (pendingNewCount > 0) {
      newPillText.textContent = pendingNewCount + " 条新消息";
      newPill.hidden = false;
    } else if (conversationId && dist >= 180) {
      newPillText.textContent = "回到底部";
      newPill.hidden = false;
    } else {
      newPill.hidden = true;
    }
  }
  if (newPill) {
    newPill.addEventListener("click", function () {
      pendingNewCount = 0;
      stickToBottom = true;
      toBottom(true);
      updateNewPill();
    });
  }

  function syncRowQuickActions() {
    if (!body) return;
    var isGroup = center.dataset.chatType === "group";
    body.querySelectorAll(".wechat-message-row").forEach(function (row) {
      var bar = row.querySelector(".msg-quick-actions");
      if (!bar) return;
      if (!canSend || row.dataset.status === "revoked") {
        bar.hidden = true;
        return;
      }
      bar.hidden = false;
      var mentionBtn = bar.querySelector('[data-quick-action="mention"]');
      if (mentionBtn) mentionBtn.hidden = !(isGroup && row.dataset.canMention === "1");
    });
  }

  function fetchRows(params) {
    return request("/messages/history?" + new URLSearchParams(Object.assign({ conversation_id: conversationId }, params)).toString());
  }
  function parseRows(html) {
    var template = document.createElement("template");
    template.innerHTML = html || "";
    return Array.from(template.content.querySelectorAll(".wechat-message-row"));
  }
  function insertRows(html, older) {
    if (!body) return [];
    var known = new Set(rows().map(function (row) { return row.dataset.id; }));
    var additions = parseRows(html).filter(function (row) { return !known.has(row.dataset.id); });
    if (additions.length) {
      var placeholder = body.querySelector(".wechat-empty");
      if (placeholder) placeholder.remove();
      if (older && hint) hint.after.apply(hint, additions);
      else body.append.apply(body, additions);
      syncRowQuickActions();
    }
    return additions;
  }
  function fillIfShort() {
    if (body && conversationId && hasMore && !loading && body.scrollHeight <= body.clientHeight + 40) loadOlder();
  }
  async function loadOlder() {
    if (!body || !hint || !conversationId) return;
    var first = rows()[0];
    if (loading || !hasMore || !first) return;
    var reqConv = conversationId;
    loading = true;
    hint.hidden = false;
    hint.textContent = "正在加载更多消息…";
    try {
      var data = await fetchRows({ before_id: first.dataset.id });
      if (reqConv !== conversationId) return;
      var previousHeight = body.scrollHeight, previousTop = body.scrollTop;
      insertRows(data.html, true);
      body.scrollTop = previousTop + body.scrollHeight - previousHeight;
      hasMore = data.has_more;
      hint.hidden = hasMore;
      if (!hasMore) hint.textContent = "没有更多消息了";
    } catch (_error) {
      if (reqConv === conversationId) hint.textContent = "加载失败，再向上滚动一下重试";
    } finally { loading = false; }
    fillIfShort();
  }

  function loadNewer() {
    if (!body || !conversationId) return Promise.resolve();
    if (refreshPromise) return refreshPromise;
    var reqConv = conversationId;
    refreshPromise = (async function () {
      var more = true;
      while (more && !stopped && reqConv === conversationId) {
        var all = rows(), last = all[all.length - 1];
        var data = await fetchRows({ after_id: last ? last.dataset.id : 0, sync_ids: all.slice(-100).map(function (row) { return row.dataset.id; }).join(",") });
        if (reqConv !== conversationId) return;
        pollFailures = 0;
        updateConnBanner();
        var dist = distanceFromBottom();
        var follow = stickToBottom, oldTop = body.scrollTop;
        (data.removed_ids || []).forEach(function (id) {
          var duplicate = body.querySelector('.wechat-message-row[data-id="' + Number(id) + '"]');
          if (duplicate) duplicate.remove();
        });
        parseRows(data.updates_html).forEach(function (row) {
          var existing = body.querySelector('.wechat-message-row[data-id="' + row.dataset.id + '"]');
          if (!existing) return;
          if (["status", "revokeState", "revokeUntil", "version", "own"].some(function (key) { return existing.dataset[key] !== row.dataset[key]; })) {
            existing.replaceWith(row);
          }
        });
        syncRowQuickActions();
        var added = insertRows(data.html, false);
        if (added.length) {
          var maxId = Math.max.apply(null, added.map(function (r) { return Number(r.dataset.id || 0); }));
          if (maxId > 0) seenMap.set(reqConv, Math.max(seenMap.get(reqConv) || 0, maxId));
        }
        if (follow) {
          toBottom();
          pendingNewCount = 0;
        } else {
          body.scrollTop = oldTop;
          if (added.length && dist >= 180) pendingNewCount += added.length;
        }
        updateNewPill();
        more = data.has_more && added.length > 0;
      }
    })().catch(function (err) {
      if (reqConv === conversationId) {
        pollFailures += 1;
        updateConnBanner();
      }
      throw err;
    }).finally(function () { refreshPromise = null; });
    return refreshPromise;
  }

  function schedulePoll() {
    clearTimeout(pollTimer);
    if (stopped || !conversationId) return;
    pollTimer = setTimeout(async function () {
      if (!document.hidden && conversationId) {
        try { await loadNewer(); } catch (_error) {}
      }
      schedulePoll();
    }, 2500);
  }

  if (connRetry) {
    connRetry.addEventListener("click", async function () {
      if (retryingConn) return;
      retryingConn = true;
      connRetry.disabled = true;
      try {
        await Promise.allSettled([refreshConversations(), conversationId ? loadNewer() : Promise.resolve()]);
      } finally {
        retryingConn = false;
        connRetry.disabled = false;
      }
    });
  }

  if (body) {
    body.addEventListener("scroll", function () {
      var dist = distanceFromBottom();
      stickToBottom = dist < 80;
      if (stickToBottom) pendingNewCount = 0;
      updateNewPill();
      if (body.scrollTop < 160) loadOlder();
    }, { passive: true });
    body.addEventListener("load", function () { if (stickToBottom) toBottom(); }, true);
    if ("ResizeObserver" in window) new ResizeObserver(function () { if (stickToBottom) toBottom(); }).observe(body);
  }

  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) {
      refreshConversations().catch(function () {});
      if (conversationId) loadNewer().catch(function () {});
    }
  });
  window.addEventListener("pagehide", function () { stopped = true; clearTimeout(listTimer); clearTimeout(pollTimer); });
  window.addEventListener("pageshow", function () { stopped = false; scheduleList(); if (conversationId) schedulePoll(); });

  // ---- 私聊入群邀请卡片原位异步交互 ----
  function validInvitationActionUrl(raw) {
    if (typeof raw !== "string" || !raw) return "";
    try {
      var parsed = new URL(raw, window.location.href);
      if (parsed.origin !== window.location.origin || parsed.username || parsed.password || parsed.hash) return "";
      if (!/^\/channels\/[1-9]\d*\/wechat-webridge\/invitations\/[1-9]\d*\/(accept|query)$/.test(parsed.pathname)) return "";
      return parsed.pathname + parsed.search;
    } catch (_error) { return ""; }
  }
  function validOperationStatusUrl(raw) {
    if (typeof raw !== "string" || !raw) return "";
    try {
      var parsed = new URL(raw, window.location.href);
      var ids = (parsed.searchParams.get("job_ids") || "").split(",");
      if (parsed.origin !== window.location.origin || parsed.username || parsed.password || parsed.hash) return "";
      if (!/^\/channels\/[1-9]\d*\/operations\/status$/.test(parsed.pathname)) return "";
      if (ids.length > 200 || ids.some(function (id) { return !/^[1-9]\d{0,17}$/.test(id); })) return "";
      return parsed.pathname + parsed.search;
    } catch (_error) { return ""; }
  }
  function getInvitationCsrf() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content) return meta.content;
    var input = document.querySelector('#wechat-composer input[name="csrf_token"]');
    return input ? input.value : "";
  }
  function setCardFeedback(rowId, text, isError) {
    if (!body) return;
    var row = body.querySelector('.wechat-message-row[data-id="' + Number(rowId) + '"]');
    if (!row) return;
    var slot = row.querySelector("[data-msg-inv-feedback]");
    if (!slot) return;
    slot.hidden = !text;
    slot.textContent = text || "";
    slot.classList.toggle("is-error", !!isError);
  }
  function stopInvitationPolls() {
    invPolls.forEach(function (entry) {
      if (entry.timer) clearTimeout(entry.timer);
      if (entry.controller) entry.controller.abort();
    });
    invPolls.clear();
  }
  window.addEventListener("pagehide", stopInvitationPolls);
  async function pollInvitationStatus(rowId, statusUrl) {
    var existing = invPolls.get(rowId);
    if (existing) {
      if (existing.timer) clearTimeout(existing.timer);
      if (existing.controller) existing.controller.abort();
    }
    var deadline = Date.now() + 180000;
    var failures = 0;
    var entry = { timer: null, controller: null };
    invPolls.set(rowId, entry);
    async function step() {
      if (stopped || invPolls.get(rowId) !== entry) return;
      if (Date.now() > deadline) {
        invPolls.delete(rowId);
        await loadNewer().catch(function () {});
        setCardFeedback(rowId, "等待手机回报超时，请点击「刷新状态」核实", true);
        return;
      }
      var controller = new AbortController();
      entry.controller = controller;
      var timeout = setTimeout(function () { controller.abort(); }, 15000);
      try {
        var response = await fetch(statusUrl, { credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" }, signal: controller.signal });
        var data = await response.json().catch(function () { return {}; });
        if (!response.ok || !data || typeof data !== "object") {
          var err = new Error(data.summary || data.notice || (typeof data.detail === "string" ? data.detail : "读取状态失败"));
          err.terminal = [400, 401, 403, 404].indexOf(response.status) !== -1;
          throw err;
        }
        failures = 0;
        if (stopped || invPolls.get(rowId) !== entry) return;
        if (data.done) {
          invPolls.delete(rowId);
          await loadNewer().catch(function () {});
          if (data.failed || data.ok === false) {
            setCardFeedback(rowId, data.summary || "操作未完成，请稍后重试", true);
          }
          return;
        }
        if (data.summary) setCardFeedback(rowId, data.summary, false);
        entry.timer = setTimeout(step, 1500);
      } catch (error) {
        if (stopped || invPolls.get(rowId) !== entry) return;
        if (error.terminal || ++failures >= 4) {
          invPolls.delete(rowId);
          await loadNewer().catch(function () {});
          setCardFeedback(rowId, error.message || "读取操作状态失败，请刷新状态核实", true);
          return;
        }
        entry.timer = setTimeout(step, 3000);
      } finally {
        clearTimeout(timeout);
        if (entry.controller === controller) entry.controller = null;
      }
    }
    entry.timer = setTimeout(step, 1500);
  }
  if (body) {
    body.addEventListener("click", async function (event) {
      var actionBtn = event.target.closest("[data-msg-inv-action]");
      if (!actionBtn || actionBtn.disabled) return;
      var card = actionBtn.closest("[data-msg-inv-card]");
      var row = actionBtn.closest(".wechat-message-row");
      if (!card || !row) return;
      var kind = actionBtn.dataset.msgInvAction;
      var actionUrl = validInvitationActionUrl(actionBtn.dataset.url || "");
      if (!actionUrl || (kind !== "accept" && kind !== "query")) return;
      event.preventDefault();
      var rowId = row.dataset.id;
      var buttons = Array.from(card.querySelectorAll("[data-msg-inv-action]"));
      var snapshots = buttons.map(function (btn) { return { btn: btn, html: btn.innerHTML, disabled: btn.disabled }; });
      buttons.forEach(function (btn) { btn.disabled = true; });
      actionBtn.setAttribute("aria-busy", "true");
      actionBtn.textContent = kind === "accept" ? "提交中…" : "查询中…";
      setCardFeedback(rowId, kind === "accept" ? "正在向手机提交同意请求…" : "正在向手机查询最新详情…", false);
      try {
        var csrf = getInvitationCsrf();
        var response = await fetch(actionUrl, {
          method: "POST",
          credentials: "same-origin",
          cache: "no-store",
          headers: { Accept: "application/json", "X-Requested-With": "fetch", "X-CSRF-Token": csrf },
        });
        var data = await response.json().catch(function () { return {}; });
        if (!response.ok || data.ok === false) {
          throw new Error(data.summary || data.notice || (typeof data.detail === "string" ? data.detail : "操作失败，请稍后重试"));
        }
        await loadNewer().catch(function () {});
        var nextStatusUrl = validOperationStatusUrl(data.status_url || "");
        if (data.done) {
          if (data.failed || data.ok === false) {
            setCardFeedback(rowId, data.summary || "操作未完成，请稍后重试", true);
          }
        } else if (nextStatusUrl) {
          setCardFeedback(rowId, data.summary || (kind === "accept" ? "已提交，等待手机回报…" : "正在查询，等待手机回报…"), false);
          pollInvitationStatus(rowId, nextStatusUrl);
        }
      } catch (error) {
        snapshots.forEach(function (snap) {
          if (snap.btn.isConnected) {
            snap.btn.disabled = snap.disabled;
            snap.btn.innerHTML = snap.html;
            snap.btn.removeAttribute("aria-busy");
          }
        });
        await loadNewer().catch(function () {});
        setCardFeedback(rowId, error.message || "操作失败，请稍后重试", true);
      }
    });
  }

  // ---- 发送框 / 能力 / @提及 / 引用 / 附件 ----
  function setTip(text, isError) {
    if (!tip) return;
    clearTimeout(tipTimer);
    tip.textContent = text;
    tip.classList.toggle("is-error", !!isError);
    if (text !== defaultTip) tipTimer = setTimeout(function () { tip.textContent = defaultTip; tip.classList.remove("is-error"); }, isError ? 6000 : 3500);
  }
  function capabilities() {
    if (!conversationId) return Promise.resolve({});
    if (!capabilitiesPromise) {
      var reqConv = conversationId;
      capabilitiesPromise = request("/messages/capabilities?conversation_id=" + encodeURIComponent(reqConv))
        .then(function (data) { return data.capabilities || {}; })
        .catch(function (error) { if (reqConv === conversationId) capabilitiesPromise = null; throw error; });
    }
    return capabilitiesPromise;
  }
  async function supports(kind) {
    try {
      var supported = await capabilities();
      if (supported && supported[kind]) return true;
      var names = { image: "发送图片", voice: "发送语音", video: "发送视频", emoji: "发送表情", file: "发送文件", quote: "引用回复", mention: "@ 群成员", revoke: "撤回消息" };
      setTip("当前渠道不支持" + names[kind], true);
    } catch (error) { setTip(error.message, true); }
    return false;
  }
  function refreshControls() {
    if (!form || !textarea || !sendButton) return;
    sendButton.disabled = sending || !conversationId || !canSend || (!file && !textarea.value.trim() && !mentions.length);
    textarea.disabled = sending || !canSend;
    if (attachmentType) attachmentType.disabled = sending || !canSend;
    toolButtons.forEach(function (tool) { tool.disabled = sending || !canSend; });
  }
  function syncComposerAccess() {
    var hasThread = !!conversationId;
    if (form) form.hidden = !hasThread || !canSend;
    if (readonlyBar) {
      readonlyBar.hidden = !hasThread || canSend;
      if (!canSend && readonlyText) {
        readonlyText.textContent = readonlyReason || "当前账号为只读权限，仅可查看历史消息";
      }
      if (readonlyRenew) {
        readonlyRenew.hidden = (readonlyReason || "").indexOf("订阅") === -1;
      }
    }
    refreshControls();
  }
  function autosize() {
    if (!textarea) return;
    textarea.style.height = "auto";
    textarea.style.height = Math.min(textarea.scrollHeight, 140) + "px";
  }
  function clearReply() {
    replyTo = "";
    if (reply) reply.hidden = true;
  }
  function releaseAttachmentImage() {
    if (attachmentUrl) URL.revokeObjectURL(attachmentUrl);
    attachmentUrl = "";
    if (attachmentImage) {
      attachmentImage.hidden = true;
      attachmentImage.removeAttribute("src");
    }
  }
  function clearFile() {
    file = null;
    if (fileInput) fileInput.value = "";
    if (attachment) attachment.hidden = true;
    releaseAttachmentImage();
    refreshControls();
  }
  function fileKinds(candidate) {
    var mime = candidate.type.toLowerCase(), name = candidate.name.toLowerCase();
    if (mime.indexOf("image/") === 0 || /\.(png|jpe?g|gif|webp|bmp|avif|heic)$/.test(name)) return ["file", "image", "emoji"];
    if (mime.indexOf("video/") === 0 || /\.(mp4|mov|m4v|webm|avi|mkv)$/.test(name)) return ["file", "video"];
    if (mime.indexOf("audio/") === 0 || /\.(mp3|wav|m4a|aac|ogg|opus|amr|silk|slik|flac)$/.test(name)) return ["file", "voice"];
    return ["file"];
  }
  function attachmentFormatSupported() {
    if (!form) return false;
    if (form.dataset.channelType === "wechat_ipad" && mediaType === "emoji"
        && (file.size > 8 * 1024 * 1024 || !/\.(gif|png|webp)$/i.test(file.name))) {
      setTip("请选择 8 MB 以内的 GIF、PNG 或 WebP 表情，或切换为文件发送", true);
      return false;
    }
    if (form.dataset.channelType === "wechat_ipad" && mediaType === "video" && !/\.mp4$/i.test(file.name)) {
      setTip("请选择 MP4 视频，或切换为文件发送", true);
      return false;
    }
    if (fileKinds(file).indexOf(mediaType) === -1) {
      setTip("该附件格式不支持当前发送类型，请切换为文件发送", true);
      return false;
    }
    return true;
  }
  async function setFile(candidate, kind) {
    if (!attachment || !attachmentType || !fileInput) return;
    if (!candidate.size || candidate.size > 25 * 1024 * 1024) {
      setTip("文件不能为空，且不能超过 25 MB", true);
      fileInput.value = "";
      return;
    }
    releaseAttachmentImage();
    file = candidate;
    var kinds = fileKinds(file);
    var requestedType = kind || (kinds.indexOf("image") !== -1 ? "image" : (kinds.indexOf("video") !== -1 ? "video" : "file"));
    mediaType = kinds.indexOf(requestedType) !== -1 ? requestedType : "file";
    var labels = { file: "文件", image: "图片", emoji: "表情", video: "视频", voice: "语音" };
    attachmentType.replaceChildren();
    kinds.forEach(function (value) {
      var option = document.createElement("option");
      option.value = value;
      option.textContent = labels[value];
      attachmentType.appendChild(option);
    });
    attachmentType.value = mediaType;
    attachment.querySelector("[data-file-preview]").textContent = file.name;
    attachment.hidden = false;
    if (kinds.indexOf("image") !== -1 && attachmentImage) {
      attachmentUrl = URL.createObjectURL(file);
      attachmentImage.src = attachmentUrl;
      attachmentImage.hidden = false;
    }
    clearReply();
    closeMentionPicker();
    renderMentions();
    refreshControls();
    if (requestedType !== mediaType) {
      setTip("该附件格式不支持所选类型，已保留附件，请按文件发送", true);
    } else if (await supports(mediaType)) {
      setTip("附件已就绪，确认类型后点击发送", false);
    }
  }
  function syncMentionTokens() {
    if (!textarea) return;
    var value = textarea.value;
    if (value === previousText) return;
    var prefix = 0, oldEnd = previousText.length, newEnd = value.length;
    while (prefix < oldEnd && prefix < newEnd && previousText[prefix] === value[prefix]) prefix += 1;
    while (oldEnd > prefix && newEnd > prefix && previousText[oldEnd - 1] === value[newEnd - 1]) { oldEnd -= 1; newEnd -= 1; }
    var shift = newEnd - oldEnd;
    mentions = mentions.filter(function (person) {
      if (person.end <= prefix) return true;
      if (person.start >= oldEnd) { person.start += shift; person.end += shift; return true; }
      return false;
    });
    previousText = value;
  }
  function mentionContent() {
    if (!textarea) return "";
    var content = textarea.value;
    mentions.slice().sort(function (a, b) { return b.start - a.start; }).forEach(function (person) {
      content = content.slice(0, person.start) + "{{mention:" + person.id + "}}" + content.slice(person.end);
    });
    return content.trim();
  }
  function renderMentions() {
    if (!mentionList) return;
    mentionList.replaceChildren();
    mentionList.hidden = !mentions.length;
    var shown = new Set();
    mentions.forEach(function (person) {
      if (shown.has(person.id)) return;
      shown.add(person.id);
      var chip = document.createElement("button");
      chip.type = "button";
      chip.textContent = "@" + person.name + " ×";
      chip.setAttribute("aria-label", "取消提及" + person.name);
      chip.addEventListener("click", function () {
        if (sending || !textarea) return;
        mentions.filter(function (item) { return item.id === person.id; }).sort(function (a, b) { return b.start - a.start; }).forEach(function (item) {
          textarea.setRangeText("", item.start, item.end, "end");
          syncMentionTokens();
        });
        renderMentions();
        autosize();
        refreshControls();
        scheduleDraftSave();
      });
      mentionList.appendChild(chip);
    });
  }
  function closeMentionPicker() {
    clearTimeout(mentionTimer);
    mentionSequence += 1;
    mentionQuery = null;
    mentionMembers = [];
    mentionActive = -1;
    if (mentionPicker) mentionPicker.hidden = true;
    if (textarea) {
      textarea.setAttribute("aria-expanded", "false");
      textarea.removeAttribute("aria-activedescendant");
    }
  }
  function mentionStatus(message) {
    if (!mentionPicker || !textarea) return;
    mentionMembers = [];
    mentionActive = -1;
    mentionPicker.replaceChildren();
    var status = document.createElement("div");
    status.className = "wechat-mention-picker-status";
    status.setAttribute("role", "status");
    status.textContent = message;
    mentionPicker.appendChild(status);
    textarea.removeAttribute("aria-activedescendant");
  }
  function highlightMention() {
    if (!mentionPicker || !textarea) return;
    mentionPicker.querySelectorAll("[data-member-index]").forEach(function (option, index) { option.setAttribute("aria-selected", String(index === mentionActive)); });
    var option = mentionPicker.querySelector('[data-member-index="' + mentionActive + '"]');
    if (option) {
      textarea.setAttribute("aria-activedescendant", option.id);
      option.scrollIntoView({ block: "nearest" });
    }
  }
  function renderMentionMembers(members, hasMoreMembers) {
    if (!mentionPicker) return;
    mentionMembers = members;
    if (!members.length) { mentionStatus("没有找到群成员，请换个名字搜索"); return; }
    mentionActive = 0;
    mentionPicker.replaceChildren();
    members.forEach(function (member, index) {
      var option = document.createElement("button");
      option.type = "button";
      option.tabIndex = -1;
      option.id = "wechat-mention-option-" + index;
      option.dataset.memberIndex = String(index);
      option.setAttribute("role", "option");
      option.setAttribute("aria-label", member.id === "notify@all" ? "@所有人" : member.name);
      var avatar = document.createElement("span");
      avatar.className = "wechat-avatar";
      if (member.avatar_url) {
        var image = document.createElement("img");
        image.src = member.avatar_url;
        image.alt = "";
        image.referrerPolicy = "no-referrer";
        avatar.appendChild(image);
      } else avatar.textContent = member.initial || member.name.slice(0, 1);
      var name = document.createElement("span");
      name.textContent = member.id === "notify@all" ? "@所有人" : member.name;
      option.append(avatar, name);
      mentionPicker.appendChild(option);
    });
    if (hasMoreMembers) {
      var moreHint = document.createElement("div");
      moreHint.className = "wechat-mention-picker-status";
      moreHint.textContent = "继续输入名字，查找更多群成员";
      mentionPicker.appendChild(moreHint);
    }
    highlightMention();
  }
  function scheduleMentionSearch() {
    if (!textarea || !mentionPicker || !form || center.dataset.chatType !== "group" || sending || !canSend) { closeMentionPicker(); return; }
    var caret = textarea.selectionStart;
    var match = textarea.selectionStart === textarea.selectionEnd && textarea.value.slice(0, caret).match(/@([^\s@]{0,50})$/u);
    if (!match || mentions.some(function (person) { return person.start < caret && caret <= person.end; })) { closeMentionPicker(); return; }
    clearTimeout(mentionTimer);
    var sequence = ++mentionSequence;
    mentionQuery = { start: caret - match[0].length, end: caret, text: match[1] };
    mentionPicker.hidden = false;
    textarea.setAttribute("aria-expanded", "true");
    mentionPicker.style.maxHeight = Math.max(80, Math.min(240, form.getBoundingClientRect().top - threadEl.getBoundingClientRect().top - 12)) + "px";
    mentionStatus("正在加载群成员…");
    mentionTimer = setTimeout(async function () {
      try {
        var supported = await capabilities();
        if (sequence !== mentionSequence) return;
        if (!supported.mention) { closeMentionPicker(); setTip("当前渠道不支持 @ 群成员", true); return; }
        var query = new URLSearchParams({ conversation_id: conversationId, q: mentionQuery.text });
        var data = await request("/messages/mention-members?" + query.toString());
        if (sequence !== mentionSequence) return;
        renderMentionMembers(Array.isArray(data.members) ? data.members : [], data.has_more);
      } catch (_error) {
        if (sequence === mentionSequence) mentionStatus("群成员加载失败，请继续输入重试");
      }
    }, 150);
  }
  function insertMention(member) {
    if (sending || !textarea || !canSend) return;
    syncMentionTokens();
    var ids = new Set(mentions.map(function (person) { return person.id; }));
    if (ids.size >= 20 && !ids.has(member.id)) { setTip("一次最多 @ 20 位群成员", true); return; }
    var start = mentionQuery ? mentionQuery.start : textarea.selectionStart;
    var end = mentionQuery ? mentionQuery.end : textarea.selectionEnd;
    var token = "@" + member.name + "\u2005";
    if (textarea.value.length - (end - start) + token.length > textarea.maxLength) { setTip("消息太长，无法插入提及", true); return; }
    textarea.setRangeText(token, start, end, "end");
    syncMentionTokens();
    mentions.push({ id: member.id, name: member.name, start: start, end: start + token.length });
    closeMentionPicker();
    renderMentions();
    autosize();
    refreshControls();
    scheduleDraftSave();
    textarea.focus();
  }

  // ---- 右键 / 长按 / 悬停快捷操作统一调度 ----
  function closeMenu(restoreFocus) {
    if (!menu) return;
    menu.hidden = true;
    if (restoreFocus && menuRow && menuRow.isConnected) {
      var bubble = menuRow.querySelector(".wechat-message-bubble");
      if (bubble) bubble.focus();
    }
  }
  function showMenu(target, x, y) {
    if (!menu || !canSend || sending) return false;
    var row = target.closest(".wechat-message-row");
    if (!row || row.dataset.status === "revoked") return false;
    var avatar = !!target.closest(".wechat-avatar");
    var mentionButton = menu.querySelector('[data-message-action="mention"]');
    var quoteButton = menu.querySelector('[data-message-action="quote"]');
    var revokeButton = menu.querySelector('[data-message-action="revoke"]');
    var isGroup = center.dataset.chatType === "group";
    mentionButton.hidden = !(isGroup && row.dataset.own !== "1" && row.dataset.senderId);
    quoteButton.hidden = avatar && !mentionButton.hidden;
    revokeButton.hidden = avatar || row.dataset.own !== "1" || row.dataset.revokeState === "unknown" || row.dataset.revokeState === "dispatching";
    if (!mentionButton.hidden) mentionButton.textContent = "@ " + row.dataset.senderName;
    if (quoteButton.hidden && mentionButton.hidden && revokeButton.hidden) return false;
    menuRow = row;
    menu.hidden = false;
    menu.style.left = Math.max(8, Math.min(x, window.innerWidth - menu.offsetWidth - 8)) + "px";
    menu.style.top = Math.max(8, Math.min(y, window.innerHeight - menu.offsetHeight - 8)) + "px";
    var first = menu.querySelector("button:not([hidden])");
    if (first) first.focus();
    return true;
  }

  async function triggerMessageAction(kind, row, triggerBtn) {
    if (!row || !canSend || sending || row.dataset.status === "revoked") return;
    if (!await supports(kind)) return;
    if (kind === "quote") {
      clearFile();
      replyTo = row.dataset.id;
      if (reply) {
        reply.querySelector("[data-reply-preview]").textContent = row.dataset.senderName + "：" + row.dataset.preview;
        reply.hidden = false;
      }
      if (textarea) textarea.focus();
    } else if (kind === "mention") {
      insertMention({ id: row.dataset.senderId, name: row.dataset.senderName });
    } else if (kind === "revoke") {
      if (row.dataset.revokeState === "pending") { setTip("消息正在撤回，请稍候", false); return; }
      if (Number(row.dataset.revokeUntil) > 0 && Date.now() >= Number(row.dataset.revokeUntil)) {
        setTip("发送已超过 2 分钟，无法撤回", true);
        return;
      }
      var preview = String(row.dataset.preview || "").trim();
      if (preview.length > 40) preview = preview.slice(0, 40) + "…";
      var confirmed = false;
      if (window.appDialog && typeof window.appDialog.confirm === "function") {
        confirmed = await window.appDialog.confirm({
          title: "撤回这条消息？",
          message: preview ? "将撤回：“" + preview + "”，撤回后无法恢复。" : "撤回后无法恢复。",
          tone: "danger",
          confirmText: "确认撤回",
          cancelText: "取消",
        });
      }
      if (!confirmed) return;
      var payload = new FormData();
      payload.set("conversation_id", conversationId);
      payload.set("message_id", row.dataset.id);
      payload.set("csrf_token", form && form.elements.csrf_token ? form.elements.csrf_token.value : getInvitationCsrf());
      if (triggerBtn) triggerBtn.disabled = true;
      try {
        var result = await request("/messages/revoke", { method: "POST", body: payload });
        setTip(result.notice || "撤回请求已提交", !result.ok);
        await loadNewer().catch(function () {});
      } catch (error) { setTip(error.message, true); }
      finally { if (triggerBtn) triggerBtn.disabled = false; }
    }
  }

  if (body) {
    // 桌面气泡侧边悬停/聚焦快捷操作条点击
    body.addEventListener("click", function (event) {
      var quickBtn = event.target.closest("[data-quick-action]");
      if (!quickBtn || quickBtn.disabled) return;
      var row = quickBtn.closest(".wechat-message-row");
      if (!row) return;
      event.preventDefault();
      triggerMessageAction(quickBtn.dataset.quickAction, row, quickBtn);
    });

    // 右键与 Shift+F10
    body.addEventListener("contextmenu", function (event) {
      if (event.target.closest(".wechat-message-bubble, .wechat-avatar") && showMenu(event.target, event.clientX, event.clientY)) event.preventDefault();
    });
    body.addEventListener("keydown", function (event) {
      if (event.key !== "ContextMenu" && !(event.shiftKey && event.key === "F10")) return;
      var rect = event.target.getBoundingClientRect();
      if (showMenu(event.target, rect.left, rect.bottom)) event.preventDefault();
    });

    // 触屏长按 >= 450ms 呼出菜单，滑动 >= 10px 立即取消防误触
    var pressTimer = null, pressStartX = 0, pressStartY = 0, pressBubble = null;
    function cancelPress() {
      if (pressTimer) { clearTimeout(pressTimer); pressTimer = null; }
      if (pressBubble) { pressBubble.classList.remove("is-pressing"); pressBubble = null; }
    }
    body.addEventListener("touchstart", function (event) {
      cancelPress();
      if (!canSend || sending || event.touches.length !== 1) return;
      var target = event.target.closest(".wechat-message-bubble, .wechat-avatar");
      var row = target ? target.closest(".wechat-message-row") : null;
      if (!target || !row || row.dataset.status === "revoked") return;
      var touch = event.touches[0];
      pressStartX = touch.clientX;
      pressStartY = touch.clientY;
      pressBubble = target.classList.contains("wechat-message-bubble") ? target : null;
      if (pressBubble) pressBubble.classList.add("is-pressing");
      pressTimer = setTimeout(function () {
        var x = touch.clientX, y = touch.clientY;
        cancelPress();
        if (navigator.vibrate) try { navigator.vibrate(10); } catch (_err) {}
        showMenu(target, x, y);
      }, 450);
    }, { passive: true });
    body.addEventListener("touchmove", function (event) {
      if (!pressTimer || !event.touches.length) return;
      var touch = event.touches[0];
      if (Math.hypot(touch.clientX - pressStartX, touch.clientY - pressStartY) >= 10) cancelPress();
    }, { passive: true });
    body.addEventListener("touchend", cancelPress, { passive: true });
    body.addEventListener("touchcancel", cancelPress, { passive: true });
    body.addEventListener("scroll", function () { closeMenu(false); cancelPress(); }, { passive: true });
  }

  document.addEventListener("click", function (event) {
    if (menu && !menu.contains(event.target)) closeMenu(false);
    if (mentionPicker && textarea && event.target !== textarea && !mentionPicker.contains(event.target)) closeMentionPicker();
  });
  window.addEventListener("resize", function () { closeMenu(false); });

  if (menu) {
    menu.addEventListener("keydown", function (event) {
      if (event.key === "Escape") { closeMenu(true); event.preventDefault(); return; }
      if (event.key === "Tab") { closeMenu(false); return; }
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
      event.preventDefault();
      var items = Array.from(menu.querySelectorAll("button:not([hidden]):not(:disabled)"));
      if (!items.length) return;
      var next = items.indexOf(document.activeElement) + (event.key === "ArrowDown" ? 1 : -1);
      items[(next + items.length) % items.length].focus();
    });
    menu.addEventListener("click", function (event) {
      var action = event.target.closest("[data-message-action]"), row = menuRow;
      if (!action || !row || sending) return;
      closeMenu(false);
      triggerMessageAction(action.dataset.messageAction, row, action);
    });
  }

  // ---- 局部异步切会话（switchSeq + AbortController 防竞态串台） ----
  async function switchConversation(nextId, opts) {
    var options = opts || {};
    var targetId = String(nextId || "");
    if (!targetId) {
      center.classList.remove("is-thread-open");
      return;
    }
    if (file && window.appDialog && typeof window.appDialog.confirm === "function") {
      var ok = await window.appDialog.confirm({
        title: "切换会话？",
        message: "切换会话将清空当前未发送的附件（文字草稿会自动保留）。",
        tone: "default",
        confirmText: "确认切换",
        cancelText: "取消",
      });
      if (!ok) return;
    }
    if (textarea && conversationId && canSend) {
      clearTimeout(draftTimer);
      writeDraft(conversationId, textarea.value);
    }
    var prevId = conversationId;
    clearReply();
    clearFile();
    closeMentionPicker();
    closeMenu(false);
    stopInvitationPolls();
    clearTimeout(pollTimer);
    if (switchController) switchController.abort();

    var seq = ++switchSeq;
    var controller = new AbortController();
    switchController = controller;
    pendingRetryConvId = "";
    if (threadError) threadError.hidden = true;
    if (threadEl) threadEl.classList.add("is-loading");
    center.classList.add("is-thread-open");

    if (convScroll) {
      convScroll.querySelectorAll(".wechat-conversation-item").forEach(function (link) {
        var isTarget = link.dataset.conversationId === targetId;
        link.classList.toggle("active", isTarget);
        if (isTarget) {
          link.setAttribute("aria-current", "page");
          unreadMap.delete(targetId);
          seenMap.set(targetId, Math.max(seenMap.get(targetId) || 0, Number(link.dataset.latestMessageId || 0)));
          renderUnread(link, targetId);
        } else {
          link.removeAttribute("aria-current");
        }
        if (link.dataset.conversationId === prevId) renderItemPreview(link);
      });
    }

    try {
      var data = await request("/messages/thread?conversation_id=" + encodeURIComponent(targetId), { signal: controller.signal });
      if (seq !== switchSeq) return;
      conversationId = String(data.conversation_id || targetId);
      center.dataset.conversationId = conversationId;
      hasMore = !!data.has_more;
      center.dataset.hasMore = hasMore ? "1" : "0";
      center.dataset.chatType = data.chat_type || "";
      canSend = data.can_send !== false;
      readonlyReason = data.readonly_reason || "";
      center.dataset.canSend = canSend ? "1" : "0";
      center.dataset.readonlyReason = readonlyReason;
      capabilitiesPromise = data.capabilities ? Promise.resolve(data.capabilities) : null;

      if (threadHead) threadHead.hidden = false;
      if (threadTitle) threadTitle.textContent = data.display_name || "";
      if (threadKind) threadKind.textContent = data.kind_label || "";
      if (threadRoomSep && threadRoomLink) {
        var hasRoom = !!data.chatroom_href;
        threadRoomSep.hidden = !hasRoom;
        threadRoomLink.hidden = !hasRoom;
        if (hasRoom) threadRoomLink.href = data.chatroom_href;
      }
      resetMessageCount();
      if (totalWrap && totalValue) {
        totalValue.textContent = String(data.total != null ? data.total : 0);
        totalWrap.hidden = false;
      }
      if (body) {
        body.innerHTML = '<div class="wechat-load-hint" id="wechat-load-hint" hidden></div>' + (data.html || '<div class="wechat-empty">当前会话暂无消息</div>');
        hint = document.getElementById("wechat-load-hint");
        scanCovers(body);
        syncRowQuickActions();
      }
      if (form) {
        if (form.elements.conversation_id) form.elements.conversation_id.value = conversationId;
        form.dataset.channelType = data.channel_type || "";
      }
      syncComposerAccess();

      if (textarea) {
        mentions = [];
        textarea.value = canSend ? readDraft(conversationId) : "";
        previousText = textarea.value;
        renderMentions();
        autosize();
        refreshControls();
      }
      if (convScroll) {
        convScroll.querySelectorAll(".wechat-conversation-item").forEach(function (link) {
          renderItemPreview(link);
        });
      }

      if (!options.fromPopstate) {
        var nextUrl = options.href || buildThreadUrl(conversationId);
        history.pushState({ conversationId: conversationId }, "", nextUrl);
      }
      pendingNewCount = 0;
      stickToBottom = true;
      updateNewPill();
      pollFailures = 0;
      updateConnBanner();
      document.dispatchEvent(new CustomEvent("messages:thread-loaded", { detail: { conversationId: Number(conversationId) } }));
      toBottom();
      fillIfShort();
      schedulePoll();
    } catch (error) {
      if (seq !== switchSeq) return;
      if (error && error.name === "AbortError") return;
      pendingRetryConvId = targetId;
      // 失败回滚左栏高亮至当前实际展示的 prevId，避免左栏 B、右栏 A 错位
      if (convScroll) {
        convScroll.querySelectorAll(".wechat-conversation-item").forEach(function (link) {
          var isPrev = !!prevId && link.dataset.conversationId === prevId;
          link.classList.toggle("active", isPrev);
          if (isPrev) link.setAttribute("aria-current", "page");
          else link.removeAttribute("aria-current");
          if (link.dataset.conversationId === prevId) renderItemPreview(link);
        });
      }
      if (threadError && threadErrorText) {
        threadErrorText.textContent = (error && error.message) || "加载会话失败，请稍后重试";
        threadError.hidden = false;
      }
    } finally {
      if (seq === switchSeq) {
        if (threadEl) threadEl.classList.remove("is-loading");
        if (switchController === controller) switchController = null;
      }
    }
  }

  if (convScroll) {
    convScroll.addEventListener("click", function (event) {
      var link = event.target.closest(".wechat-conversation-item");
      if (!link) return;
      // 放行新标签页操作（Ctrl/Cmd/Shift/中键）
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
      event.preventDefault();
      var targetId = link.dataset.conversationId || "";
      if (!targetId) return;
      if (targetId === conversationId && center.classList.contains("is-thread-open") && (!threadError || threadError.hidden)) return;
      switchConversation(targetId, { href: link.getAttribute("href") || buildThreadUrl(targetId) });
    });
  }
  if (threadRetry) {
    threadRetry.addEventListener("click", function () {
      var retryId = pendingRetryConvId || conversationId;
      if (retryId) switchConversation(retryId, { fromPopstate: true });
    });
  }
  if (backBtn) {
    backBtn.addEventListener("click", function () {
      if (textarea && conversationId && canSend) {
        clearTimeout(draftTimer);
        writeDraft(conversationId, textarea.value);
      }
      center.classList.remove("is-thread-open");
      if (convScroll && conversationId) {
        var link = convScroll.querySelector('.wechat-conversation-item[data-conversation-id="' + conversationId + '"]');
        if (link) renderItemPreview(link);
      }
      history.pushState({ conversationId: "" }, "", buildThreadUrl(""));
    });
  }
  window.addEventListener("popstate", function () {
    var nextId = new URLSearchParams(window.location.search).get("conversation_id") || "";
    if (!nextId) {
      center.classList.remove("is-thread-open");
      return;
    }
    switchConversation(nextId, { fromPopstate: true });
  });

  // ---- 发送逻辑 ----
  async function addVideoPreview(payload, clip) {
    var video = document.createElement("video"), url = URL.createObjectURL(clip), timer;
    video.preload = "auto";
    video.muted = true;
    video.playsInline = true;
    try {
      await new Promise(function (resolve, reject) {
        function fail() { reject(new Error("无法读取 MP4 视频，请选择浏览器可播放的视频或按文件发送")); }
        timer = setTimeout(fail, 12000);
        video.onerror = fail;
        video.onloadeddata = resolve;
        video.src = url;
      });
      if (!video.videoWidth || !video.videoHeight || !Number.isFinite(video.duration) || video.duration <= 0 || video.duration > 86400) {
        throw new Error("视频画面或时长无效");
      }
      var canvas = document.createElement("canvas"), scale = Math.min(1, 480 / Math.max(video.videoWidth, video.videoHeight));
      canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
      canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
      canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
      var cover = await new Promise(function (resolve) { canvas.toBlob(resolve, "image/jpeg", 0.82); });
      if (!cover) throw new Error("未能生成视频封面");
      payload.set("video_cover", cover, "cover.jpg");
      payload.set("play_length", String(Math.ceil(video.duration)));
    } finally {
      clearTimeout(timer);
      video.onerror = video.onloadeddata = null;
      video.removeAttribute("src");
      video.load();
      URL.revokeObjectURL(url);
    }
  }
  async function send() {
    if (!form || !textarea || !canSend || !conversationId) return;
    if (sending || (!file && !textarea.value.trim() && !mentions.length)) return;
    syncMentionTokens();
    closeMentionPicker();
    sending = true;
    refreshControls();
    if (file && (!attachmentFormatSupported() || !await supports(mediaType))) {
      sending = false;
      refreshControls();
      return;
    }
    var sendingFile = !!file;
    var sendingConv = conversationId;
    var payload = new FormData(form);
    payload.set("conversation_id", sendingConv);
    payload.set("content", sendingFile ? "" : mentionContent());
    payload.set("message_type", file ? mediaType : "text");
    if (file) payload.set("file", file, file.name);
    if (replyTo) payload.set("reply_to_id", replyTo);
    payload.set("mention_ids", JSON.stringify(sendingFile ? [] : Array.from(new Set(mentions.map(function (person) { return person.id; })))));
    setTip("发送中…", false);
    try {
      if (mediaType === "video" && sendingFile && form.dataset.channelType === "wechat_ipad") await addVideoPreview(payload, file);
      var result = await request("/messages/send", { method: "POST", body: payload });
      if (result.unconfirmed && sendingFile) clearFile();
      if (result.ok) {
        if (!sendingFile) {
          textarea.value = "";
          clearDraft(sendingConv);
          mentions = [];
        }
        clearFile();
        clearReply();
        previousText = textarea.value;
        renderMentions();
        autosize();
        stickToBottom = true;
        pendingNewCount = 0;
        updateNewPill();
      }
      setTip(result.notice || (result.ok ? "消息已提交" : "发送失败，请稍后再试"), !result.ok);
      await loadNewer().catch(function () {});
    } catch (error) { setTip(error.message || "网络异常，发送失败", true); }
    finally { sending = false; refreshControls(); if (textarea && canSend) textarea.focus(); }
  }

  if (form && textarea) {
    if (canSend && conversationId) {
      var initialDraft = readDraft(conversationId);
      if (initialDraft && !textarea.value) {
        textarea.value = initialDraft;
        previousText = initialDraft;
        autosize();
      }
    }
    if (attachmentImage) attachmentImage.addEventListener("error", function () { attachmentImage.hidden = true; });
    if (attachmentType) attachmentType.addEventListener("change", async function () {
      if (!file || sending) return;
      mediaType = attachmentType.value;
      if (attachmentFormatSupported() && await supports(mediaType)) setTip("已切换发送类型，点击发送", false);
    });
    if (mentionPicker) {
      mentionPicker.addEventListener("mousedown", function (event) { event.preventDefault(); });
      mentionPicker.addEventListener("click", function (event) {
        var option = event.target.closest("[data-member-index]");
        if (option && mentionMembers[Number(option.dataset.memberIndex)]) insertMention(mentionMembers[Number(option.dataset.memberIndex)]);
      });
    }
    var clearReplyBtn = form.querySelector("[data-clear-reply]");
    var clearFileBtn = form.querySelector("[data-clear-file]");
    if (clearReplyBtn) clearReplyBtn.addEventListener("click", function () { if (!sending) clearReply(); });
    if (clearFileBtn) clearFileBtn.addEventListener("click", function () { if (!sending) clearFile(); });
    toolButtons.forEach(function (tool) {
      tool.addEventListener("click", async function () {
        var kind = tool.dataset.sendMedia;
        if (sending || !canSend || !await supports(kind)) return;
        pickedType = kind;
        fileInput.accept = { image: "image/*", voice: "audio/*,.silk,.slik,.amr", video: "video/*", emoji: "image/gif,image/png,image/webp", file: "" }[kind];
        if (kind === "video" && form.dataset.channelType === "wechat_ipad") fileInput.accept = ".mp4,video/mp4";
        fileInput.value = "";
        fileInput.click();
      });
    });
    if (fileInput) fileInput.addEventListener("change", function () {
      if (fileInput.files.length) setFile(fileInput.files[0], pickedType);
    });
    textarea.addEventListener("paste", function (event) {
      if (!event.clipboardData || !canSend) return;
      var pasted = Array.from(event.clipboardData.files || []);
      if (!pasted.length) return;
      event.preventDefault();
      if (sending) { setTip("正在发送，请稍后再粘贴附件", true); return; }
      var text = event.clipboardData.getData("text/plain");
      if (text) {
        var available = textarea.maxLength - textarea.value.length + textarea.selectionEnd - textarea.selectionStart;
        text = text.slice(0, Math.max(0, available));
        textarea.setRangeText(text, textarea.selectionStart, textarea.selectionEnd, "end");
        syncMentionTokens();
        renderMentions();
        autosize();
        refreshControls();
        scheduleDraftSave();
      }
      if (pasted.length > 1) { setTip("一次只能添加 1 个附件，请分别粘贴", true); return; }
      if (file) { setTip("已有待发送附件，请先发送或取消后再粘贴", true); return; }
      setFile(pasted[0]);
    });
    textarea.addEventListener("input", function (event) {
      syncMentionTokens();
      renderMentions();
      autosize();
      refreshControls();
      scheduleDraftSave();
      if (event.isComposing) closeMentionPicker();
      else scheduleMentionSearch();
    });
    textarea.addEventListener("compositionend", scheduleMentionSearch);
    textarea.addEventListener("click", scheduleMentionSearch);
    textarea.addEventListener("keyup", function (event) { if (["ArrowLeft", "ArrowRight", "Home", "End"].indexOf(event.key) !== -1) scheduleMentionSearch(); });
    textarea.addEventListener("keydown", function (event) {
      if (event.isComposing || event.keyCode === 229) return;
      if (mentionPicker && !mentionPicker.hidden) {
        if (event.key === "Escape") { event.preventDefault(); closeMentionPicker(); return; }
        if (event.key === "Tab") { closeMentionPicker(); return; }
        if ((event.key === "ArrowDown" || event.key === "ArrowUp") && mentionMembers.length) {
          event.preventDefault();
          mentionActive = (mentionActive + (event.key === "ArrowDown" ? 1 : -1) + mentionMembers.length) % mentionMembers.length;
          highlightMention();
          return;
        }
        if (event.key === "Enter" && !event.shiftKey) {
          event.preventDefault();
          if (mentionMembers[mentionActive]) insertMention(mentionMembers[mentionActive]);
          else setTip("请先选择群成员，或按 Esc 关闭选择", false);
          return;
        }
      }
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) { event.preventDefault(); send(); }
      if (event.key === "Escape") clearReply();
    });
    form.addEventListener("submit", function (event) { event.preventDefault(); send(); });
    refreshControls();
  }

  // ---- 初始化 ----
  syncRowQuickActions();
  syncComposerAccess();
  scheduleList();
  if (conversationId) {
    capabilities().catch(function () {});
    toBottom();
    fillIfShort();
    schedulePoll();
  }
})();
