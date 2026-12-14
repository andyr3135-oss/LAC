(() => {
  const menu = document.querySelector("#menu-dialog");
  const query = menu.querySelector("#menu-query");
  const results = [...menu.querySelectorAll("[data-menu-result]")];
  const opener = document.querySelector("[data-menu-open]");

  function filterMenu() {
    const term = query.value.trim().toLowerCase();
    for (const item of results) {
      item.hidden = !item.lastElementChild.textContent.toLowerCase().includes(term);
    }
    menu.querySelector("[data-menu-empty]").hidden = results.some(item => !item.hidden);
  }

  if (typeof menu.showModal === "function") {
    const openMenu = () => {
      if (document.querySelector("dialog[open]")) return;
      query.value = "";
      filterMenu();
      menu.showModal();
      query.focus();
    };
    opener.hidden = false;
    opener.addEventListener("click", openMenu);
    document.addEventListener("keydown", event => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k" && !document.querySelector("dialog[open]:not(#menu-dialog)")) {
        event.preventDefault();
        if (menu.open) query.focus();
        else openMenu();
      }
    });
    query.addEventListener("input", filterMenu);
    query.addEventListener("keydown", event => {
      if (event.isComposing) return;
      const first = results.find(item => !item.hidden);
      if (event.key === "ArrowDown") {
        event.preventDefault();
        first?.focus();
      } else if (event.key === "Enter") {
        event.preventDefault();
        first?.click();
      }
    });
  }

  for (const panel of document.querySelectorAll("[data-table-panel]")) {
    const tools = panel.querySelector("[data-table-tools]");
    const input = tools.querySelector("[data-table-query]");
    const filter = tools.querySelector("[data-table-filter]");
    const count = tools.querySelector("[data-table-count]");
    const empty = panel.querySelector("[data-table-empty]");
    const rows = [...panel.querySelectorAll("tbody tr")].map(row => ({
      row, text: [...row.cells].map(cell => cell.textContent.trim()).join(" ").toLowerCase(),
    }));
    if (filter) {
      const states = [...new Set(rows.map(({ row }) => row.dataset.rowState).filter(Boolean))].sort();
      for (const state of states) filter.add(new Option(state, state));
    }

    function applyFilter() {
      const term = input.value.trim().toLowerCase();
      const state = filter?.value;
      let visible = 0;
      for (const { row, text } of rows) {
        row.hidden = !(text.includes(term) && (!state || row.dataset.rowState === state));
        if (!row.hidden) visible += 1;
      }
      count.textContent = `${visible} / ${rows.length}건 표시`;
      empty.hidden = visible > 0;
    }

    const headings = [...panel.querySelectorAll("th[data-sort]")];
    for (const heading of headings) {
      const column = heading.cellIndex;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "table-sort";
      button.textContent = heading.textContent.trim();
      heading.replaceChildren(button);
      button.addEventListener("click", () => {
        const ascending = heading.getAttribute("aria-sort") !== "ascending";
        for (const item of headings) item.removeAttribute("aria-sort");
        heading.setAttribute("aria-sort", ascending ? "ascending" : "descending");
        const comparison = heading.dataset.sort === "number"
          ? (left, right) => Number(left) - Number(right)
          : (left, right) => left.localeCompare(right);
        rows.sort((left, right) => {
          const order = comparison(left.row.cells[column].textContent.trim(), right.row.cells[column].textContent.trim());
          return ascending ? order : -order;
        });
        panel.querySelector("tbody").append(...rows.map(({ row }) => row));
      });
    }

    input.addEventListener("input", applyFilter);
    filter?.addEventListener("change", applyFilter);
    applyFilter();
    tools.hidden = false;
  }

  function enableCommandCopy(container) {
    if (!navigator.clipboard?.writeText) return;
    for (const code of container.querySelectorAll("pre > code")) {
      if (code.parentElement.nextElementSibling?.classList.contains("copy-command")) continue;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "copy-command secondary compact";
      button.textContent = "텍스트 복사";
      const feedback = document.createElement("span");
      feedback.className = "copy-feedback";
      feedback.setAttribute("role", "status");
      code.parentElement.after(button, feedback);
      button.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(code.textContent);
          feedback.textContent = "복사했습니다.";
        } catch {
          feedback.textContent = "클립보드에 접근할 수 없습니다.";
        }
      });
    }
  }

  if (location.pathname === "/guide" || location.pathname === "/manage" || location.pathname === "/audit") {
    enableCommandCopy(document.querySelector("main"));
  }
  function enablePermissionEditors(container) {
    for (const editor of container.querySelectorAll("[data-permission-editor]")) {
      const grid = editor.querySelector("[data-mode-grid]");
      if (!grid.hidden) continue;
      const mode = editor.querySelector('input[name="mode"]');
      const bits = [...grid.querySelectorAll("[data-permission-bit]")];
      const readMode = () => {
        const valid = /^[0-7]{3}$/.test(mode.value);
        bits.forEach((bit, index) => {
          bit.checked = valid && Boolean(Number(mode.value[Math.floor(index / 3)]) & (4 >> (index % 3)));
        });
      };
      mode.addEventListener("input", readMode);
      grid.addEventListener("change", () => {
        const digits = [0, 0, 0];
        bits.forEach((bit, index) => {
          if (bit.checked) digits[Math.floor(index / 3)] += 4 >> (index % 3);
        });
        mode.value = digits.join("");
      });
      readMode();
      grid.hidden = false;
    }
  }

  enablePermissionEditors(document);
  const drawerContent = document.querySelector(".drawer-content");
  new MutationObserver(() => {
    enableCommandCopy(drawerContent);
    enablePermissionEditors(drawerContent);
  }).observe(drawerContent, { childList: true });

  const confirm = document.querySelector("#confirm-dialog");
  if (typeof confirm.showModal !== "function") return;
  let pending;
  let approvedForm;
  document.addEventListener("submit", event => {
    const form = event.target;
    if (event.defaultPrevented || !form.matches("[data-confirm-command]") || form === approvedForm) return;
    event.preventDefault();
    if (confirm.open) return;
    pending = { form, submitter: event.submitter };
    confirm.returnValue = "";
    confirm.querySelector("[data-confirm-command]").textContent = form.dataset.confirmCommand;
    confirm.showModal();
  }, true);
  confirm.addEventListener("close", () => {
    if (confirm.open) return; // Ignore a queued close after the dialog has reopened.
    const request = pending;
    pending = null;
    if (!request?.form.isConnected) return;
    if (confirm.returnValue !== "apply") {
      request.submitter?.focus();
      return;
    }
    approvedForm = request.form;
    try {
      request.form.requestSubmit(request.submitter ?? undefined);
    } finally {
      approvedForm = null;
    }
  });
})();
