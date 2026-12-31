// Addresses offered under a Location box as it is typed. An input with data-suggest (the address to ask) gets a list;
// picking one fills the box and two hidden fields, <name>_point and <name>_point_for, so its map point is saved.
(() => {
  "use strict";
  const PAUSE = 350;
  const MIN_CHARS = 4;
  let lists = 0;

  const hidden = (input, name) => {
    let field = input.form.querySelector(`input[name="${name}"]`);
    if (!field) {
      field = Object.assign(document.createElement("input"), { type: "hidden", name });
      input.form.append(field);
    }
    return field;
  };

  document.querySelectorAll("input[data-suggest]").forEach((input) => {
    const list = document.createElement("ul");
    list.id = `suggestions-${(lists += 1)}`;
    list.className = "suggestions";
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", "Suggested addresses");
    list.hidden = true;
    // Right under the box. Inside a label the options would become part of the box's name, so it is named first.
    const label = input.closest("label");
    if (label && !input.hasAttribute("aria-label")) input.setAttribute("aria-label", label.firstChild.textContent.trim());
    input.after(list);
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-controls", list.id);
    input.setAttribute("aria-expanded", "false");

    let timer;
    let asked = 0;
    let active = -1;
    const items = () => [...list.children];
    const close = () => {
      asked += 1;                       // an answer still on its way is no longer wanted
      clearTimeout(timer);
      list.hidden = true;
      active = -1;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
    };
    const highlight = (index) => {
      active = (index + items().length) % items().length;
      items().forEach((item, i) => item.setAttribute("aria-selected", String(i === active)));
      input.setAttribute("aria-activedescendant", items()[active].id);
    };
    const pick = (item) => {
      input.value = item.textContent;
      hidden(input, `${input.name}_point`).value = item.dataset.point;
      hidden(input, `${input.name}_point_for`).value = item.textContent;
      close();
      input.dispatchEvent(new Event("change", { bubbles: true }));
    };
    const show = (suggestions) => {
      list.replaceChildren(...suggestions.map((found, i) => {
        const item = document.createElement("li");
        item.id = `${list.id}-${i}`;
        item.setAttribute("role", "option");
        item.setAttribute("aria-selected", "false");
        item.dataset.point = found.point;
        item.textContent = found.label;
        item.addEventListener("mousedown", (event) => event.preventDefault());   // the box keeps the focus
        item.addEventListener("click", () => pick(item));
        return item;
      }));
      list.hidden = !suggestions.length;
      active = -1;
      input.setAttribute("aria-expanded", String(!list.hidden));
    };

    input.addEventListener("input", () => {
      close();
      const text = input.value.trim();
      if (text.length < MIN_CHARS) return;
      const ticket = asked;
      timer = setTimeout(async () => {
        try {
          const reply = await fetch(`${input.dataset.suggest}?${new URLSearchParams({ q: text })}`);
          if (!reply.ok) return;
          const data = await reply.json();
          if (ticket === asked && document.activeElement === input) show(data.suggestions);
        } catch {
          // No suggestions: the typed text is saved as it is.
        }
      }, PAUSE);
    });
    input.addEventListener("keydown", (event) => {
      if (list.hidden) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") highlight(active + (event.key === "ArrowDown" ? 1 : -1));
      else if (event.key === "Enter" && active >= 0) pick(items()[active]);
      else if (event.key === "Escape") close();
      else return;
      event.preventDefault();
    });
    input.addEventListener("blur", close);
  });
})();
