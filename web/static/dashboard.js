(() => {
  const directory = document.querySelector(".module-directory");
  const grid = directory.querySelector(".module-grid");
  const original = Array.from(grid.children);
  const cardsById = new Map(original.map(card => [card.dataset.module, card]));
  const storageKey = "lac-dashboard-order-v1";
  const edit = directory.querySelector("[data-edit]");
  const status = directory.querySelector("[data-order-status]");
  let dragged = null;

  function arrange(cards) {
    grid.append(...cards);
  }

  try {
    const stored = JSON.parse(localStorage.getItem(storageKey));
    if (Array.isArray(stored)) {
      const saved = [...new Set(stored)].map(id => cardsById.get(id)).filter(Boolean);
      arrange([...new Set([...saved, ...original])]);
    }
  } catch {
    // Keep the built-in order when browser storage is unavailable.
  }

  function save() {
    try {
      localStorage.setItem(storageKey, JSON.stringify(Array.from(grid.children, card => card.dataset.module)));
    } catch {
      // Reordering still works for the current page.
    }
  }

  function reorder(card, target) {
    const cards = Array.from(grid.children);
    const from = cards.indexOf(card);
    const to = cards.indexOf(target);
    if (from === to) return;
    [cards[from], cards[to]] = [cards[to], cards[from]];
    arrange(cards);
    save();
    status.textContent = `${card.querySelector("h3 a").textContent.trim()} 카드 순서를 변경했습니다.`;
  }

  for (const button of directory.querySelectorAll("[data-filter]")) {
    button.addEventListener("click", () => {
      const filter = button.dataset.filter;
      for (const item of directory.querySelectorAll("[data-filter]")) {
        item.setAttribute("aria-pressed", String(item === button));
      }
      for (const card of original) {
        card.hidden = filter !== "all" && card.dataset.category !== filter;
      }
    });
  }

  grid.addEventListener("click", event => {
    const button = event.target.closest("[data-move]");
    if (!button) return;
    const card = button.closest(".module-card");
    const visible = Array.from(grid.children).filter(item => !item.hidden);
    const target = visible[visible.indexOf(card) + Number(button.dataset.move)];
    if (target) {
      reorder(card, target);
      button.focus();
    }
  });

  grid.addEventListener("dragstart", event => {
    if (!event.target.matches(".module-card") || !event.target.draggable) return;
    dragged = event.target;
    dragged.classList.add("dragging");
    event.dataTransfer.setData("text/plain", dragged.dataset.module);
    event.dataTransfer.effectAllowed = "move";
  });

  grid.addEventListener("dragover", event => {
    if (dragged && event.target.closest(".module-card")) {
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
    }
  });

  function finishDrag() {
    if (dragged) dragged.classList.remove("dragging");
    dragged = null;
  }

  grid.addEventListener("drop", event => {
    const target = event.target.closest(".module-card");
    if (!dragged || !target) return;
    event.preventDefault();
    reorder(dragged, target);
    finishDrag();
  });
  grid.addEventListener("dragend", finishDrag);

  directory.querySelector("[data-reset]").addEventListener("click", () => {
    arrange(original);
    save();
    status.textContent = "카드 순서를 초기화했습니다.";
  });

  edit.addEventListener("click", () => {
    const editing = edit.getAttribute("aria-pressed") === "false";
    edit.setAttribute("aria-pressed", String(editing));
    edit.textContent = editing ? "편집 완료" : "순서 편집";
    for (const control of directory.querySelectorAll("[data-reset], .order-help, .move-buttons")) {
      control.hidden = !editing;
    }
    for (const card of original) card.draggable = editing;
  });

  directory.querySelector(".category-bar").hidden = false;
  directory.querySelector(".order-controls").hidden = false;
})();
