(() => {
  const form = document.getElementById("history-filters");
  const results = document.getElementById("history-results");
  const status = document.getElementById("history-status");
  let pending;

  async function update(url) {
    pending?.abort();
    const request = new AbortController();
    pending = request;
    results.inert = true;
    results.setAttribute("aria-busy", "true");
    status.textContent = "更新中…";
    try {
      const response = await fetch(url, {signal: request.signal, cache: "no-store", headers: {"X-History-Fragment": "1"}});
      if (!response.ok || response.redirected) throw new Error("Full navigation required");
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const nextResults = page.getElementById("history-results");
      if (nextResults?.dataset.member !== form.dataset.member) {
        throw new Error("Account or view changed");
      }
      if (request.signal.aborted) return;
      results.replaceChildren(...nextResults.childNodes);
      form.elements.status.value = nextResults.dataset.status;
      form.elements.order.value = nextResults.dataset.order;
      status.textContent = page.getElementById("history-status").textContent;
      results.inert = false;
      results.removeAttribute("aria-busy");
    } catch {
      if (!request.signal.aborted) window.location.replace(url);
    }
  }

  function applySelection() {
    const url = new URL(form.action);
    url.search = new URLSearchParams(new FormData(form));
    history.pushState(null, "", url);
    update(url);
  }

  form.addEventListener("change", applySelection);
  window.addEventListener("popstate", () => update(new URL(location.href)));
  form.querySelector('button[type="submit"]').remove();

  // A visitor can select a filter while the deferred script is downloading.
  const changed = Array.from(form.querySelectorAll("select")).some(select => {
    const initial = Array.from(select.options).find(option => option.defaultSelected) || select.options[0];
    return select.value !== initial.value;
  });
  if (changed) applySelection();
})();
