(() => {
  'use strict';

  const card = document.querySelector('[data-dash-onboarding]');
  if (!card) return;

  const tenantId = card.dataset.tenantId || 'default';
  const allDone = card.dataset.allDone === 'true';
  const keys = {
    dismissed: `fulcrum:onboarding-dismissed:${tenantId}`,
    seenIncomplete: `fulcrum:onboarding-seen-incomplete:${tenantId}`,
    celebrated: `fulcrum:onboarding-celebrated:${tenantId}`,
  };

  const readStore = (key) => {
    try {
      return window.localStorage.getItem(key);
    } catch (_) {
      return null;
    }
  };

  const writeStore = (key, value) => {
    try {
      window.localStorage.setItem(key, value);
    } catch (_) {
      /* 存储不可用时仅跳过持久化，不阻断页面使用 */
    }
  };

  const incompletePanel = card.querySelector('[data-dash-onboarding-incomplete]');
  const donePanel = card.querySelector('[data-dash-onboarding-done]');
  const toggleBtn = card.querySelector('[data-onboarding-toggle]');
  const stepsBox = card.querySelector('[data-onboarding-steps]');
  const dismissBtn = card.querySelector('[data-onboarding-dismiss]');
  const celebrateCloseBtn = card.querySelector('[data-onboarding-celebrate-close]');

  if (!allDone) {
    writeStore(keys.seenIncomplete, '1');
    if (readStore(keys.dismissed) === '1') {
      card.hidden = true;
      return;
    }
    if (incompletePanel) incompletePanel.hidden = false;
    if (donePanel) donePanel.hidden = true;
    card.hidden = false;
  } else {
    const seen = readStore(keys.seenIncomplete) === '1';
    const celebrated = readStore(keys.celebrated) === '1';
    if (seen && !celebrated) {
      if (incompletePanel) incompletePanel.hidden = true;
      if (donePanel) donePanel.hidden = false;
      card.hidden = false;
    } else {
      card.hidden = true;
      return;
    }
  }

  toggleBtn?.addEventListener('click', () => {
    if (!stepsBox) return;
    const expanded = toggleBtn.getAttribute('aria-expanded') === 'true';
    const next = !expanded;
    toggleBtn.setAttribute('aria-expanded', String(next));
    toggleBtn.textContent = next ? '收起步骤' : '展开 4 步';
    stepsBox.hidden = !next;
    card.classList.toggle('is-expanded', next);
  });

  dismissBtn?.addEventListener('click', () => {
    writeStore(keys.dismissed, '1');
    card.hidden = true;
    if (typeof window.appToast === 'function') {
      window.appToast('已收起，随时可从右上角账号菜单「新手引导」重新查看', 'info');
    }
  });

  celebrateCloseBtn?.addEventListener('click', () => {
    writeStore(keys.celebrated, '1');
    card.hidden = true;
  });
})();
