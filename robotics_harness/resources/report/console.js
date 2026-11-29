"use strict";

const groups = new Map();
const normalized = text => text.replace(/\s+/g, " ").trim().toLocaleLowerCase();
for (const controls of document.querySelectorAll("[data-controls]")) {
  const name = controls.dataset.controls;
  const records = Array.from(document.querySelectorAll(`[data-record="${name}"]`));
  const search = controls.querySelector("input");
  const filter = controls.querySelector("select");
  const message = controls.querySelector(".matches");
  const empty = document.querySelector(`[data-no-match="${name}"]`);
  const searchable = records.map(record => normalized(record.textContent));
  const apply = () => {
    const phrase = normalized(search.value);
    const category = filter.value;
    let matches = 0;
    for (const [index, record] of records.entries()) {
      const matchesCategory = !category || record.dataset.filter === category;
      record.hidden = !matchesCategory || !searchable[index].includes(phrase);
      if (!record.hidden) matches += 1;
    }
    message.textContent = `${matches} of ${records.length}`;
    empty.hidden = matches > 0;
  };
  search.addEventListener("input", apply);
  filter.addEventListener("change", apply);
  groups.set(name, () => {
    search.value = "";
    filter.value = "";
    apply();
  });
  controls.hidden = false;
  apply();
}

function reveal(target) {
  const record = target?.closest("[data-record]");
  if (record?.hidden) {
    groups.get(record.dataset.record)?.();
    record.scrollIntoView({block: "nearest"});
  }
}

function navigate() {
  const target = document.getElementById(window.location.hash.slice(1));
  reveal(target);
  const section = target?.closest(".section")?.id || "overview";
  for (const link of document.querySelectorAll("nav a")) {
    if (link.hash === `#${section}`) link.setAttribute("aria-current", "location");
    else link.removeAttribute("aria-current");
  }
}
document.addEventListener("click", event => {
  const link = event.target.closest("a[href^='#']");
  if (link) reveal(document.getElementById(link.hash.slice(1)));
});
window.addEventListener("hashchange", navigate);
navigate();
