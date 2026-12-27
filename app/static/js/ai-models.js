(() => {
  'use strict';

  const readProviderMeta = (provider, picker) => {
    const isSelect = provider.tagName === 'SELECT';
    const source = isSelect ? provider.selectedOptions?.[0] : provider;
    let names = [];
    try {
      names = JSON.parse(source?.dataset.models || '[]');
    } catch (_) {
      names = [];
    }
    if (!Array.isArray(names)) names = [];
    const recommended = (source?.dataset.recommendedModel || picker.dataset.recommendedModel || '').trim();
    if (recommended) {
      const idx = names.findIndex((item) => String(item) === recommended);
      if (idx > 0) {
        const copy = names.slice();
        const [rec] = copy.splice(idx, 1);
        names = [rec, ...copy];
      }
    }
    return { names, isSelect };
  };

  document.querySelectorAll('[data-ai-model-picker]').forEach((picker) => {
    const provider = picker.querySelector('[data-ai-provider]');
    const model = picker.querySelector('[data-ai-model]');
    const list = picker.querySelector('[data-ai-model-list]');
    if (!provider || !model || !list) return;

    const refresh = (changed) => {
      const { names } = readProviderMeta(provider, picker);
      list.replaceChildren();
      names.forEach((name) => {
        const option = document.createElement('option');
        option.value = String(name);
        list.appendChild(option);
      });
      if (changed) {
        model.value = '';
        model.dispatchEvent(new Event('input', { bubbles: true }));
      }
      // 目录随供应商更换；共享搜索框只刷新候选，不改写当前手填或继承值。
      list.closest('[data-config-suggestions]')?.dispatchEvent(new Event('config-suggestions:refresh'));
    };

    if (provider.tagName === 'SELECT') {
      provider.addEventListener('change', () => refresh(true));
    }
    provider.form?.addEventListener('reset', () => setTimeout(() => refresh(false), 0));
    refresh(false);
  });

  // 群级「AI 对话」折叠覆写区状态同步与一键恢复沿用全局。
  document.querySelectorAll('[data-ai-group-override]').forEach((details) => {
    const provider = details.querySelector('[data-ai-provider]');
    const model = details.querySelector('[data-ai-model]');
    const badge = details.querySelector('[data-ai-override-badge]');
    const summary = details.querySelector('[data-ai-override-summary]');
    const resetBtn = details.querySelector('[data-ai-reset-override]');
    if (!provider || !model) return;

    const sync = () => {
      const hasOverride = Boolean(provider.value.trim() || model.value.trim());
      details.classList.toggle('is-overridden', hasOverride);
      if (badge) badge.hidden = !hasOverride;
      if (summary) summary.hidden = hasOverride;
      if (resetBtn) resetBtn.hidden = !hasOverride;
    };

    provider.addEventListener('change', sync);
    model.addEventListener('input', sync);
    model.addEventListener('change', sync);
    resetBtn?.addEventListener('click', () => {
      provider.value = '';
      model.value = '';
      provider.dispatchEvent(new Event('change', { bubbles: true }));
      model.dispatchEvent(new Event('input', { bubbles: true }));
      model.dispatchEvent(new Event('change', { bubbles: true }));
      sync();
      details.querySelector('summary')?.focus();
    });
    sync();
  });
})();
