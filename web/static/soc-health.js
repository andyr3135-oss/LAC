(() => {
  const indicator = document.querySelector("[data-health-url]");
  if (!indicator) return;
  const label = indicator.querySelector("[data-health-label]");
  let timer;
  let busy = false;

  async function refresh() {
    clearTimeout(timer);
    if (document.hidden || busy) return;
    busy = true;
    const controller = new AbortController();
    const deadline = setTimeout(() => controller.abort(), 5000);
    try {
      const response = await fetch(indicator.dataset.healthUrl, {
        cache: "no-store", signal: controller.signal, credentials: "same-origin",
      });
      if (!response.ok) throw new Error();
      const health = await response.json();
      indicator.dataset.active = health.active === true ? "yes" : "no";
      label.textContent = health.label;
    } catch {
      indicator.dataset.active = "no";
      label.textContent = "상태 확인 불가";
    } finally {
      clearTimeout(deadline);
      busy = false;
      if (!document.hidden) timer = setTimeout(refresh, 15000);
    }
  }
  document.addEventListener("visibilitychange", refresh);
  refresh();
})();
