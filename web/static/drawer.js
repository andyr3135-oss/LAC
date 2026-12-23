(() => {
  const drawer = document.querySelector("#work-drawer");
  if (typeof drawer?.showModal !== "function") return;

  const errors = {
    401: "로그인 세션이 만료되었습니다. 화면을 새로고침해 로그인하세요.",
    400: "요청이 유효하지 않습니다. 화면을 새로고침하고 다시 확인하세요.",
    403: "이 작업을 수행할 권한이 없거나 실제 적용이 비활성화되어 있습니다.",
    404: "요청한 작업을 찾을 수 없습니다.",
    503: "서버에서 작업을 처리할 수 없습니다.",
  };
  const title = drawer.querySelector("#drawer-title");
  const scroller = drawer.querySelector(".drawer-scroll");
  const status = drawer.querySelector(".drawer-status");
  const content = drawer.querySelector(".drawer-content");
  let active;
  let posting = false;
  let refreshOnClose = false;

  for (const section of document.querySelectorAll("[data-drawer-section], [data-drawer-url]")) {
    section.querySelector(":scope > summary").setAttribute("aria-haspopup", "dialog");
    if (section.hasAttribute("data-drawer-section")) section.open = false;
  }

  function showStatus(message) {
    status.textContent = message;
    status.hidden = !message;
  }

  // Approval and post-change checks can take several seconds; show what is being awaited.
  function showWaiting() {
    const started = Date.now();
    status.textContent = "관리자 승인과 실행 결과 확인을 기다리는 중입니다. 인증 창이나 PLAC를 실행한 터미널을 확인하세요. ";
    const elapsed = document.createElement("span");
    elapsed.className = "drawer-elapsed";
    elapsed.setAttribute("aria-hidden", "true");
    status.append(elapsed);
    status.hidden = false;
    const tick = () => { elapsed.textContent = `${Math.floor((Date.now() - started) / 1000)}초 경과`; };
    tick();
    return window.setInterval(tick, 1000);
  }

  function setContent(label, element) {
    title.textContent = label;
    content.replaceChildren(...(element ? [element] : []));
    scroller.scrollTop = 0;
    title.focus();
  }

  function open(trigger, label) {
    if (drawer.open) return;
    active = { trigger, waiting: false };
    showStatus("");
    content.inert = false;
    content.removeAttribute("aria-busy");
    setContent(label);
    drawer.showModal();
    title.focus();
  }

  function refreshIfClosed() {
    if (!drawer.open && !posting && refreshOnClose) {
      refreshOnClose = false;
      window.location.replace(window.location.href);
    }
  }

  async function load(url, body = null, applying = false) {
    const request = active;
    if (request.waiting) return;
    if (body && posting) {
      showStatus("이전 요청을 처리하고 있습니다.");
      return;
    }

    request.waiting = true;
    if (body) posting = true;
    content.setAttribute("aria-busy", "true");
    content.inert = true;
    let waiting;
    if (applying) waiting = showWaiting();
    else showStatus(body ? "요청을 처리하는 중입니다." : "내용을 불러오는 중입니다.");
    const controller = body ? null : new AbortController();
    const timeout = controller && window.setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch(url, {
        method: body ? "POST" : "GET",
        headers: { "X-LAC-Drawer": "1" },
        mode: "same-origin",
        signal: controller?.signal,
        body,
      });
      if (applying || (body && response.ok && response.redirected)) refreshOnClose = true;
      if (active !== request || !drawer.open) return;

      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      if (active !== request || !drawer.open) return;
      const fragment = page.querySelector("[data-drawer-response]");
      if (!fragment) {
        const message = document.createElement("p");
        message.className = "notice error";
        message.setAttribute("role", "alert");
        message.textContent = errors[response.status] || `요청을 완료할 수 없습니다. (HTTP ${response.status})`;
        setContent(title.textContent, message);
      } else {
        setContent(fragment.dataset.title, fragment);
      }
      showStatus("");
    } catch (error) {
      if (applying) refreshOnClose = true;
      if (active !== request || !drawer.open) return;
      if (applying) {
        const link = document.createElement("a");
        link.href = "/audit";
        link.textContent = "감사 기록 열기";
        setContent(title.textContent, link);
        showStatus("응답을 받지 못했습니다. 감사 기록과 시스템 상태에서 적용 결과를 확인하세요.");
      } else {
        showStatus(error.name === "AbortError" ? "조회 시간이 초과되었습니다. 다시 시도하세요."
          : !navigator.onLine ? "연결이 끊겼습니다. 연결을 복구한 뒤 다시 시도하세요."
          : "응답을 받지 못했습니다. 잠시 후 다시 시도하세요.");
      }
    } finally {
      if (timeout) window.clearTimeout(timeout);
      if (waiting) window.clearInterval(waiting);
      request.waiting = false;
      if (body) posting = false;
      if (active === request && drawer.open) {
        content.removeAttribute("aria-busy");
        content.inert = false;
      }
      refreshIfClosed();
    }
  }

  document.addEventListener("click", event => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;

    const summary = event.target.closest("summary");
    const section = summary?.parentElement;
    const link = event.target.closest("a[data-drawer-link]");
    if (link && link.origin === window.location.origin) {
      event.preventDefault();
      open(link, link.textContent.trim());
      load(link.href);
    } else if (section?.matches("[data-drawer-url], [data-drawer-section]")) {
      event.preventDefault();
      const label = (summary.querySelector("[data-drawer-label]") || summary).textContent.trim();
      open(summary, label);
      if (section.dataset.drawerUrl) {
        load(section.dataset.drawerUrl);
      } else {
        const details = section.querySelector(":scope > .disclosure-content").cloneNode(true);
        setContent(label, details);
      }
    }
  });

  document.addEventListener("submit", event => {
    const form = event.target;
    const picking = form.matches("[data-drawer-picker]");
    const submitting = content.contains(form) && form.method === "post";
    if (event.defaultPrevented || !(picking || submitting)) return;
    const url = new URL(form.action);
    if (url.origin !== window.location.origin) return;

    event.preventDefault();
    const values = new URLSearchParams(new FormData(form, event.submitter));
    if (picking) {
      url.search = values.toString();
      open(event.submitter || form.querySelector("select"), "시스템 설정");
      load(url);
    } else {
      load(url, values, form.hasAttribute("data-drawer-apply"));
    }
  });

  drawer.addEventListener("click", event => {
    if (event.target === drawer && event.clientX < drawer.getBoundingClientRect().left) drawer.close();
  });
  drawer.addEventListener("close", () => {
    if (drawer.open) return;
    active?.trigger.focus({ preventScroll: true });
    refreshIfClosed();
  });
})();
