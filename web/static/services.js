(() => {
  const workspace = document.querySelector("[data-services]");
  if (!workspace) return;
  const rowsContainer = workspace.querySelector("[data-service-rows]");
  const rows = Array.from(rowsContainer.rows);
  const search = workspace.querySelector("[data-service-search]");
  const filters = [...workspace.querySelectorAll("[data-service-filter]")];
  const inspector = workspace.querySelector("[data-service-inspector]");
  const placeholder = workspace.querySelector("[data-service-placeholder]");
  const menu = workspace.querySelector("[data-service-context]");
  const menuButton = workspace.querySelector("[data-service-menu]");
  const loadLog = workspace.querySelector("[data-service-load-log]");
  const logStatus = workspace.querySelector("[data-service-log-status]");
  const logLines = workspace.querySelector("[data-service-log-lines]");
  const values = [...workspace.querySelectorAll("[data-service-value]")];
  const actions = [...workspace.querySelectorAll("[data-service-action]")];
  const journalLinks = [...workspace.querySelectorAll("[data-service-journal]")];
  const collator = new Intl.Collator(undefined, { sensitivity: "base" });
  let filter = "all";
  let current;
  let journalRequest;
  let bootRequest;
  const bootValue = workspace.querySelector('[data-service-value="boot"]');
  const bootActions = actions.filter(link => ["service-enable", "service-disable"].includes(link.dataset.serviceAction));

  async function loadBoot(row) {
    bootRequest?.abort();
    const request = new AbortController();
    bootRequest = request;
    for (const link of bootActions) link.hidden = true;
    bootValue.textContent = "조회 중";
    bootValue.dataset.state = "loading";
    const url = new URL(workspace.dataset.bootUrl, location.href);
    url.searchParams.set("unit", row.dataset.name);
    let value = "조회 불가";
    try {
      const response = await fetch(url, { signal: request.signal, mode: "same-origin" });
      if (!response.ok) throw new Error(response.status);
      const result = await response.json();
      if (result.state === "ok") value = result.value;
    } catch {
      if (request.signal.aborted) return;
    }
    if (request.signal.aborted || current !== row) return;
    bootValue.textContent = value;
    bootValue.dataset.state = value === "조회 불가" ? "error" : "ok";
    for (const link of bootActions) {
      link.hidden = value !== (link.dataset.serviceAction === "service-enable" ? "disabled" : "enabled");
    }
  }

  function select(row) {
    if (current === row) return;
    if (current) {
      current.classList.remove("row-selected");
      current.querySelector("button").setAttribute("aria-pressed", "false");
    }
    current = row;
    const selection = new URL(location.href);
    if (row) selection.searchParams.set("unit", row.dataset.name);
    else selection.searchParams.delete("unit");
    history.replaceState(null, "", selection);
    journalRequest?.abort();
    bootRequest?.abort();
    logLines.replaceChildren();
    logLines.hidden = true;
    logStatus.hidden = true;
    loadLog.hidden = false;
    loadLog.disabled = false;
    inspector.hidden = !row;
    placeholder.hidden = Boolean(row);
    menuButton.disabled = !row;
    if (!row) return;
    row.classList.add("row-selected");
    row.querySelector("button").setAttribute("aria-pressed", "true");
    for (const element of values) {
      const key = element.dataset.serviceValue;
      if (key === "boot") continue;
      element.textContent = row.dataset[key] || "—";
      if (key === "active") element.dataset.tone = row.dataset.active;
    }
    for (const link of actions) {
      const url = new URL(workspace.dataset.manageUrl, location.href);
      url.searchParams.set("operation", link.dataset.serviceAction);
      url.searchParams.set("unit", row.dataset.name);
      link.href = url.href;
    }
    for (const link of journalLinks) {
      const url = new URL(workspace.dataset.journalUrl, location.href);
      url.searchParams.set("unit", row.dataset.name);
      link.href = url.href;
    }
    loadBoot(row);
  }

  function filterRows() {
    const needle = search.value.trim().toLocaleLowerCase();
    let count = 0;
    for (const row of rows) {
      const match = `${row.dataset.name} ${row.dataset.description}`.toLocaleLowerCase().includes(needle);
      row.hidden = !match || (filter !== "all" && row.dataset.state !== filter);
      if (!row.hidden) count++;
    }
    workspace.querySelector("[data-service-count]").textContent = `${count} / ${rows.length}개 서비스`;
    workspace.querySelector("[data-service-empty]").hidden = count > 0;
    if (current?.hidden) select(undefined);
  }

  search.addEventListener("input", filterRows);
  for (const button of filters) {
    button.addEventListener("click", () => {
      filter = button.dataset.serviceFilter;
      for (const item of filters) item.setAttribute("aria-pressed", String(item === button));
      filterRows();
    });
  }
  for (const button of workspace.querySelectorAll("[data-service-sort]")) {
    button.addEventListener("click", () => {
      const header = button.closest("th");
      const direction = header.getAttribute("aria-sort") === "ascending" ? "descending" : "ascending";
      for (const item of header.parentElement.cells) item.removeAttribute("aria-sort");
      header.setAttribute("aria-sort", direction);
      const key = button.dataset.serviceSort;
      rows.sort((left, right) => {
        const result = collator.compare(left.dataset[key], right.dataset[key]);
        return direction === "ascending" ? result : -result;
      });
      rowsContainer.append(...rows);
    });
  }

  for (const row of rows) {
    const button = row.querySelector("[data-service-select]");
    row.addEventListener("click", () => select(row));
    row.addEventListener("contextmenu", event => {
      event.preventDefault();
      select(row);
      window.consoleContextMenu(menu, button, event);
    });
    button.addEventListener("keydown", event => {
      if (event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) {
        event.preventDefault();
        select(row);
        window.consoleContextMenu(menu, button);
      }
    });
  }
  menuButton.addEventListener("click", () => window.consoleContextMenu(menu, menuButton));
  loadLog.addEventListener("click", async () => {
    const request = new AbortController();
    journalRequest = request;
    loadLog.disabled = true;
    logStatus.textContent = "최근 로그를 불러오는 중입니다.";
    logStatus.hidden = false;
    const url = new URL(workspace.dataset.logUrl, location.href);
    url.searchParams.set("unit", current.dataset.name);
    try {
      const response = await fetch(url, { signal: request.signal, mode: "same-origin" });
      if (!response.ok) throw new Error(response.status);
      const result = await response.json();
      if (request.signal.aborted) return;
      logStatus.textContent = result.message;
      logStatus.hidden = result.state === "ok";
      logLines.hidden = !result.lines.length;
      logLines.replaceChildren(...result.lines.map(line => {
        const item = document.createElement("li");
        item.textContent = line;
        return item;
      }));
      loadLog.hidden = true;
    } catch {
      if (!request.signal.aborted) logStatus.textContent = "최근 로그를 불러올 수 없습니다.";
    } finally {
      if (!request.signal.aborted) loadLog.disabled = false;
    }
  });

  const requested = new URLSearchParams(location.search).get("unit");
  if (!requested && new URLSearchParams(location.search).get("state") === "failed") {
    workspace.querySelector('[data-service-filter="failed"]').click();
  }
  if (requested) select(rows.find(row => row.dataset.name === requested));
})();
