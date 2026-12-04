(() => {
  const search = document.querySelector('[data-provider-search]');
  if (search) {
    const input = search.querySelector('input');
    const filter = search.querySelector('[data-provider-filter]');
    const list = document.getElementById('ai-provider-model-list');
    const rows = Array.from(list.children, (element) => ({
      element,
      name: element.querySelector('code').textContent.toLowerCase(),
      sources: element.dataset.sources.trim().split(/\s+/),
    }));
    const count = document.querySelector('[data-provider-model-count]');
    const noMatch = document.querySelector('[data-provider-no-match]');

    function filterModels() {
      const query = input.value.trim().toLowerCase();
      const source = filter.value;
      let visibleCount = 0;
      rows.forEach(({element, name, sources}) => {
        const matches = name.includes(query) && (source === 'all' || sources.includes(source));
        element.hidden = !matches;
        if (matches) visibleCount += 1;
      });
      list.hidden = visibleCount === 0;
      list.scrollTop = 0;
      noMatch.hidden = visibleCount !== 0;
      count.textContent = query || source !== 'all' ? `匹配 ${visibleCount} / ${rows.length}` : `${rows.length} 个模型`;
    }

    input.addEventListener('input', filterModels);
    filter.addEventListener('change', filterModels);
    filterModels();
    search.hidden = false;
  }

  const editor = document.getElementById('provider-model-editor');
  if (editor) {
    const form = editor.querySelector('form');
    const single = editor.querySelector('[data-model-single]');
    const bulk = editor.querySelector('[data-model-bulk]');
    const input = single.querySelector('input');
    const textarea = bulk.querySelector('textarea');
    const title = editor.querySelector('h2');
    const references = editor.querySelector('[data-model-references]');
    const error = editor.querySelector('[data-model-error]');
    document.querySelectorAll('[data-model-edit]').forEach((trigger) => {
      trigger.addEventListener('click', () => {
        const model = trigger.dataset.modelEdit;
        const editing = Boolean(model);
        const usage = trigger.dataset.modelReferences;
        form.elements.operation.value = editing ? 'edit' : 'add';
        form.elements.original.value = model;
        form.elements.revision.value = form.elements.revision.dataset.currentRevision;
        single.hidden = input.disabled = !editing;
        bulk.hidden = textarea.disabled = editing;
        input.value = model;
        textarea.value = '';
        references.hidden = !usage;
        if (usage) references.textContent = `当前引用：${usage}。如需更换实际使用的模型，请编辑对应配置。`;
        title.textContent = editing ? '编辑手动模型' : '添加手动模型';
        form.querySelector('[type="submit"]').textContent = editing ? '保存' : '添加';
        error.hidden = true;
        (editing ? input : textarea).focus();
      });
    });
    if (editor.hasAttribute('data-reopen')) {
      editor.showModal();
      (input.disabled ? textarea : input).focus();
      editor.addEventListener('close', () => document.querySelector('[data-model-edit=""]')?.focus(), {once: true});
    }
  }

  document.querySelectorAll('[data-provider-check]').forEach((form) => {
    const output = document.getElementById(form.dataset.providerCheck);
    const button = form.querySelector('[type="submit"]');
    const model = form.querySelector('input[name="model"]:not([type="hidden"])');
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (button.disabled) return;
      const data = new FormData(form);
      const idleLabel = button.textContent;
      const testedModel = model ? model.value.trim() : '';
      button.disabled = true;
      button.textContent = '测试中…';
      button.setAttribute('aria-busy', 'true');
      if (model) model.readOnly = true;
      output.dataset.state = 'pending';
      output.textContent = '正在等待供应商响应…';
      try {
        const response = await fetch(form.action, {method: 'POST', body: data, headers: {Accept: 'application/json'}});
        if (!response.headers.get('content-type')?.includes('application/json')) throw new Error();
        const result = await response.json();
        output.dataset.state = response.ok && result.ok ? 'success' : 'error';
        const message = result.message || (response.status === 403 ? '当前会话没有操作权限，请刷新页面后重试。' : '未能完成测试。');
        output.textContent = testedModel ? `${testedModel} · ${message}` : message;
      } catch {
        output.dataset.state = 'error';
        output.textContent = '未收到测试结果，请检查网络或刷新页面后重试。';
      } finally {
        if (model) model.readOnly = false;
        button.textContent = idleLabel;
        button.removeAttribute('aria-busy');
        button.disabled = false;
      }
    });
  });

  const connection = document.querySelector('[data-provider-connection-form]');
  document.querySelectorAll('[data-provider-preset]').forEach((link) => {
    link.addEventListener('click', (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      link.parentElement.querySelector('[aria-current]')?.removeAttribute('aria-current');
      link.setAttribute('aria-current', 'true');
      if (connection.elements.api_base.value !== link.dataset.base) {
        connection.elements.api_key.value = '';
      }
      connection.elements.name.value = link.dataset.name;
      connection.elements.api_base.value = link.dataset.base;
      (link.dataset.base ? connection.elements.api_key : connection.elements.name).focus();
    });
  });
})();
