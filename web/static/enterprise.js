(() => {
  const shell = document.querySelector(".console-shell");
  const toggle = shell.querySelector("[data-rail-toggle]");
  const narrow = matchMedia("(max-width: 1079px)");
  const storageKey = "lac-sidebar-collapsed";
  let collapsed = false;
  try { collapsed = localStorage.getItem(storageKey) === "true"; } catch {}
  let mobileOpen = false;

  function updateRail() {
    shell.classList.toggle("rail-collapsed", !narrow.matches && collapsed);
    shell.classList.toggle("rail-open", narrow.matches && mobileOpen);
    toggle.setAttribute("aria-expanded", String(narrow.matches ? mobileOpen : !collapsed));
  }
  toggle.addEventListener("click", () => {
    if (narrow.matches) {
      mobileOpen = !mobileOpen;
    } else {
      collapsed = !collapsed;
      try { localStorage.setItem(storageKey, String(collapsed)); } catch {}
    }
    updateRail();
  });
  narrow.addEventListener("change", updateRail);
  updateRail();

  const outline = document.querySelector("[data-workspace-sections]");
  const headings = Array.from(document.querySelectorAll("#main h2")).filter(heading =>
    heading.getClientRects().length && !heading.classList.contains("visually-hidden") &&
    !heading.closest("dialog, details, [hidden]")
  );
  if (outline && headings.length >= 3) {
    headings.forEach((heading, index) => {
      if (!heading.id) heading.id = `workspace-section-${index + 1}`;
      heading.tabIndex = -1;
      const link = document.createElement("a");
      link.href = "#" + encodeURIComponent(heading.id);
      link.textContent = heading.textContent.trim();
      outline.append(link);
    });
    outline.hidden = false;
    const links = Array.from(outline.children);
    function markSection() {
      const target = headings.findIndex(heading => "#" + encodeURIComponent(heading.id) === location.hash);
      const index = target >= 0 ? target : headings.findLastIndex(heading => heading.getBoundingClientRect().top <= 48);
      links.forEach((link, position) => {
        if (position === Math.max(0, index)) link.setAttribute("aria-current", "location");
        else link.removeAttribute("aria-current");
      });
    }
    markSection();
    window.addEventListener("hashchange", markSection);
    window.addEventListener("scroll", markSection, { passive: true });
  }

  window.consoleContextMenu = (dialog, trigger, event) => {
    const anchor = trigger.getBoundingClientRect();
    const x = event?.clientX || anchor.left;
    const y = event?.clientY || anchor.bottom;
    dialog.showModal();
    const rect = dialog.getBoundingClientRect();
    dialog.style.left = `${Math.max(8, Math.min(x, innerWidth - rect.width - 8))}px`;
    dialog.style.top = `${Math.max(8, Math.min(y, innerHeight - rect.height - 8))}px`;
    dialog.addEventListener("close", () => {
      if (!document.querySelector("dialog[open]")) trigger.focus({ preventScroll: true });
    }, { once: true });
  };

  for (const menu of document.querySelectorAll(".context-panel")) {
    menu.addEventListener("click", event => {
      if (event.target === menu || event.target.closest("a, button")) menu.close();
    });
  }
})();

/* The side menu scrolls without a bar: mark it while there is more below. */
(() => {
  const list = document.querySelector(".rail-nav");
  if (!list) return;
  const mark = () => list.classList.toggle("more", list.scrollTop + list.clientHeight < list.scrollHeight - 4);
  list.addEventListener("scroll", mark, { passive: true });
  new ResizeObserver(mark).observe(list);
  mark();
})();
