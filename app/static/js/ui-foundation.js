/* 全站公共交互底座：声明式 DirtyFormGuard 未保存离开保护 + select[data-auto-submit] 筛选即选即刷。 */
(function () {
  "use strict";

  var IGNORED_FIELDS = new Set([
    "csrf_token",
    "action",
    "form_token",
    "back",
    "next",
    "return_to",
  ]);

  function serializeForm(form) {
    var parts = [];
    Array.from(form.elements || []).forEach(function (el) {
      if (!el.name || IGNORED_FIELDS.has(el.name) || el.disabled) return;
      var type = (el.type || "").toLowerCase();
      if (type === "submit" || type === "button" || type === "reset" || type === "file") return;
      if ((type === "checkbox" || type === "radio") && !el.checked) return;
      parts.push(encodeURIComponent(el.name) + "=" + encodeURIComponent(el.value));
    });
    return parts.join("&");
  }

  function isReadonlyForm(form) {
    if (form.dataset.dirtyGuard === "off") return true;
    var submitters = Array.from(form.querySelectorAll('button[type="submit"], input[type="submit"]'));
    if (!submitters.length) return true;
    var inputs = Array.from(form.elements || []).filter(function (el) {
      var tag = (el.tagName || "").toLowerCase();
      var type = (el.type || "").toLowerCase();
      if (tag === "fieldset" || tag === "button") return false;
      if (type === "hidden" || type === "submit") return false;
      return true;
    });
    if (inputs.length && inputs.every(function (el) { return el.disabled; })) return true;
    return false;
  }

  function initDirtyGuards() {
    var tracked = [];
    document.querySelectorAll("form[data-dirty-guard]").forEach(function (form) {
      if (isReadonlyForm(form)) return;
      var entry = {
        form: form,
        baseline: serializeForm(form),
        submitting: false,
      };
      tracked.push(entry);

      form.addEventListener("submit", function (event) {
        var prevBaseline = entry.baseline;
        entry.submitting = true;
        // 同步放行原生提交免误弹 beforeunload；若被 AJAX/确认框接管（defaultPrevented），则恢复脏态守卫等待 gf:saved。
        setTimeout(function () {
          if (event.defaultPrevented) {
            entry.submitting = false;
            entry.baseline = prevBaseline;
            return;
          }
          entry.baseline = serializeForm(form);
        }, 0);
      });
      form.addEventListener("gf:save-failed", function () {
        entry.submitting = false;
      });
      form.addEventListener("gf:saved", function () {
        entry.submitting = false;
        entry.baseline = serializeForm(form);
      });
      form.addEventListener("dirty-guard:clean", function () {
        entry.submitting = false;
        entry.baseline = serializeForm(form);
      });
    });

    if (!tracked.length) return;

    function isAnyDirty() {
      return tracked.some(function (entry) {
        if (entry.submitting || !entry.form.isConnected) return false;
        return serializeForm(entry.form) !== entry.baseline;
      });
    }

    function markAllClean() {
      tracked.forEach(function (entry) {
        entry.submitting = true;
        entry.baseline = serializeForm(entry.form);
      });
    }

    window.addEventListener("beforeunload", function (event) {
      if (!isAnyDirty()) return;
      event.preventDefault();
      event.returnValue = "";
    });

    document.addEventListener("click", function (event) {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      var link = event.target.closest("a[href]");
      if (!link) return;
      if (link.hasAttribute("data-dirty-ignore") || link.getAttribute("target") === "_blank" || link.getAttribute("aria-current") === "page") return;
      var rawHref = link.getAttribute("href") || "";
      if (!rawHref || rawHref.charAt(0) === "#" || /^(javascript|mailto|tel):/i.test(rawHref)) return;
      var parsed;
      try {
        parsed = new URL(link.href, window.location.href);
      } catch (_err) {
        return;
      }
      if (parsed.origin !== window.location.origin) return;
      if (parsed.pathname === window.location.pathname && parsed.search === window.location.search && parsed.hash) return;
      if (!isAnyDirty()) return;
      if (!window.appDialog || typeof window.appDialog.confirm !== "function") return;

      event.preventDefault();
      window.appDialog.confirm({
        title: "放弃未保存的修改？",
        message: "当前页面有尚未保存的更改，离开后将丢失已填内容。",
        tone: "danger",
        confirmText: "放弃并离开",
        cancelText: "继续编辑",
      }).then(function (ok) {
        if (!ok) return;
        markAllClean();
        window.location.href = parsed.href;
      });
    });
  }

  // 全站 GET 筛选下拉即选即刷（兼容 select.js 派发的原生 change，自动复位 page=1）
  document.addEventListener("change", function (event) {
    var select = event.target;
    if (!select || !select.matches || !select.matches("select[data-auto-submit]")) return;
    var form = select.form || select.closest("form");
    if (!form) return;
    var method = (form.getAttribute("method") || "get").toLowerCase();
    if (method !== "get") return;
    var pageInput = form.querySelector('input[name="page"]');
    if (pageInput) pageInput.value = "1";
    if (typeof form.requestSubmit === "function") form.requestSubmit();
    else form.submit();
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initDirtyGuards);
  } else {
    initDirtyGuards();
  }
})();
