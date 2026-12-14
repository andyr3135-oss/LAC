(() => {
  const workspace = document.querySelector("[data-files]");
  const tree = workspace.querySelector("[data-folder-tree]");
  const treeIcon = workspace.querySelector("[data-folder-icons]");
  const table = workspace.querySelector("[data-file-table]");
  const rows = Array.from(workspace.querySelectorAll("[data-file-item]"));
  const all = workspace.querySelector("[data-file-select-all]");
  const zip = workspace.querySelector("[data-file-zip]");
  const output = workspace.querySelector("[data-selection-count]");
  const inspector = workspace.querySelector("[data-file-inspector]");
  const placeholder = workspace.querySelector("[data-file-placeholder]");
  const menu = workspace.querySelector("[data-file-context]");
  const controls = [...workspace.querySelectorAll("[data-file-view]")];
  let contextRow;

  const check = row => row.querySelector("[data-file-check]");
  const activePath = workspace.dataset.path;

  function updateSelection() {
    const selected = rows.filter(row => check(row).checked);
    for (const row of rows) row.classList.toggle("row-selected", check(row).checked);
    if (all) {
      all.checked = rows.length > 0 && rows.length === selected.length;
      all.indeterminate = selected.length > 0 && !all.checked;
    }
    const included = selected.filter(row => check(row).name === "file");
    if (zip) zip.disabled = !included.length || included.length > 20;
    for (const tool of workspace.querySelectorAll("[data-file-tools]")) {
      tool.disabled = !included.length || included.length !== selected.length || included.length > 20;
    }
    output.textContent = selected.length ? `${selected.length}개 선택` : `${rows.length}개 항목`;
    const single = selected.length === 1 ? selected[0] : null;
    inspector.hidden = !single;
    placeholder.hidden = Boolean(single);
    placeholder.textContent = selected.length > 1 ? `${selected.length}개 항목을 선택했습니다.` : "파일이나 폴더를 선택하세요.";
    if (!single) return;
    const data = single.dataset;
    const details = {
      ...data,
      path: `~/${data.path}`,
      modified: single.querySelector("[data-file-time]").textContent,
      size: data.size === "" ? "—" : `${Number(data.size).toLocaleString()} B`,
      ownership: `${data.owner} / ${data.group}`,
    };
    for (const field of inspector.querySelectorAll("[data-file-value]")) field.textContent = details[field.dataset.fileValue];
    const icon = single.querySelector(".file-glyph").cloneNode(true);
    inspector.querySelector("[data-file-detail-icon]").replaceChildren(icon);
    const limitation = inspector.querySelector("[data-file-limitation]");
    limitation.hidden = Boolean(data.rename);
    limitation.textContent = data.permissions ? "이름 변경과 삭제는 현재 계정만 쓸 수 있는 폴더에서 지원됩니다." : "선택한 항목은 읽기 정보만 제공합니다.";
    setActions(inspector, data);
  }

  function setActions(container, data) {
    for (const link of container.querySelectorAll("[data-file-action]")) {
      const action = link.dataset.fileAction;
      link.hidden = !data[action];
      if (!data[action]) {
        link.removeAttribute("href");
        continue;
      }
      const url = new URL(data[action], location.href);
      if (action === "permissions") url.searchParams.set("mode", data.octal.slice(-3));
      if (action === "rename") url.searchParams.set("new_name", data.name);
      link.href = url.href;
    }
  }

  function selectSingle(row) {
    for (const item of rows) check(item).checked = item === row;
    updateSelection();
  }

  function openContext(row, trigger, event) {
    contextRow = row;
    setActions(menu, row.dataset);
    window.consoleContextMenu(menu, trigger, event);
  }

  for (const row of rows) {
    const button = row.querySelector("[data-file-menu]");
    row.addEventListener("click", event => {
      if (!event.target.closest("a, button, input")) selectSingle(row);
    });
    check(row).addEventListener("change", updateSelection);
    row.querySelector("[data-file-select]")?.addEventListener("click", () => selectSingle(row));
    button.addEventListener("click", () => openContext(row, button));
    row.addEventListener("contextmenu", event => {
      event.preventDefault();
      openContext(row, button, event);
    });
    row.addEventListener("keydown", event => {
      if (event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) {
        event.preventDefault();
        openContext(row, event.target);
      }
    });
  }
  all?.addEventListener("change", () => {
    for (const row of rows) check(row).checked = all.checked;
    updateSelection();
  });
  menu.querySelector("[data-file-context-select]").addEventListener("click", () => {
    const input = check(contextRow);
    input.checked = !input.checked;
    updateSelection();
  });

  function setView(view) {
    if (table) table.dataset.view = view;
    for (const control of controls) control.setAttribute("aria-pressed", String(control.dataset.fileView === view));
  }
  const storageKey = "lac-file-view";
  try { setView(localStorage.getItem(storageKey) === "grid" ? "grid" : "list"); } catch {}
  for (const control of controls) {
    control.addEventListener("click", () => {
      setView(control.dataset.fileView);
      try { localStorage.setItem(storageKey, control.dataset.fileView); } catch {}
    });
  }
  if (!table) controls.forEach(control => { control.disabled = true; });

  const create = document.querySelector("[data-create-dialog]");
  document.querySelector("[data-open-create]")?.addEventListener("click", () => create.showModal());

  function directoryLink(path) {
    const url = new URL(workspace.dataset.filesUrl, location.href);
    url.searchParams.set("path", path);
    return url.href;
  }

  function folderLink(name, path) {
    const link = document.createElement("a");
    link.href = directoryLink(path);
    link.title = name;
    link.append(treeIcon.content.cloneNode(true), document.createTextNode(name));
    if (path === activePath) link.setAttribute("aria-current", "location");
    return link;
  }

  async function loadFolders(container, path) {
    if (container.dataset.loading === "true" || container.dataset.loaded === "true") return;
    container.dataset.loading = "true";
    container.setAttribute("aria-busy", "true");
    const status = document.createElement("p");
    status.className = "tree-message";
    status.setAttribute("role", "status");
    status.textContent = "폴더를 불러오는 중입니다.";
    container.replaceChildren(status);
    const url = new URL(workspace.dataset.treeUrl, location.href);
    url.searchParams.set("path", path);
    try {
      const response = await fetch(url, { mode: "same-origin" });
      if (!response.ok) throw new Error(response.status);
      const { folders } = await response.json();
      const list = document.createElement("ul");
      for (const [name, child] of folders) {
        const item = document.createElement("li");
        const header = document.createElement("div");
        const children = document.createElement("div");
        const toggle = document.createElement("button");
        header.className = "folder-node";
        toggle.type = "button";
        toggle.textContent = "›";
        toggle.setAttribute("aria-label", `${name} 하위 폴더`);
        toggle.setAttribute("aria-expanded", "false");
        children.hidden = true;
        async function expand() {
          children.hidden = false;
          toggle.setAttribute("aria-expanded", "true");
          await loadFolders(children, child);
        }
        toggle.addEventListener("click", () => {
          if (children.hidden) expand();
          else {
            children.hidden = true;
            toggle.setAttribute("aria-expanded", "false");
          }
        });
        header.append(toggle, folderLink(name, child));
        item.append(header, children);
        list.append(item);
        if (activePath === child || activePath.startsWith(`${child}/`)) expand();
      }
      if (folders.length) container.replaceChildren(list);
      else status.textContent = "하위 폴더 없음";
      container.dataset.loaded = "true";
    } catch {
      status.textContent = "폴더를 불러오지 못했습니다.";
      const retry = document.createElement("button");
      retry.type = "button";
      retry.className = "quiet-button";
      retry.textContent = "다시 시도";
      retry.addEventListener("click", () => loadFolders(container, path));
      container.append(retry);
    } finally {
      delete container.dataset.loading;
      container.removeAttribute("aria-busy");
    }
  }

  if (!activePath) tree.firstElementChild.setAttribute("aria-current", "location");
  const rootChildren = document.createElement("div");
  tree.append(rootChildren);
  loadFolders(rootChildren, "");
  window.addEventListener("pageshow", () => requestAnimationFrame(updateSelection));
  updateSelection();
})();
