(() => {
  const root = document.documentElement;
  const systemDark = window.matchMedia("(prefers-color-scheme: dark)");
  const key = "lac-color-theme";
  let preference;
  let buttons = [];

  function themeFromStorage() {
    try {
      const saved = localStorage.getItem(key);
      return saved === "light" || saved === "dark" ? saved : null;
    } catch {
      return null;
    }
  }

  function updateTheme() {
    const mode = preference || (systemDark.matches ? "dark" : "light");
    root.dataset.theme = mode;
    document.querySelector('meta[name="theme-color"]').content = mode === "dark" ? "#121314" : "#F7F8F8";
    for (const button of buttons) {
      button.setAttribute("aria-pressed", String(button.dataset.themeChoice === mode));
    }
  }

  preference = themeFromStorage();
  updateTheme();

  document.addEventListener("DOMContentLoaded", () => {
    const picker = document.querySelector(".theme-picker");
    if (!picker) return;
    buttons = picker.querySelectorAll("button[data-theme-choice]");
    for (const button of buttons) {
      button.addEventListener("click", () => {
        preference = button.dataset.themeChoice;
        try {
          localStorage.setItem(key, preference);
        } catch {
          // Keep the selected theme for this page when browser storage is unavailable.
        }
        updateTheme();
      });
    }
    updateTheme();
    picker.hidden = false;
  });

  systemDark.addEventListener("change", updateTheme);
  window.addEventListener("storage", event => {
    if (event.key !== key && event.key !== null) return;
    preference = themeFromStorage();
    updateTheme();
  });
})();
