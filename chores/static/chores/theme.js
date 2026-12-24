(() => {
  const key = "otetsudai.theme";
  const colors = {light: "#254b3a", dark: "#202923", black: "#000000"};
  const system = window.matchMedia("(prefers-color-scheme: dark)");
  let preference;

  function apply() {
    const theme = preference || (system.matches ? "dark" : "light");
    document.documentElement.dataset.theme = theme;
    document.querySelector('meta[name="theme-color"]').content = colors[theme];
    const picker = document.getElementById("theme-picker");
    if (picker) picker.value = theme;
  }

  function restore() {
    try {
      const stored = localStorage.getItem(key);
      preference = Object.hasOwn(colors, stored) ? stored : null;
    } catch {
      // Keep the current choice if browser storage is unavailable.
    }
    apply();
  }

  restore();
  system.addEventListener("change", apply);
  window.addEventListener("storage", event => {
    if (event.key === key || event.key === null) restore();
  });
  window.addEventListener("pageshow", restore);
  document.addEventListener("DOMContentLoaded", () => {
    const picker = document.getElementById("theme-picker");
    apply();
    picker.addEventListener("change", () => {
      preference = picker.value;
      apply();
      try {
        localStorage.setItem(key, preference);
      } catch {
        // The selected palette still works for the current page.
      }
    });
    picker.closest("label").hidden = false;
  });
})();
