/* AI 助手 → 记忆管理工作台：左栏即时搜库/分类过滤、切库防竞态、250ms 防抖搜词、去重分页、单条删除与手动整理去噪。 */
(function () {
  "use strict";

  var workbench = document.querySelector("[data-mem-workbench]");
  if (!workbench) return;

  var canEdit = workbench.dataset.canEdit === "true";
  var csrfToken = workbench.dataset.csrfToken || "";
  var currentBankId = workbench.dataset.selectedBank || "";
  var currentTotal = Number(workbench.dataset.selectedTotal || 0);
  var pageSize = Number(workbench.dataset.pageSize || 30);
  var hasMore = workbench.dataset.hasMore === "true";

  var bankSearch = document.getElementById("mem-bank-search");
  var bankSearchClear = document.getElementById("mem-bank-search-clear");
  var bankReset = document.getElementById("mem-bank-reset");
  var bankList = document.getElementById("mem-bank-list");
  var bankEmpty = document.getElementById("mem-bank-empty");
  var kindBtns = Array.from(workbench.querySelectorAll("[data-mem-kind-filter]"));
  var detailEl = workbench.querySelector("[data-mem-detail]");
  var detailTitle = document.getElementById("mem-detail-title");
  var detailKind = document.getElementById("mem-detail-kind");
  var detailCount = document.getElementById("mem-detail-count");
  var dreamSummary = document.getElementById("mem-dream-summary");
  var consolidateBtn = document.getElementById("mem-consolidate-btn");
  var consolidateLabel = consolidateBtn ? consolidateBtn.querySelector("[data-mem-consolidate-label]") : null;
  var entrySearch = document.getElementById("mem-entry-search");
  var entrySearchClear = document.getElementById("mem-entry-search-clear");
  var entryStats = document.getElementById("mem-entry-stats");
  var loadError = document.getElementById("mem-load-error");
  var loadErrorText = document.getElementById("mem-load-error-text");
  var loadRetry = document.getElementById("mem-load-retry");
  var entryList = document.getElementById("mem-entry-list");
  var entryEmpty = document.getElementById("mem-entry-empty");
  var entryEmptyText = document.getElementById("mem-entry-empty-text");
  var entryReset = document.getElementById("mem-entry-reset");
  var loadMoreWrap = document.getElementById("mem-load-more");
  var loadMoreBtn = document.getElementById("mem-load-more-btn");

  var activeKind = "all";
  var switchSeq = 0;
  var activeController = null;
  var appendController = null;
  var searchTimer = null;
  var currentQuery = "";
  var currentOffset = entryList ? entryList.querySelectorAll("[data-memory-id]").length : 0;
  var currentMatched = currentTotal;
  var consolidating = false;
  var lastFailedRequest = null;

  function toast(message, tone) {
    if (window.appToast) window.appToast(message, tone);
  }

  function getBankBtn(bankId) {
    if (!bankList || !bankId) return null;
    return Array.from(bankList.querySelectorAll("[data-mem-bank-btn]")).find(function (btn) {
      return btn.dataset.bankId === bankId;
    }) || null;
  }

  function setBankActive(bankId) {
    if (!bankList) return;
    bankList.querySelectorAll("[data-mem-bank-btn]").forEach(function (btn) {
      var active = btn.dataset.bankId === bankId;
      btn.classList.toggle("is-active", active);
      if (active) btn.setAttribute("aria-current", "true");
      else btn.removeAttribute("aria-current");
    });
  }

  function updateCounts(total, matched) {
    currentTotal = Math.max(0, Number(total || 0));
    if (typeof matched === "number") currentMatched = Math.max(0, matched);
    else if (!currentQuery) currentMatched = currentTotal;
    if (detailCount) detailCount.textContent = String(currentTotal);
    var btn = getBankBtn(currentBankId);
    if (btn) {
      btn.dataset.bankCount = String(currentTotal);
      var badge = btn.querySelector("[data-bank-badge]");
      if (badge) badge.textContent = String(currentTotal);
    }
    var shown = entryList ? entryList.querySelectorAll("[data-memory-id]").length : 0;
    if (entryStats) {
      entryStats.textContent = currentQuery
        ? ("匹配 " + currentMatched + " 条（已显示 " + shown + "）")
        : ("已显示 " + shown + " / 共 " + currentTotal + " 条");
    }
    if (consolidateBtn && !consolidating) {
      consolidateBtn.disabled = currentTotal === 0;
      if (currentTotal === 0) consolidateBtn.setAttribute("title", "暂无可整理内容");
      else consolidateBtn.removeAttribute("title");
    }
    if (loadMoreWrap && loadMoreBtn) {
      var remain = Math.max(0, (currentQuery ? currentMatched : currentTotal) - shown);
      loadMoreWrap.hidden = !hasMore;
      loadMoreBtn.textContent = remain > 0 ? ("加载更多（剩余 " + remain + " 条）") : "加载更多";
    }
  }

  function syncEmptyState() {
    if (!entryEmpty || !entryEmptyText) return;
    var count = entryList ? entryList.querySelectorAll("[data-memory-id]").length : 0;
    if (count > 0) {
      entryEmpty.hidden = true;
      return;
    }
    entryEmpty.hidden = false;
    if (currentQuery) {
      entryEmptyText.textContent = "没有找到包含「" + currentQuery + "」的记忆";
      if (entryReset) entryReset.hidden = false;
    } else {
      entryEmptyText.textContent = "该会话暂未记录长期记忆";
      if (entryReset) entryReset.hidden = true;
    }
  }

  function updateDreamSummary(dream) {
    if (!dreamSummary) return;
    if (dream && dream.summary_text) dreamSummary.textContent = dream.summary_text;
    else dreamSummary.textContent = "每日 03:00 自动整理去噪";
  }

  function resolveEntryTime(entry) {
    if (entry.time_label) return entry.time_label;
    if (entry.date_label && entry.date_label !== "-") return entry.date_label;
    return "";
  }

  function createEntryRow(entry) {
    var row = document.createElement("article");
    row.className = "mem-entry-row";
    row.dataset.memoryId = String(entry.id || "");
    row.dataset.memoryText = String(entry.text || "");

    var main = document.createElement("div");
    main.className = "mem-entry-main";
    var text = document.createElement("div");
    text.className = "mem-entry-text";
    text.textContent = String(entry.text || "");
    main.appendChild(text);

    var timeLabel = resolveEntryTime(entry);
    if (entry.fact_type_label || timeLabel) {
      var meta = document.createElement("div");
      meta.className = "mem-entry-meta";
      if (entry.fact_type_label) {
        var tag = document.createElement("span");
        tag.className = "mem-type-tag";
        tag.textContent = entry.fact_type_label;
        meta.appendChild(tag);
      }
      if (timeLabel) {
        var time = document.createElement("span");
        time.textContent = timeLabel;
        meta.appendChild(time);
      }
      main.appendChild(meta);
    }
    row.appendChild(main);

    if (canEdit) {
      var del = document.createElement("button");
      del.type = "button";
      del.className = "mem-delete-btn";
      del.setAttribute("data-mem-delete", "");
      del.setAttribute("aria-label", "删除此条记忆");
      del.setAttribute("title", "删除此条记忆");
      var icon = document.createElement("span");
      icon.className = "i i-trash";
      icon.setAttribute("aria-hidden", "true");
      del.appendChild(icon);
      row.appendChild(del);
    }
    return row;
  }

  function appendItems(items, replace) {
    if (!entryList) return;
    if (replace) entryList.replaceChildren();
    var known = new Set(Array.from(entryList.querySelectorAll("[data-memory-id]")).map(function (el) { return el.dataset.memoryId; }));
    (items || []).forEach(function (entry) {
      var id = String(entry.id || "");
      if (!id || known.has(id)) return;
      known.add(id);
      entryList.appendChild(createEntryRow(entry));
    });
  }

  // ---- 左栏搜库与类型过滤（零命中保留右栏当前库） ----
  function applyBankFilter() {
    if (!bankList) return;
    var raw = bankSearch ? bankSearch.value : "";
    var kw = raw.trim().toLowerCase();
    if (bankSearchClear) bankSearchClear.hidden = !raw;
    var matched = 0;
    bankList.querySelectorAll("li[data-mem-bank-li]").forEach(function (li) {
      var btn = li.querySelector("[data-mem-bank-btn]");
      if (!btn) return;
      var kindOk = activeKind === "all" || btn.dataset.bankKind === activeKind;
      var textOk = !kw || (btn.dataset.searchText || "").indexOf(kw) !== -1;
      var show = kindOk && textOk;
      li.hidden = !show;
      if (show) matched += 1;
    });
    if (bankEmpty) bankEmpty.hidden = matched > 0;
  }

  if (bankSearch) {
    bankSearch.addEventListener("input", applyBankFilter);
    bankSearch.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && bankSearch.value) {
        event.preventDefault();
        bankSearch.value = "";
        applyBankFilter();
      }
    });
  }
  if (bankSearchClear) {
    bankSearchClear.addEventListener("click", function () {
      if (!bankSearch) return;
      bankSearch.value = "";
      applyBankFilter();
      bankSearch.focus();
    });
  }
  if (bankReset) {
    bankReset.addEventListener("click", function () {
      activeKind = "all";
      kindBtns.forEach(function (b) {
        var isAll = b.dataset.memKindFilter === "all";
        b.classList.toggle("is-active", isAll);
        b.setAttribute("aria-pressed", String(isAll));
      });
      if (bankSearch) bankSearch.value = "";
      applyBankFilter();
      if (bankSearch) bankSearch.focus();
    });
  }
  kindBtns.forEach(function (btn) {
    btn.addEventListener("click", function () {
      activeKind = btn.dataset.memKindFilter || "all";
      kindBtns.forEach(function (b) {
        var active = b === btn;
        b.classList.toggle("is-active", active);
        b.setAttribute("aria-pressed", String(active));
      });
      applyBankFilter();
    });
  });

  // ---- 拉取条目（切库 / 搜索 / 分页，AbortController + switchSeq 防竞态） ----
  async function fetchItems(bankId, opts) {
    var options = opts || {};
    var append = !!options.append;
    var query = typeof options.query === "string" ? options.query : currentQuery;
    var offset = typeof options.offset === "number" ? options.offset : (append ? currentOffset : 0);

    if (!append) {
      if (activeController) activeController.abort();
      if (appendController) {
        appendController.abort();
        appendController = null;
      }
      activeController = new AbortController();
      if (loadMoreBtn) {
        loadMoreBtn.disabled = false;
        loadMoreBtn.removeAttribute("aria-busy");
        loadMoreBtn.textContent = "加载更多";
      }
    } else {
      if (appendController) appendController.abort();
      appendController = new AbortController();
    }
    var controller = append ? appendController : activeController;
    var mySeq = append ? switchSeq : ++switchSeq;

    lastFailedRequest = { bankId: bankId, opts: options };
    if (loadError) loadError.hidden = true;
    if (!append && detailEl) {
      detailEl.classList.add("is-loading");
      detailEl.setAttribute("aria-busy", "true");
    }
    if (append && loadMoreBtn) {
      loadMoreBtn.disabled = true;
      loadMoreBtn.textContent = "加载中…";
      loadMoreBtn.setAttribute("aria-busy", "true");
    }

    var params = new URLSearchParams({
      bank_id: bankId,
      q: query,
      offset: String(offset),
      limit: String(pageSize),
    });
    try {
      var resp = await fetch("/tenant/ai/memories/items?" + params.toString(), {
        credentials: "same-origin",
        cache: "no-store",
        headers: { Accept: "application/json" },
        signal: controller.signal,
      });
      var data = await resp.json().catch(function () { return {}; });
      if (mySeq !== switchSeq) return;
      if (!resp.ok || data.ok === false) {
        throw new Error(data.notice || (typeof data.detail === "string" ? data.detail : "加载记忆失败，请稍后重试"));
      }
      var items = Array.isArray(data.items) ? data.items : [];
      var prevScrollY = window.scrollY;
      currentBankId = data.bank_id || bankId;
      currentQuery = query;
      hasMore = !!data.has_more;
      appendItems(items, !append);
      currentOffset = offset + items.length;
      if (typeof data.last_dream !== "undefined") updateDreamSummary(data.last_dream);
      updateCounts(data.total, data.matched);
      syncEmptyState();
      if (append) window.scrollTo(window.scrollX, prevScrollY);
    } catch (err) {
      if (mySeq !== switchSeq) return;
      if (err && err.name === "AbortError") return;
      var msg = (err && err.message) || "加载记忆失败，请稍后重试";
      if (append) {
        if (loadMoreBtn) loadMoreBtn.textContent = "加载失败，点击重试";
        toast(msg, "danger");
      } else {
        if (loadError && loadErrorText) {
          loadErrorText.textContent = msg;
          loadError.hidden = false;
        }
      }
    } finally {
      if (mySeq === switchSeq) {
        if (!append && detailEl) {
          detailEl.classList.remove("is-loading");
          detailEl.removeAttribute("aria-busy");
        }
        if (append && appendController === controller) {
          appendController = null;
          if (loadMoreBtn) {
            loadMoreBtn.disabled = false;
            loadMoreBtn.removeAttribute("aria-busy");
          }
        }
      }
    }
  }

  function switchBank(bankId, opts) {
    var options = opts || {};
    var btn = getBankBtn(bankId);
    if (!btn) return;
    if (bankId === currentBankId && !options.force && (!loadError || loadError.hidden)) return;
    currentBankId = bankId;
    currentQuery = "";
    currentOffset = 0;
    if (entrySearch) entrySearch.value = "";
    if (entrySearchClear) entrySearchClear.hidden = true;
    setBankActive(bankId);
    if (detailTitle) detailTitle.textContent = btn.dataset.bankName || "";
    if (detailKind) detailKind.textContent = (btn.dataset.bankKindLabel || "") + "记忆";
    if (!options.fromPopstate) {
      var nextUrl = new URL(window.location.href);
      nextUrl.searchParams.set("tab", "memories");
      nextUrl.searchParams.set("bank_id", bankId);
      history.replaceState({ bankId: bankId }, "", nextUrl.pathname + nextUrl.search);
    }
    fetchItems(bankId, { query: "", offset: 0, append: false });
  }

  if (bankList) {
    bankList.addEventListener("click", function (event) {
      var btn = event.target.closest("[data-mem-bank-btn]");
      if (!btn) return;
      switchBank(btn.dataset.bankId || "");
    });
  }
  window.addEventListener("popstate", function () {
    var bankId = new URLSearchParams(window.location.search).get("bank_id") || "";
    if (bankId && getBankBtn(bankId)) switchBank(bankId, { fromPopstate: true, force: true });
  });

  if (loadRetry) {
    loadRetry.addEventListener("click", function () {
      if (lastFailedRequest) fetchItems(lastFailedRequest.bankId, lastFailedRequest.opts);
    });
  }

  // ---- 右栏 250ms 防抖搜词 ----
  function triggerEntrySearch(immediate) {
    clearTimeout(searchTimer);
    var raw = entrySearch ? entrySearch.value : "";
    if (entrySearchClear) entrySearchClear.hidden = !raw;
    var trimmed = raw.trim();
    var run = function () {
      currentQuery = trimmed;
      currentOffset = 0;
      fetchItems(currentBankId, { query: trimmed, offset: 0, append: false });
    };
    if (immediate) run();
    else searchTimer = setTimeout(run, 250);
  }
  if (entrySearch) {
    entrySearch.addEventListener("input", function () { triggerEntrySearch(false); });
    entrySearch.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && entrySearch.value) {
        event.preventDefault();
        entrySearch.value = "";
        triggerEntrySearch(true);
      }
    });
  }
  if (entrySearchClear) {
    entrySearchClear.addEventListener("click", function () {
      if (!entrySearch) return;
      entrySearch.value = "";
      triggerEntrySearch(true);
      entrySearch.focus();
    });
  }
  if (entryReset) {
    entryReset.addEventListener("click", function () {
      if (!entrySearch) return;
      entrySearch.value = "";
      triggerEntrySearch(true);
      entrySearch.focus();
    });
  }

  // ---- 分页加载更多 ----
  if (loadMoreBtn) {
    loadMoreBtn.addEventListener("click", function () {
      if (loadMoreBtn.disabled) return;
      fetchItems(currentBankId, { query: currentQuery, offset: currentOffset, append: true });
    });
  }

  // ---- 单条删除（二次确认 + 防假删回滚 + WCAG 邻近焦点接续） ----
  if (entryList && canEdit) {
    entryList.addEventListener("click", async function (event) {
      var delBtn = event.target.closest("[data-mem-delete]");
      if (!delBtn || delBtn.disabled) return;
      var row = delBtn.closest("[data-memory-id]");
      if (!row || row.dataset.deleting === "true") return;
      var memoryId = row.dataset.memoryId || "";
      var snippet = String(row.dataset.memoryText || "").trim();
      if (snippet.length > 48) snippet = snippet.slice(0, 48) + "…";

      var confirmed = false;
      if (window.appDialog && typeof window.appDialog.confirm === "function") {
        confirmed = await window.appDialog.confirm({
          title: "删除这条记忆？",
          message: "「" + snippet + "」\n删除后 AI 将不再记得这条信息，且无法恢复。",
          tone: "danger",
          confirmText: "确认删除",
          cancelText: "取消",
        });
      }
      if (!confirmed) return;

      row.dataset.deleting = "true";
      delBtn.disabled = true;
      var targetBank = currentBankId;

      try {
        var payload = new URLSearchParams({
          csrf_token: csrfToken,
          bank_id: targetBank,
          memory_id: memoryId,
        });
        var resp = await fetch("/tenant/ai/memories/items/delete", {
          method: "POST",
          credentials: "same-origin",
          headers: {
            Accept: "application/json",
            "X-Requested-With": "fetch",
            "X-CSRF-Token": csrfToken,
            "Content-Type": "application/x-www-form-urlencoded",
          },
          body: payload.toString(),
        });
        var data = await resp.json().catch(function () { return {}; });
        if (!resp.ok || data.ok === false) {
          throw new Error(data.notice || (typeof data.detail === "string" ? data.detail : "删除失败，请稍后重试"));
        }

        // 计算邻近焦点接续目标
        var nextRow = row.nextElementSibling;
        var prevRow = row.previousElementSibling;
        var focusTarget = (nextRow && nextRow.querySelector("[data-mem-delete]"))
          || (prevRow && prevRow.querySelector("[data-mem-delete]"))
          || entryEmpty;

        row.classList.add("is-removing");
        var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        var finishRemove = function () {
          row.remove();
          // 无论当前是否已切到其他库，均按 targetBank 扣减左栏对应记忆库角标
          if (currentBankId === targetBank) {
            currentOffset = Math.max(0, currentOffset - 1);
            updateCounts(currentTotal - 1, currentQuery ? currentMatched - 1 : undefined);
            syncEmptyState();
          } else {
            var targetBtn = getBankBtn(targetBank);
            if (targetBtn) {
              var nextCount = Math.max(0, Number(targetBtn.dataset.bankCount || 0) - 1);
              targetBtn.dataset.bankCount = String(nextCount);
              var targetBadge = targetBtn.querySelector("[data-bank-badge]");
              if (targetBadge) targetBadge.textContent = String(nextCount);
            }
          }
          if (focusTarget && focusTarget.isConnected && typeof focusTarget.focus === "function") {
            try { focusTarget.focus({ preventScroll: true }); } catch (_err) {}
          }
        };
        if (reduce) finishRemove();
        else setTimeout(finishRemove, 180);

        toast(data.notice || "已删除该条记忆", "success");
      } catch (err) {
        delete row.dataset.deleting;
        delBtn.disabled = false;
        toast((err && err.message) || "删除失败，请稍后重试", "danger");
      }
    });
  }

  // ---- 手动整理去噪（防重锁） ----
  if (consolidateBtn && canEdit) {
    consolidateBtn.addEventListener("click", async function () {
      if (consolidating || consolidateBtn.disabled) return;
      consolidating = true;
      var targetBank = currentBankId;
      consolidateBtn.disabled = true;
      consolidateBtn.classList.add("is-busy");
      consolidateBtn.setAttribute("aria-busy", "true");
      if (consolidateLabel) consolidateLabel.textContent = "整理中…";

      try {
        var payload = new URLSearchParams({
          csrf_token: csrfToken,
          bank_id: targetBank,
        });
        var resp = await fetch("/tenant/ai/memories/consolidate", {
          method: "POST",
          credentials: "same-origin",
          headers: {
            Accept: "application/json",
            "X-Requested-With": "fetch",
            "X-CSRF-Token": csrfToken,
            "Content-Type": "application/x-www-form-urlencoded",
          },
          body: payload.toString(),
        });
        var data = await resp.json().catch(function () { return {}; });
        if (!resp.ok || data.ok === false) {
          throw new Error(data.notice || (typeof data.detail === "string" ? data.detail : "整理失败：记忆服务暂时不可用，请稍后重试"));
        }
        var pruned = Number(data.pruned || 0);
        var defaultMsg = pruned > 0 ? ("记忆整理完成：合并/清理 " + pruned + " 条重复内容") : "记忆已很整洁，无需清理";
        toast(data.notice || defaultMsg, "success");
        if (currentBankId === targetBank) {
          if (data.last_dream) updateDreamSummary(data.last_dream);
          await fetchItems(targetBank, { query: currentQuery, offset: 0, append: false });
        }
      } catch (err) {
        toast((err && err.message) || "整理失败：记忆服务暂时不可用，请稍后重试", "danger");
      } finally {
        consolidating = false;
        consolidateBtn.classList.remove("is-busy");
        consolidateBtn.removeAttribute("aria-busy");
        if (consolidateLabel) consolidateLabel.textContent = "手动整理去噪";
        consolidateBtn.disabled = currentTotal === 0;
      }
    });
  }

  // 初始化计数状态；若 SSR 首屏已呈现加载错误条，则登记重试请求并避免误显 0 条空态
  var hasSsrError = !!(loadError && !loadError.hidden);
  if (hasSsrError) {
    lastFailedRequest = { bankId: currentBankId, opts: { query: "", offset: 0, append: false } };
  }
  updateCounts(currentTotal, currentQuery ? currentMatched : undefined);
  if (!hasSsrError) syncEmptyState();
})();
