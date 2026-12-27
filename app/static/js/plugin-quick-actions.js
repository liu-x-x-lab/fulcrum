(() => {
  'use strict';

  const csrfToken = () =>
    document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';

  const showActionToast = (message, tone, actionUrl, actionLabel) => {
    if (!message) return;
    const kind = tone === 'danger' || tone === 'error' ? 'danger' : tone === 'info' ? 'info' : 'success';
    if (!actionUrl || !actionLabel) {
      if (typeof window.appToast === 'function') {
        window.appToast(message, kind);
      }
      return;
    }
    let host = document.querySelector('.app-toast-host');
    if (!host) {
      host = document.createElement('div');
      host.className = 'app-toast-host';
      host.setAttribute('aria-live', 'polite');
      host.setAttribute('role', 'status');
      document.body.appendChild(host);
    }
    const toast = document.createElement('div');
    toast.className = `app-toast app-toast-${kind}`;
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
    }, kind === 'danger' ? 5000 : 4200);
  };

  // 1. 单账号插件市场/详情页一键绑定+启停开关
  const setupQuickToggles = () => {
    document.querySelectorAll('[data-plugin-quick-toggle]').forEach((toggle) => {
      toggle.addEventListener('change', async () => {
        const desired = toggle.checked;
        const token = toggle.dataset.csrfToken || csrfToken();
        const url = toggle.dataset.toggleUrl || '/plugins/toggle-direct';
        const formData = new FormData();
        formData.append('csrf_token', token);
        formData.append('bot_id', toggle.dataset.botId || '');
        formData.append('plugin_id', toggle.dataset.pluginId || '');
        formData.append('enabled', desired ? 'true' : 'false');
        formData.append('group_default_enabled', 'false');

        const pillLabel = toggle.closest('.pl-quick-toggle')?.querySelector('[data-quick-toggle-label]');
        toggle.disabled = true;
        toggle.setAttribute('aria-busy', 'true');
        try {
          const response = await fetch(url, {
            method: 'POST',
            headers: {
              Accept: 'application/json',
              'X-CSRF-Token': token,
              'X-Requested-With': 'fetch',
            },
            credentials: 'same-origin',
            body: formData,
          });
          const payload = await response.json().catch(() => ({}));
          if (!response.ok || payload.ok === false) {
            toggle.checked = !desired;
            showActionToast(payload.notice || payload.detail || '操作未能完成，请稍后重试', 'danger');
            return;
          }
          const isEnabled = Boolean(payload.is_enabled);
          toggle.checked = isEnabled;
          if (pillLabel) pillLabel.textContent = isEnabled ? '已启用' : '未启用';
          if (payload.needs_config) {
            showActionToast(
              payload.notice || '已绑定，请补充必填配置后生效',
              'info',
              payload.config_url,
              '去补齐配置 →',
            );
          } else if (isEnabled) {
            showActionToast(
              payload.notice || '插件已启用',
              'success',
              payload.action_url || `/chatrooms/plugin-scopes?plugin_id=${toggle.dataset.pluginId || ''}`,
              payload.action_label || '去选择生效群聊 →',
            );
          } else {
            showActionToast(payload.notice || '插件已停用', 'success');
          }
        } catch (_) {
          toggle.checked = !desired;
          showActionToast('网络暂时不可用，已恢复原状态', 'danger');
        } finally {
          toggle.disabled = false;
          toggle.removeAttribute('aria-busy');
        }
      });
    });
  };

  // 2. 群内反向添加未绑定技能（「在本群启用」）
  const setupGroupAddPlugin = () => {
    document.querySelectorAll('[data-group-add-plugin]').forEach((button) => {
      button.addEventListener('click', async () => {
        const url = button.dataset.enableUrl;
        const pluginId = button.dataset.pluginId || '';
        const token = button.dataset.csrfToken || csrfToken();
        if (!url) return;
        const originalText = button.textContent || '在本群启用';
        const formData = new FormData();
        formData.append('csrf_token', token);
        formData.append('plugin_id', pluginId);

        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
        button.textContent = '启用中…';
        try {
          const response = await fetch(url, {
            method: 'POST',
            headers: {
              Accept: 'application/json',
              'X-CSRF-Token': token,
              'X-Requested-With': 'fetch',
            },
            credentials: 'same-origin',
            body: formData,
          });
          const payload = await response.json().catch(() => ({}));
          if (!response.ok || payload.ok === false) {
            showActionToast(payload.notice || payload.detail || '未能在本群启用，请稍后重试', 'danger');
            return;
          }
          if (payload.needs_config) {
            showActionToast(
              payload.notice || '已绑定，还差必填配置即可生效',
              'info',
              payload.config_url,
              '去补齐配置 →',
            );
          } else if (payload.redirect_url) {
            window.location.assign(payload.redirect_url);
            return;
          } else {
            showActionToast(payload.notice || '已在本群启用', 'success');
            window.location.reload();
            return;
          }
        } catch (_) {
          showActionToast('网络暂时不可用，请重试', 'danger');
        } finally {
          button.disabled = false;
          button.removeAttribute('aria-busy');
          button.textContent = originalText;
        }
      });
    });
  };

  // 3. 群插件卡片内一键启用账号级总开关
  const setupQuickEnableBinding = () => {
    document.querySelectorAll('[data-plugin-quick-enable]').forEach((button) => {
      button.addEventListener('click', async () => {
        const url = button.dataset.toggleUrl;
        const token = button.dataset.csrfToken || csrfToken();
        if (!url) return;
        const originalText = button.textContent || '一键启用该技能';
        const formData = new FormData();
        formData.append('csrf_token', token);
        formData.append('enabled', 'true');
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
        button.textContent = '启用中…';
        try {
          const response = await fetch(url, {
            method: 'POST',
            headers: {
              Accept: 'application/json',
              'X-CSRF-Token': token,
              'X-Requested-With': 'fetch',
            },
            credentials: 'same-origin',
            body: formData,
          });
          const payload = await response.json().catch(() => ({}));
          if (!response.ok || payload.ok === false) {
            showActionToast(payload.notice || payload.detail || '启用失败，请稍后重试', 'danger');
            return;
          }
          showActionToast(payload.notice || '已在账号级启用该技能', 'success');
          const warn = button.closest('.chatroom-plugin-warning-row');
          if (warn) warn.hidden = true;
          // 同步移除诊断条里对应技能停用项，无剩余诊断时整体隐藏。
          const bindingId = button.dataset.bindingId || '';
          const banner = document.querySelector('[data-diag-banner]');
          if (banner) {
            const matchSelectors = bindingId
              ? [`[data-diag-code="binding_disabled_${bindingId}"]`, `[data-diag-code="plugin_disabled_${bindingId}"]`]
              : [];
            matchSelectors.forEach((sel) => banner.querySelectorAll(sel).forEach((el) => el.remove()));
            const msgBox = banner.querySelector('[data-diag-messages]');
            const actionBox = banner.querySelector('[data-diag-actions]');
            if (actionBox && !actionBox.children.length) actionBox.hidden = true;
            if (msgBox && !msgBox.children.length) banner.hidden = true;
          }
        } catch (_) {
          showActionToast('网络暂时不可用，请重试', 'danger');
        } finally {
          button.disabled = false;
          button.removeAttribute('aria-busy');
          button.textContent = originalText;
        }
      });
    });
  };

  // 4. 多账号绑定弹窗：二选一单选卡选中态同步
  const setupScopeRadioCards = () => {
    document.querySelectorAll('.pl-scope-radios').forEach((group) => {
      const cards = Array.from(group.querySelectorAll('.pl-scope-radio-card'));
      const sync = () => {
        cards.forEach((card) => {
          const radio = card.querySelector('input[type="radio"]');
          card.classList.toggle('is-selected', Boolean(radio?.checked));
        });
      };
      cards.forEach((card) => {
        card.querySelector('input[type="radio"]')?.addEventListener('change', sync);
      });
      sync();
    });
  };

  // 5. 多账号绑定弹窗：至少勾选 1 个账号才允许提交
  const setupAccountChecklist = () => {
    document.querySelectorAll('[data-pl-account-checklist]').forEach((list) => {
      const form = list.closest('form');
      if (!form) return;
      const submitBtn = form.querySelector('[data-pl-bind-submit]');
      const hint = form.querySelector('[data-pl-account-hint]');
      const boxes = Array.from(list.querySelectorAll('input[type="checkbox"][name="bot_ids"]'));
      if (!boxes.length) return;
      const sync = () => {
        const count = boxes.filter((box) => box.checked).length;
        if (submitBtn) submitBtn.disabled = count === 0;
        if (hint) hint.hidden = count > 0;
      };
      boxes.forEach((box) => box.addEventListener('change', sync));
      form.addEventListener('submit', (event) => {
        if (boxes.filter((box) => box.checked).length === 0) {
          event.preventDefault();
          sync();
        }
      });
      sync();
    });
  };

  setupQuickToggles();
  setupGroupAddPlugin();
  setupQuickEnableBinding();
  setupScopeRadioCards();
  setupAccountChecklist();
})();
