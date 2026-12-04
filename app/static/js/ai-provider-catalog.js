(() => {
  const catalog = document.querySelector('[data-provider-catalog]');
  const search = catalog.querySelector('[data-provider-search]');
  const input = search.querySelector('input');
  const list = document.getElementById('ai-provider-model-list');
  const rows = Array.from(list.children, (row) => ({
    element: row,
    name: row.querySelector('code').textContent.toLowerCase(),
  }));
  const count = catalog.querySelector('[data-provider-model-count]');
  const noMatch = catalog.querySelector('[data-provider-no-match]');

  function filterModels() {
    const query = input.value.trim().toLowerCase();
    let visibleCount = 0;
    rows.forEach(({element, name}) => {
      const matches = name.includes(query);
      element.hidden = !matches;
      if (matches) visibleCount += 1;
    });
    list.hidden = visibleCount === 0;
    list.scrollTop = 0;
    noMatch.hidden = visibleCount !== 0;
    count.textContent = query ? `匹配 ${visibleCount} / ${rows.length}` : `${rows.length} 个模型`;
  }

  input.addEventListener('input', filterModels);
  filterModels();
  search.hidden = false;
})();
