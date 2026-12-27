/* 好友备注异步编辑弹窗：点击卡片单行触发钮打开共用弹窗，异步保存/清空原地更新卡片文本，不刷新整页。 */
(function () {
  "use strict";

  var modal = document.getElementById("friend-remark-modal");
  if (!modal) return;

  var form = document.getElementById("friend-remark-form");
  var input = document.getElementById("fr-input");
  var expectedInput = document.getElementById("fr-expected");
  var csrfInput = form ? form.querySelector('input[name="csrf_token"]') : null;
  var nameEl = document.getElementById("fr-name");
  var subEl = document.getElementById("fr-sub");
  var avatarEl = document.getElementById("fr-avatar");
  var errorEl = document.getElementById("fr-error");
  var saveBtn = document.getElementById("fr-save");
  var clearBtn = document.getElementById("fr-clear");

  var activeTrigger = null;
  var saving = false;

  function showError(msg) {
    if (!errorEl) return;
    errorEl.textContent = msg || "";
    errorEl.hidden = !msg;
    if (input) {
      if (msg) input.setAttribute("aria-invalid", "true");
      else input.removeAttribute("aria-invalid");
    }
  }

  function setBusy(busy, isClear) {
    saving = busy;
    if (input) input.disabled = busy;
    if (clearBtn) clearBtn.disabled = busy;
    if (saveBtn) {
      saveBtn.disabled = busy;
      if (busy && !isClear) {
        saveBtn.dataset.originalText = saveBtn.textContent;
        saveBtn.textContent = "保存中…";
        saveBtn.setAttribute("aria-busy", "true");
      } else {
        saveBtn.removeAttribute("aria-busy");
        if (saveBtn.dataset.originalText) saveBtn.textContent = saveBtn.dataset.originalText;
      }
    }
    if (clearBtn) {
      if (busy && isClear) {
        clearBtn.dataset.originalText = clearBtn.textContent;
        clearBtn.textContent = "清空中…";
        clearBtn.setAttribute("aria-busy", "true");
      } else {
        clearBtn.removeAttribute("aria-busy");
        if (clearBtn.dataset.originalText) clearBtn.textContent = clearBtn.dataset.originalText;
      }
    }
  }

  function applyRemarkToTrigger(trigger, newRemark) {
    if (!trigger) return;
    var val = String(newRemark || "").trim();
    trigger.dataset.remark = val;
    trigger.dataset.expected = val;
    trigger.classList.toggle("is-empty", !val);
    var labelEl = trigger.querySelector(".remark-trigger-text");
    if (labelEl) labelEl.textContent = val || "添加备注";
    var friendName = trigger.dataset.name || "好友";
    trigger.setAttribute("aria-label", "修改 " + friendName + " 的备注");
    trigger.setAttribute("title", val ? ("备注：" + val + "（点击修改）") : "添加好友备注");
  }

  function validStatusUrl(raw) {
    if (typeof raw !== "string" || !raw) return "";
    try {
      var parsed = new URL(raw, window.location.href);
      if (parsed.origin !== window.location.origin || parsed.username || parsed.password || parsed.hash) return "";
      if (!/^\/channels\/[1-9]\d*\/operations\/status$/.test(parsed.pathname)) return "";
      return parsed.pathname + parsed.search;
    } catch (_err) {
      return "";
    }
  }

  function pollStatus(statusUrl, trigger, expectedRemark, friendName) {
    var attempts = 0;
    function tick() {
      attempts += 1;
      fetch(statusUrl, { credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } })
        .then(function (resp) { return resp.json().then(function (data) { return { ok: resp.ok, data: data }; }); })
        .then(function (res) {
          var data = res.data || {};
          if (!res.ok) {
            if (window.appToast) window.appToast(data.summary || data.notice || "备注同步失败", "danger");
            return;
          }
          if (data.done) {
            if (data.failed || data.ok === false) {
              if (window.appToast) window.appToast(data.summary || "修改备注失败", "danger");
            } else {
              applyRemarkToTrigger(trigger, typeof data.remark === "string" ? data.remark : expectedRemark);
              if (window.appToast) window.appToast("已更新「" + friendName + "」的备注", "success");
            }
            return;
          }
          if (attempts < 40) setTimeout(tick, 1500);
          else if (window.appToast) window.appToast("备注同步超时，请稍后刷新核实", "danger");
        })
        .catch(function () {
          if (attempts < 40) setTimeout(tick, 2000);
          else if (window.appToast) window.appToast("网络异常，请稍后刷新核实备注状态", "danger");
        });
    }
    setTimeout(tick, 1200);
  }

  function openModal(trigger) {
    if (!form || !input) return;
    activeTrigger = trigger;
    var d = trigger.dataset;
    form.action = d.action || "";
    if (nameEl) nameEl.textContent = d.name || "好友";
    if (subEl) subEl.textContent = d.sub || "";
    if (avatarEl) {
      avatarEl.replaceChildren();
      if (d.avatar) {
        var img = document.createElement("img");
        img.src = d.avatar;
        img.alt = "";
        img.referrerPolicy = "no-referrer";
        avatarEl.appendChild(img);
      } else {
        var span = document.createElement("span");
        span.textContent = d.initial || (d.name || "?").slice(0, 1);
        avatarEl.appendChild(span);
      }
    }
    var cur = d.remark || "";
    input.value = cur;
    if (expectedInput) expectedInput.value = d.expected || cur;
    if (clearBtn) clearBtn.hidden = !cur;
    showError("");
    setBusy(false, false);
    if (typeof modal.showModal === "function") modal.showModal();
    input.focus();
    input.select();
  }

  document.addEventListener("click", function (event) {
    var trigger = event.target.closest("[data-remark-open]");
    if (!trigger) return;
    event.preventDefault();
    openModal(trigger);
  });

  modal.addEventListener("close", function () {
    if (activeTrigger && activeTrigger.isConnected && typeof activeTrigger.focus === "function") {
      try { activeTrigger.focus({ preventScroll: true }); } catch (_err) {}
    }
  });

  async function submitRemark(isClear) {
    if (saving || !form || !activeTrigger) return;
    var targetTrigger = activeTrigger;
    var friendName = targetTrigger.dataset.name || "好友";
    var nextVal = isClear ? "" : input.value.trim();
    var payload = new FormData();
    if (csrfInput && csrfInput.value) payload.set("csrf_token", csrfInput.value);
    payload.set("expected", expectedInput ? expectedInput.value : "");
    payload.set("remark", nextVal);
    if (isClear) payload.set("clear", "true");

    showError("");
    setBusy(true, isClear);
    try {
      var headers = { Accept: "application/json", "X-Requested-With": "fetch" };
      if (csrfInput && csrfInput.value) headers["X-CSRF-Token"] = csrfInput.value;
      var resp = await fetch(form.action, {
        method: "POST",
        credentials: "same-origin",
        headers: headers,
        body: payload,
      });
      var data = await resp.json().catch(function () { return {}; });
      if (!resp.ok || data.ok === false) {
        showError(data.summary || data.notice || (typeof data.detail === "string" ? data.detail : "保存失败，请稍后重试"));
        setBusy(false, isClear);
        if (input) input.focus();
        return;
      }
      var statusUrl = validStatusUrl(data.status_url || "");
      if (data.done === false && statusUrl) {
        setBusy(false, isClear);
        modal.close();
        if (window.appToast) window.appToast("已提交手机修改备注，正在同步…", "info");
        pollStatus(statusUrl, targetTrigger, nextVal, friendName);
        return;
      }
      var finalRemark = typeof data.remark === "string" ? data.remark : nextVal;
      applyRemarkToTrigger(targetTrigger, finalRemark);
      setBusy(false, isClear);
      modal.close();
      if (window.appToast) {
        window.appToast(finalRemark ? ("已更新「" + friendName + "」的备注") : ("已清空「" + friendName + "」的备注"), "success");
      }
    } catch (_err) {
      showError("网络异常，请检查连接后重试");
      setBusy(false, isClear);
      if (input) input.focus();
    }
  }

  if (form) {
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      submitRemark(false);
    });
  }
  if (clearBtn) {
    clearBtn.addEventListener("click", function () {
      submitRemark(true);
    });
  }
})();
