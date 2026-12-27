/* 统一提示条:window.appToast(message, tone, options)。
 * tone: success(默认) / danger(或 error) / info
 * options(可选): { actionUrl, actionLabel, duration }
 * 最多同时展示 3 条(FIFO),悬停或键盘聚焦暂停倒计时,支持显式关闭钮。
 */
(function () {
  "use strict";

  var MAX_VISIBLE = 3;
  var host = null;

  function ensureHost() {
    if (host && document.body.contains(host)) return host;
    host = document.createElement("div");
    host.className = "app-toast-host";
    host.setAttribute("aria-live", "polite");
    document.body.appendChild(host);
    return host;
  }

  function safeHref(raw) {
    if (typeof raw !== "string" || !raw) return "";
    try {
      var parsed = new URL(raw, window.location.href);
      if (parsed.origin !== window.location.origin) return "";
      return parsed.pathname + parsed.search + parsed.hash;
    } catch (_err) {
      return "";
    }
  }

  function dismissToast(toast) {
    if (!toast || toast.dataset.dismissing === "1") return;
    toast.dataset.dismissing = "1";
    toast.classList.remove("is-visible");
    setTimeout(function () {
      if (toast.isConnected) toast.remove();
    }, 240);
  }

  window.appToast = function (message, tone, options) {
    var opts = options && typeof options === "object" ? options : {};
    var kind = tone === "danger" || tone === "error" ? "danger" : (tone === "info" ? "info" : "success");
    var container = ensureHost();

    // 超出 3 条时提前移除最早的提示(FIFO)
    var active = Array.from(container.querySelectorAll('.app-toast:not([data-dismissing="1"])'));
    while (active.length >= MAX_VISIBLE) {
      dismissToast(active.shift());
    }

    var toast = document.createElement("div");
    toast.className = "app-toast app-toast-" + kind;
    toast.setAttribute("role", kind === "danger" ? "alert" : "status");
    toast.setAttribute("aria-live", kind === "danger" ? "assertive" : "polite");

    var icon = document.createElement("span");
    icon.className = "app-toast-icon";
    icon.setAttribute("aria-hidden", "true");

    var body = document.createElement("span");
    body.className = "app-toast-body";
    var text = document.createElement("span");
    text.textContent = message;
    body.appendChild(text);

    var actionHref = safeHref(opts.actionUrl || "");
    var actionLabel = typeof opts.actionLabel === "string" ? opts.actionLabel.trim() : "";
    if (actionHref && actionLabel) {
      var link = document.createElement("a");
      link.className = "pl-toast-link";
      link.href = actionHref;
      link.textContent = actionLabel;
      body.appendChild(link);
    }

    var closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "app-toast-close";
    closeBtn.setAttribute("aria-label", "关闭提示");
    var closeIcon = document.createElement("span");
    closeIcon.className = "i i-x";
    closeIcon.setAttribute("aria-hidden", "true");
    closeBtn.appendChild(closeIcon);

    toast.append(icon, body, closeBtn);
    container.appendChild(toast);

    var hasAction = !!(actionHref && actionLabel);
    var defaultDuration = kind === "danger" ? 8000 : (hasAction ? 5000 : 3200);
    var remainingMs = typeof opts.duration === "number" && opts.duration > 0 ? opts.duration : defaultDuration;
    var timer = null;
    var startedAt = 0;
    var hovering = false;
    var focused = false;

    function clearTimer() {
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
    }

    function pause() {
      if (!timer) return;
      remainingMs = Math.max(0, remainingMs - (Date.now() - startedAt));
      clearTimer();
    }

    function start(ms) {
      clearTimer();
      remainingMs = ms;
      startedAt = Date.now();
      timer = setTimeout(function () { dismissToast(toast); }, remainingMs);
    }

    closeBtn.addEventListener("click", function () {
      clearTimer();
      dismissToast(toast);
    });
    toast.addEventListener("mouseenter", function () {
      hovering = true;
      pause();
    });
    toast.addEventListener("mouseleave", function () {
      hovering = false;
      if (!focused && toast.dataset.dismissing !== "1") start(Math.max(remainingMs, 1500));
    });
    toast.addEventListener("focusin", function () {
      focused = true;
      pause();
    });
    toast.addEventListener("focusout", function (event) {
      if (toast.contains(event.relatedTarget)) return;
      focused = false;
      if (!hovering && toast.dataset.dismissing !== "1") start(Math.max(remainingMs, 1500));
    });

    requestAnimationFrame(function () { toast.classList.add("is-visible"); });
    start(remainingMs);
    return toast;
  };
})();
