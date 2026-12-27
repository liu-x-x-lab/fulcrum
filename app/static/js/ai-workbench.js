(() => {
  'use strict';

  const ENDPOINT_SUFFIXES = [
    '/chat/completions',
    '/completions',
    '/responses',
    '/images/generations',
    '/images/edits',
    '/models',
  ];

  const detectEndpointSuffix = (raw) => {
    const trimmed = String(raw || '').trim().replace(/\/+$/, '');
    if (!trimmed) return null;
    const lower = trimmed.toLowerCase();
    for (const suffix of ENDPOINT_SUFFIXES) {
      if (lower.endsWith(suffix)) {
        const suggested = trimmed.slice(0, trimmed.length - suffix.length).replace(/\/+$/, '');
        if (suggested && /^https?:\/\//i.test(suggested)) {
          return { suffix, suggested };
        }
      }
    }
    return null;
  };

  const confirmDialog = (options) => {
    if (window.appDialog && typeof window.appDialog.confirm === 'function') {
      return window.appDialog.confirm(options);
    }
    return Promise.resolve(window.confirm(options.message || options.title || '确认继续？'));
  };

  const setupEndpointDetector = (input, box) => {
    if (!input || !box) return;
    const messageEl = box.querySelector('[data-ai-endpoint-fix-text]');
    const btnEl = box.querySelector('[data-ai-endpoint-fix-btn]');
    let suggestedValue = '';

    const check = () => {
      const hit = detectEndpointSuffix(input.value);
      if (!hit) {
        box.hidden = true;
        suggestedValue = '';
        return;
      }
      suggestedValue = hit.suggested;
      if (messageEl) {
        messageEl.textContent = `请填写服务根地址（通常以 /v1 结尾），不要包含 ${hit.suffix}`;
      }
      if (btnEl) {
        btnEl.textContent = `改为 ${hit.suggested}`;
      }
      box.hidden = false;
    };

    input.addEventListener('input', check);
    input.addEventListener('blur', check);
    btnEl?.addEventListener('click', () => {
      if (!suggestedValue) return;
      input.value = suggestedValue;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
      input.focus();
      check();
    });
    check();
  };

  const setupSecretWidgets = (root) => {
    root.querySelectorAll('[data-ai-secret-wrap]').forEach((wrap) => {
      const input = wrap.querySelector('input');
      const toggle = wrap.querySelector('[data-ai-secret-toggle]');
      if (!input) return;

      const trimWhitespace = () => {
        const next = input.value.trim();
        if (next !== input.value) {
          input.value = next;
          input.dispatchEvent(new Event('input', { bubbles: true }));
        }
      };

      input.addEventListener('paste', (event) => {
        const text = event.clipboardData?.getData('text');
        if (typeof text !== 'string') return;
        const cleaned = text.replace(/\s+/g, ' ').trim();
        const trimmed = text.trim();
        if (trimmed !== text || /[\r\n]/.test(text)) {
          event.preventDefault();
          const finalText = /[\r\n]/.test(text) ? text.replace(/[\r\n\t]+/g, '').trim() : cleaned;
          const start = input.selectionStart ?? input.value.length;
          const end = input.selectionEnd ?? input.value.length;
          input.value = input.value.slice(0, start) + finalText + input.value.slice(end);
          const caret = start + finalText.length;
          input.setSelectionRange?.(caret, caret);
          input.dispatchEvent(new Event('input', { bubbles: true }));
        }
      });
      input.addEventListener('blur', trimWhitespace);

      if (toggle) {
        const icon = toggle.querySelector('.i');
        toggle.addEventListener('click', () => {
          const showing = input.type === 'text';
          input.type = showing ? 'password' : 'text';
          toggle.setAttribute('aria-pressed', String(!showing));
          toggle.setAttribute('aria-label', showing ? '显示 API 密钥' : '隐藏 API 密钥');
          toggle.setAttribute('title', showing ? '显示 API 密钥' : '隐藏 API 密钥');
          if (icon) {
            icon.classList.toggle('i-eye', showing);
            icon.classList.toggle('i-eye-off', !showing);
          }
          input.focus();
        });
      }
    });
  };

  // 1. 0→1 快速接入向导
  const setupOnboarding = () => {
    const root = document.querySelector('[data-ai-onboarding]');
    if (!root) return;

    const cards = Array.from(root.querySelectorAll('.ai-preset-card'));
    const radios = cards.map((card) => card.querySelector('input[type="radio"]')).filter(Boolean);
    const customFields = root.querySelector('[data-ai-custom-fields]');
    const strip = root.querySelector('[data-ai-selected-strip]');
    const selectedName = root.querySelector('[data-ai-selected-name]');
    const selectedHost = root.querySelector('[data-ai-selected-host]');
    const helpLink = root.querySelector('[data-ai-help-link]');
    const helpText = root.querySelector('[data-ai-help-text]');
    const editBaseBtn = root.querySelector('[data-ai-edit-base]');
    const nameInput = root.querySelector('[data-ai-onboarding-name]');
    const baseInput = root.querySelector('[data-ai-onboarding-base]');
    const endpointRow = root.querySelector('[data-ai-endpoint-row]');
    const endpointInput = root.querySelector('[data-ai-endpoint-input]');
    const keyInput = root.querySelector('[data-ai-onboarding-key]');
    const fixBox = root.querySelector('[data-ai-endpoint-fix]');
    const errorBox = root.querySelector('[data-ai-onboarding-error]');
    const customModelInput = root.querySelector('[data-ai-custom-model]');
    let manualBaseOpen = Boolean(root.dataset.manualBase === 'true');

    setupSecretWidgets(root);
    setupEndpointDetector(baseInput, fixBox);

    const applyCard = (card, userChanged) => {
      if (!card) return;
      cards.forEach((item) => item.classList.toggle('is-selected', item === card));
      const key = card.dataset.preset || 'custom';
      const isCustom = key === 'custom';
      const requiresEndpoint = card.dataset.requiresEndpoint === 'true';
      const apiBase = card.dataset.apiBase || '';
      const host = card.dataset.host || apiBase.replace(/^https?:\/\//i, '');
      const name = card.dataset.name || '';
      const docUrl = card.dataset.docUrl || '';
      const docLabel = card.dataset.docLabel || '前往控制台获取密钥';

      if (selectedName) selectedName.textContent = isCustom ? '自定义接口' : name;
      if (selectedHost) {
        selectedHost.textContent = host;
        selectedHost.hidden = isCustom || !host;
      }
      if (editBaseBtn) editBaseBtn.hidden = isCustom;
      if (strip) strip.hidden = isCustom;

      if (helpLink) {
        if (docUrl && !isCustom) {
          helpLink.href = docUrl;
          helpLink.hidden = false;
          if (helpText) helpText.textContent = docLabel;
        } else {
          helpLink.hidden = true;
        }
      }

      if (userChanged) {
        manualBaseOpen = false;
        if (baseInput) {
          baseInput.value = isCustom ? '' : apiBase;
          baseInput.dispatchEvent(new Event('input', { bubbles: true }));
        }
        if (nameInput && isCustom) nameInput.value = '';
      } else if (baseInput && !isCustom && !baseInput.value.trim()) {
        baseInput.value = apiBase;
      }

      const showCustomFields = isCustom || manualBaseOpen;
      if (customFields) customFields.hidden = !showCustomFields;
      if (baseInput) {
        baseInput.required = isCustom || manualBaseOpen;
      }
      if (endpointRow) endpointRow.hidden = !requiresEndpoint;
      if (endpointInput) {
        endpointInput.required = requiresEndpoint;
        if (!requiresEndpoint && userChanged) endpointInput.value = '';
      }
    };

    radios.forEach((radio, index) => {
      radio.addEventListener('change', () => {
        if (radio.checked) applyCard(cards[index], true);
      });
    });

    editBaseBtn?.addEventListener('click', () => {
      manualBaseOpen = true;
      if (customFields) customFields.hidden = false;
      const checked = radios.find((r) => r.checked);
      const card = checked ? cards[radios.indexOf(checked)] : null;
      if (baseInput && card && !baseInput.value.trim()) {
        baseInput.value = card.dataset.apiBase || '';
      }
      if (baseInput) {
        baseInput.required = true;
        baseInput.focus();
        baseInput.select?.();
      }
    });

    const initialIndex = Math.max(0, radios.findIndex((r) => r.checked));
    if (cards[initialIndex]) applyCard(cards[initialIndex], false);

    // 校验或连接失败返回时，按错误类型自动聚焦对应字段并标记 aria-invalid。
    if (errorBox) {
      const text = errorBox.textContent || '';
      let target = keyInput;
      if (customModelInput && !customModelInput.closest('[hidden]')) {
        target = customModelInput;
      } else if (/接入点|endpoint/i.test(text) && endpointInput && !endpointRow?.hidden) {
        target = endpointInput;
      } else if (/地址|\/v1|completions|responses|generations/i.test(text) && baseInput) {
        manualBaseOpen = true;
        if (customFields) customFields.hidden = false;
        target = baseInput;
      }
      if (target && !target.disabled) {
        target.setAttribute('aria-invalid', 'true');
        target.focus();
      }
    }
  };

  // 2. 能力配置页（折叠卡、人设快捷模板与字数计数）
  const setupCapabilities = () => {
    const form = document.querySelector('[data-ai-capabilities-form]');
    if (!form) return;

    form.querySelectorAll('[data-ai-cap-toggle]').forEach((toggle) => {
      const targetId = toggle.getAttribute('aria-controls');
      const panel = targetId ? document.getElementById(targetId) : null;
      const card = toggle.closest('.ai-cap-card');
      const subtitle = card?.querySelector('[data-ai-cap-subtitle]') || null;
      if (!panel) return;

      const sync = () => {
        const expanded = toggle.checked;
        panel.hidden = !expanded;
        toggle.setAttribute('aria-expanded', String(expanded));
        if (subtitle) subtitle.hidden = expanded;
        if (card) {
          card.classList.toggle('is-expanded', expanded);
          card.classList.toggle('is-collapsed', !expanded);
        }
      };

      toggle.addEventListener('change', sync);
      sync();
    });

    const personaInput = form.querySelector('[data-ai-persona-input]');
    const personaCount = form.querySelector('[data-ai-persona-count]');
    const chips = Array.from(form.querySelectorAll('[data-ai-persona-chip]'));
    if (personaInput) {
      const maxLen = Number(personaInput.getAttribute('maxlength') || 2000);
      const defaultPersona = personaInput.dataset.defaultPersona || '';
      const presetTexts = new Set(chips.map((chip) => (chip.dataset.prompt || '').trim()).filter(Boolean));
      const feedback = form.querySelector('[data-ai-persona-feedback]');

      const syncCountAndChips = () => {
        const len = personaInput.value.length;
        if (personaCount) {
          personaCount.textContent = `${len} / ${maxLen}`;
          personaCount.classList.toggle('is-near-limit', len >= Math.floor(maxLen * 0.9));
        }
        const current = personaInput.value.trim();
        chips.forEach((chip) => {
          const match = Boolean(current) && current === (chip.dataset.prompt || '').trim();
          chip.classList.toggle('is-applied', match);
          chip.setAttribute('aria-pressed', String(match));
        });
      };

      chips.forEach((chip) => {
        chip.addEventListener('click', async () => {
          const nextPrompt = chip.dataset.prompt || '';
          const label = chip.dataset.label || chip.textContent?.trim() || '模板';
          const current = personaInput.value.trim();
          const isBuiltIn = !current || current === defaultPersona.trim() || presetTexts.has(current);
          if (!isBuiltIn && current !== nextPrompt.trim()) {
            const ok = await confirmDialog({
              title: '替换当前人格设定？',
              message: '套用模板将覆盖你已输入的自定义内容。',
              confirmText: '替换',
              cancelText: '继续保留',
            });
            if (!ok) {
              personaInput.focus();
              return;
            }
          }
          personaInput.value = nextPrompt;
          personaInput.dispatchEvent(new Event('input', { bubbles: true }));
          if (feedback) {
            feedback.textContent = `已套用「${label}」模板`;
            feedback.hidden = false;
          }
          syncCountAndChips();
          personaInput.focus();
        });
      });

      personaInput.addEventListener('input', () => {
        if (feedback && !feedback.hidden) feedback.hidden = true;
        syncCountAndChips();
      });
      syncCountAndChips();
    }
  };

  // 3. 模型服务新增/编辑表单联动
  const setupProviderForm = () => {
    const form = document.querySelector('[data-ai-provider-form]');
    if (!form) return;

    setupSecretWidgets(form);

    const nameInput = form.querySelector('[data-ai-provider-name]');
    const baseInput = form.querySelector('[data-ai-provider-base]');
    const keyInput = form.querySelector('[data-ai-provider-key]');
    const enabledToggle = form.querySelector('[data-ai-provider-enabled]');
    const clearKeyBox = form.querySelector('[data-ai-clear-key]');
    const autoRefreshBox = form.querySelector('[data-ai-auto-refresh]');
    const baseChangedWarn = form.querySelector('[data-ai-base-changed-warn]');
    const inUseWarn = form.querySelector('[data-ai-in-use-warn]');
    const fixBox = form.querySelector('[data-ai-endpoint-fix]');
    const presetChips = Array.from(form.querySelectorAll('[data-ai-provider-preset]'));
    const initialBase = (form.dataset.initialApiBase || '').trim().replace(/\/+$/, '');
    const keyConfigured = form.dataset.keyConfigured === 'true';
    const inUse = form.dataset.inUse === 'true';
    const originalPlaceholder = keyInput?.getAttribute('placeholder') || '';
    let lastAutoName = '';

    setupEndpointDetector(baseInput, fixBox);

    presetChips.forEach((chip) => {
      chip.addEventListener('click', () => {
        presetChips.forEach((item) => {
          const active = item === chip;
          item.classList.toggle('is-applied', active);
          item.setAttribute('aria-pressed', String(active));
        });
        const isCustom = chip.dataset.preset === 'custom';
        const nextName = chip.dataset.name || '';
        const nextBase = chip.dataset.apiBase || '';
        if (nameInput && (!nameInput.value.trim() || nameInput.value.trim() === lastAutoName)) {
          nameInput.value = isCustom ? '' : nextName;
          lastAutoName = isCustom ? '' : nextName;
        }
        if (baseInput) {
          baseInput.value = isCustom ? '' : nextBase;
          baseInput.dispatchEvent(new Event('input', { bubbles: true }));
          if (isCustom) baseInput.focus();
          else keyInput?.focus();
        }
      });
    });

    const syncSafetyState = () => {
      const currentBase = (baseInput?.value || '').trim().replace(/\/+$/, '');
      const baseChanged = Boolean(initialBase && keyConfigured && currentBase && currentBase !== initialBase);
      const clearing = Boolean(clearKeyBox?.checked);

      if (baseChangedWarn) baseChangedWarn.hidden = !baseChanged || clearing;
      if (keyInput) {
        keyInput.disabled = clearing;
        if (clearing) {
          keyInput.value = '';
          keyInput.required = false;
        } else {
          keyInput.required = baseChanged;
          keyInput.placeholder = baseChanged ? '请输入新地址对应的 API 密钥' : originalPlaceholder;
        }
      }

      if (enabledToggle && inUseWarn) {
        inUseWarn.hidden = !(inUse && !enabledToggle.checked);
      }

      if (autoRefreshBox) {
        const canRefresh = !clearing && Boolean(enabledToggle?.checked);
        autoRefreshBox.disabled = !canRefresh;
        if (!canRefresh) autoRefreshBox.checked = false;
      }
    };

    baseInput?.addEventListener('input', syncSafetyState);
    enabledToggle?.addEventListener('change', syncSafetyState);
    clearKeyBox?.addEventListener('change', () => {
      if (clearKeyBox.checked && enabledToggle && enabledToggle.checked) {
        enabledToggle.checked = false;
        enabledToggle.dispatchEvent(new Event('change', { bubbles: true }));
      }
      syncSafetyState();
    });
    syncSafetyState();
  };

  // 4. 脏表单离开保护
  const setupDirtyGuard = () => {
    const forms = Array.from(document.querySelectorAll('form[data-ai-dirty-guard]'));
    if (!forms.length) return;

    const serialize = (form) => {
      const params = [];
      const data = new FormData(form);
      for (const [k, v] of data.entries()) {
        if (k === 'csrf_token' || k === 'action') continue;
        params.push(`${k}=${String(v)}`);
      }
      return params.join('&');
    };

    const snapshots = new Map();
    forms.forEach((form) => {
      snapshots.set(form, serialize(form));
      form.addEventListener('submit', () => {
        snapshots.set(form, serialize(form));
      });
    });

    const isDirty = () => forms.some((form) => snapshots.get(form) !== serialize(form));

    document.querySelectorAll('[data-ai-tab-link], [data-ai-cancel-link]').forEach((link) => {
      link.addEventListener('click', async (event) => {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
        if (link.classList.contains('active') || link.getAttribute('aria-current') === 'page') return;
        if (!isDirty()) return;
        event.preventDefault();
        const href = link.getAttribute('href');
        if (!href) return;
        const ok = await confirmDialog({
          title: '放弃未保存的修改？',
          message: '当前修改尚未保存，离开将丢失已填内容。',
          confirmText: '放弃并离开',
          cancelText: '继续编辑',
          tone: 'danger',
        });
        if (ok) window.location.assign(href);
      });
    });
  };

  setupOnboarding();
  setupCapabilities();
  setupProviderForm();
  setupDirtyGuard();
})();
