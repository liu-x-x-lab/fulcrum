/* 功能卡片(群详情「机器人能力」主从工作台与插件详情页共用):
 * - 开关、单选框的"点击即保存"由 switches.js 处理(data-autosave-*);这里同步卡片明暗、标题徽标与依赖项显隐/禁用;
 * - 在 [data-gf-workbench] 容器内:桌面(>=1024px)采用主从分栏(左栏等高清单 + 右栏专注面板，互斥单选，默认选中首项)，
 *   窄屏(<1024px)平滑退化为单列互斥手风琴;选中状态按页面与工作台记住，刷新后自动恢复;
 * - 支持右栏保存忙碌态、脏表单切换防丢保护(仅可编辑态)、生效诊断条联动与统一搜索/状态筛选。
 */
(function () {
  "use strict";

  var STORE_PREFIX = "gf-open:";
  var WB_PREFIX = "gf-wb:";
  var desktopMedia = window.matchMedia ? window.matchMedia("(min-width: 1024px)") : null;

  function isDesktopWorkbench() {
    return desktopMedia ? desktopMedia.matches : window.innerWidth >= 1024;
  }

  function loadStorage(key) {
    try {
      return localStorage.getItem(key);
    } catch (error) {
      return null;
    }
  }

  function saveStorage(key, value) {
    try {
      if (value === null) localStorage.removeItem(key);
      else localStorage.setItem(key, value);
    } catch (error) {
      /* 浏览器禁用存储时只是不记住,不影响使用 */
    }
  }

  function loadOpen(key, fallback) {
    var value = loadStorage(STORE_PREFIX + key);
    return value === null ? fallback : value === "1";
  }

  function saveOpen(key, open) {
    saveStorage(STORE_PREFIX + key, open ? "1" : "0");
  }

  function toast(message, tone) {
    if (window.appToast) window.appToast(message, tone);
  }

  function csrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.content : "";
  }

  function confirmLeave() {
    var opts = {
      title: "放弃未保存的修改？",
      message: "当前配置尚未保存，切换将丢失修改。",
      confirmText: "放弃并切换",
      cancelText: "继续编辑",
      tone: "danger",
    };
    if (window.appDialog && typeof window.appDialog.confirm === "function") {
      return window.appDialog.confirm(opts);
    }
    return Promise.resolve(window.confirm(opts.message));
  }

  function serializeForm(form) {
    if (!form || form.tagName !== "FORM") return "";
    var parts = [];
    var data = new FormData(form);
    data.forEach(function (value, key) {
      if (key === "csrf_token") return;
      parts.push(key + "=" + String(value));
    });
    return parts.join("&");
  }

  function syncModeBadge(label, running) {
    var badge = document.querySelector("[data-chatroom-mode-badge]");
    if (!badge || !label) return;
    badge.textContent = label;
    badge.className = "chip " + (running ? "chip-success" : "chip-muted");
  }

  function renderDiagnostics(items, canEdit) {
    var banner = document.querySelector("[data-diag-banner]");
    if (!banner) return;
    var list = Array.isArray(items) ? items : [];
    if (!list.length) {
      banner.hidden = true;
      return;
    }
    var msgBox = banner.querySelector("[data-diag-messages]");
    var actionBox = banner.querySelector("[data-diag-actions]");
    if (msgBox) {
      msgBox.replaceChildren();
      list.slice(0, 3).forEach(function (item) {
        var line = document.createElement("span");
        line.textContent = item.message || "";
        msgBox.appendChild(line);
      });
    }
    if (actionBox) {
      actionBox.replaceChildren();
      if (canEdit) {
        list.forEach(function (item) {
          if (!item.fix_kind || !item.fix_label) return;
          if (item.fix_kind === "link" && item.fix_url) {
            var link = document.createElement("a");
            link.className = "btn btn-secondary btn-small diag-fix-btn";
            link.href = item.fix_url;
            link.textContent = item.fix_label;
            actionBox.appendChild(link);
          } else if (item.fix_kind === "post" && item.fix_url) {
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "btn btn-secondary btn-small diag-fix-btn";
            btn.dataset.diagFixUrl = item.fix_url;
            btn.dataset.diagFixPayload = JSON.stringify(item.fix_payload || {});
            btn.textContent = item.fix_label;
            bindDiagFixButton(btn);
            actionBox.appendChild(btn);
          }
        });
      }
      actionBox.hidden = actionBox.children.length === 0;
    }
    banner.hidden = false;
  }

  function bindDiagFixButton(button) {
    button.addEventListener("click", function () {
      var url = button.dataset.diagFixUrl;
      if (!url) return;
      var payload = {};
      try { payload = JSON.parse(button.dataset.diagFixPayload || "{}"); } catch (e) { payload = {}; }
      var formData = new FormData();
      formData.append("csrf_token", csrfToken());
      Object.keys(payload).forEach(function (k) { formData.append(k, String(payload[k])); });

      var orig = button.textContent || "";
      button.disabled = true;
      button.setAttribute("aria-busy", "true");
      button.textContent = "处理中…";
      fetch(url, {
        method: "POST",
        body: formData,
        credentials: "same-origin",
        headers: { "X-CSRF-Token": csrfToken(), "X-Requested-With": "fetch", Accept: "application/json" },
      })
        .then(function (response) {
          return response.json().catch(function () { return {}; }).then(function (data) {
            return { ok: response.ok && data.ok !== false, data: data };
          });
        })
        .then(function (res) {
          if (!res.ok) {
            toast(res.data.notice || res.data.detail || "修复失败，请稍后重试", "danger");
            return;
          }
          toast(res.data.notice || "已更新", "success");
          if (res.data.management_status_label !== undefined) {
            syncModeBadge(res.data.management_status_label, Boolean(res.data.group_running));
          }
          if (payload.management_status) {
            // 仅同步单选框视觉选中态，禁止派发 change 以免触发 data-autosave-url 二次 POST 与双 Toast。
            var modeCard = document.querySelector('[data-gf-key="mode"]');
            if (modeCard) {
              modeCard.querySelectorAll(".gf-mode").forEach(function (label) {
                var radio = label.querySelector('input[type="radio"]');
                if (!radio) return;
                var match = radio.value === payload.management_status;
                radio.checked = match;
                label.classList.toggle("is-selected", match);
              });
            }
          }
          if (Array.isArray(res.data.diagnostics)) {
            var canEdit = document.querySelector("[data-diag-banner]")?.dataset.canEdit !== "false";
            renderDiagnostics(res.data.diagnostics, canEdit);
          }
        })
        .catch(function () {
          toast("网络异常，操作未完成", "danger");
        })
        .then(function () {
          button.disabled = false;
          button.removeAttribute("aria-busy");
          button.textContent = orig;
        });
    });
  }

  document.querySelectorAll("[data-diag-fix-url]").forEach(bindDiagFixButton);

  // 先为所有 [data-gf-card] 绑定开关状态同步、条件字段联动与 AJAX 保存。
  document.querySelectorAll("[data-gf-card]").forEach(function (card) {
    var master = card.querySelector("[data-gf-master]");
    var state = card.querySelector("[data-gf-state]");
    var stateBadge = card.querySelector("[data-gf-state-badge]");

    function sync() {
      if (master) {
        var on = master.checked;
        card.classList.toggle("is-on", on);
        var labelText = on ? master.dataset.onText : master.dataset.offText;
        if (state) state.textContent = labelText;
        if (stateBadge && labelText) {
          stateBadge.textContent = labelText;
          stateBadge.className = "chip " + (on ? "chip-success" : "chip-muted");
        }
        // 触发回复右栏的未开启提示条随总开关实时显隐。
        card.querySelectorAll("[data-tr-off-tip]").forEach(function (tip) {
          tip.hidden = on;
        });
      }
      card.querySelectorAll("[data-gf-depends]").forEach(function (el) {
        var dependency = card.querySelector('input[type="checkbox"][name="' + el.dataset.gfDepends + '"]');
        var disabled = !!dependency && !dependency.checked;
        el.classList.toggle("is-dim", disabled);
        // 父关子禁：同步设置原生 disabled，防止灰态仍可点击提交。
        el.querySelectorAll("input, select, textarea, button").forEach(function (ctrl) {
          if (ctrl.dataset.roLocked === "true") return;
          ctrl.disabled = disabled;
        });
      });
      // 来源选择只控制字段可见性，不禁用或清空输入，确保隐藏的自定义 URL
      // 仍随 FormData 保存；切回 URL 模式及刷新页面后都能继续使用原地址。
      card.querySelectorAll("[data-gf-show-when]").forEach(function (el) {
        var dependency = card.elements && card.elements.namedItem(el.dataset.gfShowWhen);
        el.hidden = !dependency || dependency.value !== el.dataset.gfShowValue;
      });
      // 运行模式:选中的那一项高亮
      card.querySelectorAll(".gf-mode").forEach(function (label) {
        var radio = label.querySelector('input[type="radio"]');
        if (radio) label.classList.toggle("is-selected", radio.checked);
      });
    }
    card.addEventListener("change", sync);
    card.addEventListener("autosave:failed", sync);
    // 运行模式切换异步保存完成后，实时同步页头徽标与诊断条。
    if (card.dataset.gfKey === "mode") {
      card.addEventListener("autosave:done", function (event) {
        var resp = event.detail && event.detail.response;
        if (!resp) return;
        if (resp.management_status_label !== undefined) {
          syncModeBadge(resp.management_status_label, Boolean(resp.group_running));
        }
        if (Array.isArray(resp.diagnostics)) {
          var canEdit = document.querySelector("[data-diag-banner]")?.dataset.canEdit !== "false";
          renderDiagnostics(resp.diagnostics, canEdit);
        }
      });
    }
    sync();

    var saveUrl = card.dataset.gfSaveUrl;
    if (saveUrl) {
      card.addEventListener("submit", function (event) {
        event.preventDefault();
        // 带 form 属性的恢复/解绑按钮属于外部表单，保存时只锁定本卡片的提交按钮。
        var button = card.querySelector('.gf-foot button[type="submit"]:not([form])');
        var origHtml = button ? button.innerHTML : "";
        if (button) {
          button.disabled = true;
          button.setAttribute("aria-busy", "true");
          button.textContent = "保存中…";
        }
        fetch(saveUrl, {
          method: "POST",
          body: new FormData(card),
          credentials: "same-origin",
          headers: { "X-CSRF-Token": csrfToken(), "X-Requested-With": "fetch", Accept: "application/json" },
        })
          .then(function (response) {
            return response.json().catch(function () { return {}; }).then(function (payload) { return { ok: response.ok && payload.ok === true, payload: payload }; });
          })
          .then(function (result) {
            if (!result.ok) {
              card.dispatchEvent(new CustomEvent("gf:save-failed", { bubbles: true, detail: result.payload }));
              toast(result.payload.notice || "保存失败，请稍后再试", "danger");
              return;
            }
            toast(result.payload.notice || "已保存", "success");
            // 本群插件卡片按保存回报同步指令摘要和继承状态，其他配置卡片不需要额外处理。
            card.dispatchEvent(new CustomEvent("gf:saved", { bubbles: true, detail: result.payload }));
            // 密钥只保存不回显:保存后清空输入框,并把提示改成"已配置"。
            card.querySelectorAll('input[type="password"]').forEach(function (input) {
              if (input.value) {
                input.value = "";
                input.placeholder = "已配置，留空则保持不变";
              }
            });
          })
          .catch(function () {
            var payload = { notice: "网络异常，保存失败" };
            card.dispatchEvent(new CustomEvent("gf:save-failed", { bubbles: true, detail: payload }));
            toast(payload.notice, "danger");
          })
          .then(function () {
            if (button) {
              button.disabled = false;
              button.removeAttribute("aria-busy");
              button.innerHTML = origHtml;
            }
          });
      });
    }

    // 独立卡片(不在主从工作台内，如插件详情页)保留原有各自展开/收起逻辑。
    if (card.closest("[data-gf-workbench]")) return;
    var toggle = card.querySelector("[data-gf-toggle]");
    var panel = card.querySelector("[data-gf-collapse]");
    if (!toggle || !panel) return;
    var key = card.dataset.gfKey || "";
    var open = loadOpen(key, card.dataset.gfOpen === "1");

    function apply() {
      panel.hidden = !open;
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
      card.classList.toggle("is-open", open);
    }

    function flip() {
      open = !open;
      apply();
      saveOpen(key, open);
    }

    apply();
    toggle.addEventListener("click", flip);
    var title = card.querySelector("[data-gf-toggle-title]");
    if (title) title.addEventListener("click", flip);
  });

  // 主从工作台:左栏统一等高清单，右栏专注展示当前选中项(窄屏自动退化为单列互斥手风琴)。
  document.querySelectorAll("[data-gf-workbench]").forEach(function (workbench) {
    var wbName = workbench.dataset.gfWorkbench || "default";
    var canEdit = workbench.dataset.canEdit !== "false";
    var storeKey = WB_PREFIX + window.location.pathname + ":" + wbName;
    var emptyPanel = workbench.querySelector("[data-gf-workbench-empty]");
    var items = [];
    var snapshots = new Map();

    workbench.querySelectorAll("[data-gf-card]").forEach(function (card) {
      var toggle = card.querySelector("[data-gf-toggle]");
      var panel = card.querySelector("[data-gf-collapse]");
      if (!toggle || !panel) return;
      items.push({ card: card, toggle: toggle, panel: panel, key: card.dataset.gfKey || "" });
      snapshots.set(card, serializeForm(card));
      card.addEventListener("gf:saved", function () { snapshots.set(card, serializeForm(card)); });
      card.addEventListener("autosave:done", function () { snapshots.set(card, serializeForm(card)); });
    });
    if (!items.length) return;

    var activeItem = null;
    var resizeObserver = null;

    function isActiveDirty() {
      if (!canEdit || !activeItem || activeItem.card.tagName !== "FORM") return false;
      return snapshots.get(activeItem.card) !== serializeForm(activeItem.card);
    }

    function visibleItems() {
      return items.filter(function (item) { return !item.card.hidden; });
    }

    function syncHeight() {
      if (!isDesktopWorkbench() || !activeItem || activeItem.card.hidden) {
        workbench.style.minHeight = "";
        return;
      }
      var panelHeight = activeItem.panel.offsetHeight;
      workbench.style.minHeight = panelHeight > 0 ? panelHeight + "px" : "";
    }

    function observeActive() {
      if (resizeObserver) {
        resizeObserver.disconnect();
        resizeObserver = null;
      }
      if (activeItem && typeof ResizeObserver === "function") {
        resizeObserver = new ResizeObserver(syncHeight);
        resizeObserver.observe(activeItem.panel);
      }
      syncHeight();
    }

    function setActive(target, persist) {
      activeItem = target || null;
      items.forEach(function (item) {
        var isCurrent = item === activeItem && !item.card.hidden;
        item.panel.hidden = !isCurrent;
        item.toggle.setAttribute("aria-expanded", isCurrent ? "true" : "false");
        item.card.classList.toggle("is-open", isCurrent);
      });
      if (emptyPanel) {
        emptyPanel.hidden = !isDesktopWorkbench() || !!activeItem || visibleItems().length === 0;
      }
      if (persist) {
        saveStorage(storeKey, activeItem ? activeItem.key : null);
      }
      observeActive();
    }

    function syncGroupBorders() {
      var groups = {};
      items.forEach(function (item) {
        var g = item.card.dataset.gfGroup || "default";
        if (!groups[g]) groups[g] = [];
        item.card.classList.remove("is-group-first", "is-group-last");
        if (!item.card.hidden) groups[g].push(item.card);
      });
      Object.keys(groups).forEach(function (g) {
        var visible = groups[g];
        var head = workbench.querySelector('[data-gf-group-head="' + g + '"]');
        if (head) head.hidden = visible.length === 0;
        if (visible.length) {
          visible[0].classList.add("is-group-first");
          visible[visible.length - 1].classList.add("is-group-last");
        }
      });
    }

    function refreshSelection() {
      syncGroupBorders();
      var visible = visibleItems();
      if (!visible.length) {
        setActive(null, false);
        return;
      }
      if (activeItem && !activeItem.card.hidden) {
        if (emptyPanel) emptyPanel.hidden = true;
        syncHeight();
        return;
      }
      if (isDesktopWorkbench()) {
        setActive(visible[0], false);
      } else {
        setActive(null, false);
      }
    }

    // 初始选中优先级：focus_plugin -> initial_group=plugins -> localStorage -> 首项
    var focusPluginId = Number(workbench.dataset.focusPlugin || 0);
    var initialGroup = workbench.dataset.initialGroup || "";
    var savedKey = loadStorage(storeKey);
    var initial = null;
    if (focusPluginId > 0) {
      initial = items.find(function (item) {
        return !item.card.hidden && item.card.dataset.gfKey && item.card.dataset.gfKey.endsWith("-" + focusPluginId);
      }) || null;
    }
    if (!initial && initialGroup === "plugins") {
      initial = items.find(function (item) { return !item.card.hidden && item.card.dataset.gfGroup === "plugins"; }) || null;
    }
    if (!initial && savedKey) {
      initial = items.find(function (item) { return item.key === savedKey && !item.card.hidden; }) || null;
    }
    if (!initial && isDesktopWorkbench()) {
      initial = visibleItems()[0] || null;
    }
    syncGroupBorders();
    setActive(initial, false);

    items.forEach(function (item) {
      function onActivate() {
        if (activeItem === item) {
          // 桌面主从分栏保持右栏常驻不关空；窄屏单列允许再次点击收起。
          if (!isDesktopWorkbench()) setActive(null, true);
          return;
        }
        if (isActiveDirty()) {
          confirmLeave().then(function (ok) {
            if (!ok) return;
            setActive(item, true);
          });
          return;
        }
        setActive(item, true);
      }
      item.toggle.addEventListener("click", onActivate);
      var title = item.card.querySelector("[data-gf-toggle-title]");
      if (title) title.addEventListener("click", onActivate);
      // 面板内部 <details>(如收款明细、治理记录)展开收起后同步工作台高度。
      item.panel.addEventListener("toggle", syncHeight, true);
    });

    // 统一搜索与状态筛选（同时过滤核心能力 + 扩展技能）
    var capToolbar = document.querySelector("[data-gf-cap-toolbar]");
    if (capToolbar) {
      var capSearch = capToolbar.querySelector("[data-gf-cap-search]");
      var capStateBtns = Array.from(capToolbar.querySelectorAll("[data-gf-cap-state]"));
      var capEmpty = document.querySelector("[data-gf-cap-empty]");
      var capState = "all";

      function applyCapFilter() {
        var q = String(capSearch ? capSearch.value : "").trim().toLowerCase();
        var visibleCount = 0;
        var enabledTotal = 0;
        items.forEach(function (item) {
          var master = item.card.querySelector("[data-gf-master]");
          var on = master ? master.checked : item.card.classList.contains("is-on");
          if (on) enabledTotal += 1;
          var haystack = (item.card.dataset.capSearch || item.card.dataset.pluginSearch || item.card.innerText || "").toLowerCase();
          var matchQ = !q || haystack.includes(q);
          var matchS = capState === "all" || (capState === "enabled" ? on : !on);
          var show = matchQ && matchS;
          item.card.hidden = !show;
          if (show) visibleCount += 1;
        });
        var enabledCountEl = capToolbar.querySelector("[data-gf-cap-enabled-count]");
        if (enabledCountEl) enabledCountEl.textContent = String(enabledTotal);
        if (capEmpty) capEmpty.hidden = visibleCount > 0;
        refreshSelection();
      }

      if (capSearch) capSearch.addEventListener("input", applyCapFilter);
      capStateBtns.forEach(function (btn) {
        btn.addEventListener("click", function () {
          capState = btn.dataset.gfCapState || "all";
          capStateBtns.forEach(function (b) {
            var active = b === btn;
            b.classList.toggle("is-active", active);
            b.setAttribute("aria-pressed", String(active));
          });
          applyCapFilter();
        });
      });
      workbench.addEventListener("change", function (e) {
        if (e.target && e.target.matches("[data-gf-master]")) applyCapFilter();
      });
    }

    // 脏表单离开保护（仅可编辑态拦截顶层 Tab 切换）
    if (canEdit) {
      document.querySelectorAll(".chatroom-tabs a").forEach(function (link) {
        link.addEventListener("click", function (event) {
          if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
          if (link.classList.contains("active") || link.getAttribute("aria-current") === "page") return;
          if (!isActiveDirty()) return;
          event.preventDefault();
          var href = link.getAttribute("href");
          if (!href) return;
          confirmLeave().then(function (ok) {
            if (ok) window.location.assign(href);
          });
        });
      });
    }

    workbench.addEventListener("gf:workbench-refresh", refreshSelection);
    if (desktopMedia && typeof desktopMedia.addEventListener === "function") {
      desktopMedia.addEventListener("change", refreshSelection);
    }
    window.addEventListener("resize", syncHeight);
  });
})();
