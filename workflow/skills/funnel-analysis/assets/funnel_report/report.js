(() => {
  document.documentElement.classList.add("js");
  const progress = document.getElementById("page-progress-bar");
  const updateProgress = () => {
    const height = document.documentElement.scrollHeight - window.innerHeight;
    const ratio = height > 0 ? Math.min(1, Math.max(0, window.scrollY / height)) : 0;
    if (progress) progress.style.width = `${ratio * 100}%`;
  };
  updateProgress();
  window.addEventListener("scroll", updateProgress, { passive: true });

  const reveals = [...document.querySelectorAll(".reveal")];
  if ("IntersectionObserver" in window) {
    const observer = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          entry.target.classList.add("visible");
          observer.unobserve(entry.target);
        }
      });
    }, { rootMargin: "0px 0px -7% 0px", threshold: 0.06 });
    reveals.forEach((item) => observer.observe(item));
  } else {
    reveals.forEach((item) => item.classList.add("visible"));
  }

  const search = document.getElementById("evidence-search");
  const empty = document.getElementById("ledger-empty");
  const rows = [...document.querySelectorAll("#evidence-table tbody tr")];
  const filters = [...document.querySelectorAll("[data-kind-filter]")];
  let activeKind = "all";
  const applyFilter = () => {
    const query = (search?.value || "").trim().toLowerCase();
    let shown = 0;
    rows.forEach((row) => {
      const kindMatch = activeKind === "all" || row.dataset.kind === activeKind;
      const textMatch = !query || row.textContent.toLowerCase().includes(query);
      const visible = kindMatch && textMatch;
      row.hidden = !visible;
      if (visible) shown += 1;
    });
    if (empty) empty.hidden = shown !== 0;
  };
  search?.addEventListener("input", applyFilter);
  filters.forEach((button) => {
    button.addEventListener("click", () => {
      activeKind = button.dataset.kindFilter || "all";
      filters.forEach((item) => {
        const active = item === button;
        item.classList.toggle("active", active);
        item.setAttribute("aria-pressed", active ? "true" : "false");
      });
      applyFilter();
    });
  });
})();
