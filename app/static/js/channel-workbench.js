(() => {
  'use strict';

  const csrfToken = () =>
    document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';

  const showToast = (message, tone, actionUrl, actionLabel) => {
    if (!message) return;
    const normalizedTone = tone === 'danger' || tone === 'error' ? 'danger' : tone === 'info' ? 'info' : 'success';
    if (typeof window.appToast === 'function' && !actionUrl) {
      window.appToast(message, normalizedTone);
      return;
    }
    if (actionUrl && actionLabel) {
      let host = document.querySelector('.app-toast-host');
      if (!host) {
        host = document.createElement('div');
        host.className = 'app-toast-host';
        host.setAttribute('aria-live', 'polite');
        host.setAttribute('role', 'status');
        document.body.appendChild(host);
      }
      const toast = document.createElement('div');
      toast.className = `app-toast app-toast-${normalizedTone}`;
      const icon = document.createElement('span');
      icon.className = 'app-toast-icon';
      icon.setAttribute('aria-hidden', 'true');
      const text = document.createElement('span');
      text.textContent = message;
      const link = document.createElement('a');
      link.href = actionUrl;
      link.className = 'pl-toast-link';
      link.textContent = actionLabel;
      toast.append(icon, text, link);
      host.appendChild(toast);
      requestAnimationFrame(() => toast.classList.add('is-visible'));
      window.setTimeout(() => {
        toast.classList.remove('is-visible');
        window.setTimeout(() => toast.remove(), 250);
      }, normalizedTone === 'danger' ? 5000 : 4200);
      return;
    }
    const monitor = document.querySelector('[data-action-monitor]');
    const summary = monitor?.querySelector('[data-action-summary]');
    if (monitor && summary) {
      monitor.dataset.state = normalizedTone === 'danger' ? 'error' : normalizedTone;
      summary.textContent = message;
      monitor.hidden = false;
    }
  };

  // 1. 微桥 iPhone 实时状态 10s 增量轮询（页面不可见时暂停，异常静默等待下次）。
  const setupLiveSummary = () => {
    const box = document.getElementById('device-summary');
    if (!box || !box.dataset.liveUrl) return;
    const set = (key, text) => {
      const node = box.querySelector(`[data-live="${key}"]`);
      if (node) node.textContent = text;
    };
    const pct = (value) => (value === null || value === undefined ? '-' : `${value}%`);
    const refresh = async () => {
      if (document.hidden) return;
      try {
        const response = await fetch(box.dataset.liveUrl, {
          headers: { Accept: 'application/json' },
          credentials: 'same-origin',
        });
        if (!response.ok) return;
        const d = await response.json();
        const onlineNode = box.querySelector('[data-live="online"]');
        if (onlineNode) {
          onlineNode.textContent = d.online ? '在线' : '离线';
          onlineNode.className = `chip ${d.online ? 'chip-success' : 'chip-muted'}`;
        }
        set('battery', `电量 ${pct(d.battery_percent)}${d.battery_state ? ` · ${d.battery_state}` : ''}`);
        set('memory', `内存 ${pct(d.memory_used_percent)}`);
        const backlogNode = box.querySelector('[data-live="backlog"]');
        if (backlogNode) {
          backlogNode.textContent = `积压 ${d.pending ?? 0}${d.running ? ` · 执行中 ${d.running}` : ''}`;
          backlogNode.className = (d.pending || d.running) ? 'chip badge-warning' : 'page-meta';
        }
        const lagNode = box.querySelector('[data-live="lag"]');
        if (lagNode) {
          lagNode.textContent = `上报延迟 ${d.lag_p90 === null || d.lag_p90 === undefined ? '-' : `${d.lag_p90} 秒`}`;
          lagNode.className = d.lag_warn ? 'chip badge-warning' : 'page-meta';
        }
        set(
          'seen',
          `心跳 ${d.last_seen_at ? new Date(d.last_seen_at).toLocaleTimeString('zh-CN', { hour12: false }) : '-'}`,
        );
      } catch (_) {
        /* 网络抖动不打扰操作人员 */
      }
    };
    const timer = window.setInterval(refresh, 10000);
    window.addEventListener('pagehide', () => window.clearInterval(timer), { once: true });
  };

  // 2. 账号工作台「已装技能」行内即时开关。
  const setupSkillToggles = () => {
    const toggles = Array.from(document.querySelectorAll('[data-ch-skill-toggle]'));
    if (!toggles.length) return;

    const updateEnabledCount = () => {
      const enabledCount = toggles.filter((item) => item.checked).length;
      const badge = document.querySelector('[data-ch-skills-enabled-count]');
      const summary = document.querySelector('[data-ch-skills-summary]');
      if (badge) badge.textContent = String(enabledCount);
      if (summary) summary.textContent = `已启用 ${enabledCount} / 共 ${toggles.length}`;
    };

    toggles.forEach((toggle) => {
      toggle.addEventListener('change', async () => {
        const desired = toggle.checked;
        const row = toggle.closest('.ch-skill-row');
        const missingChip = row?.querySelector('[data-ch-skill-missing]');
        const toggleUrl = toggle.dataset.toggleUrl || '/plugins/toggle-direct';
        const formData = new FormData();
        formData.append('csrf_token', toggle.dataset.csrfToken || csrfToken());
        formData.append('bot_id', toggle.dataset.botId || '');
        formData.append('plugin_id', toggle.dataset.pluginId || '');
        formData.append('enabled', desired ? 'true' : 'false');
        formData.append('group_default_enabled', 'false');

        toggle.disabled = true;
        toggle.setAttribute('aria-busy', 'true');
        try {
          const response = await fetch(toggleUrl, {
            method: 'POST',
            headers: {
              Accept: 'application/json',
              'X-CSRF-Token': toggle.dataset.csrfToken || csrfToken(),
              'X-Requested-With': 'fetch',
            },
            credentials: 'same-origin',
            body: formData,
          });
          const payload = await response.json().catch(() => ({}));
          if (!response.ok || payload.ok === false) {
            toggle.checked = !desired;
            showToast(payload.notice || payload.detail || '操作未能完成，请稍后重试', 'error');
            return;
          }
          toggle.checked = Boolean(payload.is_enabled);
          if (missingChip) {
            missingChip.hidden = !payload.needs_config;
          }
          if (payload.needs_config) {
            showToast(payload.notice || '已绑定，请补充必填配置后生效', 'info', payload.config_url, '去配置');
          } else {
            showToast(payload.notice || (toggle.checked ? '技能已启用' : '技能已停用'), 'success');
          }
          updateEnabledCount();
        } catch (_) {
          toggle.checked = !desired;
          showToast('网络暂时不可用，已恢复原状态', 'error');
        } finally {
          toggle.disabled = false;
          toggle.removeAttribute('aria-busy');
        }
      });
    });
  };

  // 3. 账号工作台「群聊」Tab 行内运行模式切换（可选）。
  const setupGroupModes = () => {
    document.querySelectorAll('[data-ch-group-mode]').forEach((select) => {
      let prev = select.value;
      select.addEventListener('change', async () => {
        const next = select.value;
        const url = select.dataset.modeUrl;
        if (!url) return;
        const formData = new FormData();
        formData.append('csrf_token', select.dataset.csrfToken || csrfToken());
        formData.append('management_status', next);
        select.disabled = true;
        try {
          const response = await fetch(url, {
            method: 'POST',
            headers: {
              Accept: 'application/json',
              'X-CSRF-Token': select.dataset.csrfToken || csrfToken(),
              'X-Requested-With': 'fetch',
            },
            credentials: 'same-origin',
            body: formData,
          });
          const payload = await response.json().catch(() => ({}));
          if (!response.ok || payload.ok === false) {
            select.value = prev;
            showToast(payload.notice || payload.detail || '切换群状态失败', 'error');
            return;
          }
          prev = next;
          showToast(payload.notice || '群运行模式已更新', 'success');
        } catch (_) {
          select.value = prev;
          showToast('网络暂时不可用，请重试', 'error');
        } finally {
          select.disabled = false;
        }
      });
    });
  };

  setupLiveSummary();
  setupSkillToggles();
  setupGroupModes();
})();
