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
      const response = await fetch(url, {signal: request.signal, cache: "no-store"});
      if (!response.ok || response.redirected) throw new Error("Full navigation required");
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const nextForm = page.getElementById("history-filters");
      const nextResults = page.getElementById("history-results");
      if (nextForm?.dataset.member !== form.dataset.member || !nextResults) {
        throw new Error("Account or view changed");
      }
      if (request.signal.aborted) return;
      results.replaceChildren(...nextResults.childNodes);
      form.elements.status.value = nextForm.elements.status.value;
      form.elements.order.value = nextForm.elements.order.value;
      status.textContent = page.getElementById("history-status").textContent;
      results.inert = false;
      results.removeAttribute("aria-busy");
    } catch {
      if (!request.signal.aborted) window.location.replace(url);
    }
  }

  form.addEventListener("change", () => {
    const url = new URL(form.action);
    url.search = new URLSearchParams(new FormData(form));
    history.pushState(null, "", url);
    update(url);
  });
  window.addEventListener("popstate", () => update(new URL(location.href)));
  form.querySelector('button[type="submit"]').remove();
})();
