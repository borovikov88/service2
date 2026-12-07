(() => {
  document.querySelector("[data-print]")?.addEventListener("click", () => window.print());
  const form = document.querySelector("[data-agreement-form]");
  if (form) {
    const input = form.querySelector("#counterparty-search");
    const id = form.elements.counterparty;
    const matches = form.querySelector("[data-counterparty-matches]");
    const selected = form.querySelector("[data-counterparty-selected]");
    const address = form.elements.object_address;
    let timer, request, addressRequest;
    const loadAddresses = async (customer) => {
      addressRequest?.abort();
      const controller = new AbortController();
      addressRequest = controller;
      const url = new URL(input.dataset.url, location.href);
      url.searchParams.set("counterparty", customer);
      address.replaceChildren(new Option("Проверяю адреса…", ""));
      try {
        const response = await fetch(url, {signal: controller.signal});
        if (!response.ok || response.redirected) throw Error();
        const {addresses} = await response.json();
        if (controller.signal.aborted) return;
        address.replaceChildren(new Option(addresses.length ? "Выберите адрес" : "В карточке нет адреса бассейна", ""));
        for (const value of addresses) address.add(new Option(value, value));
        if (addresses.length === 1) address.value = addresses[0];
      } catch (error) {
        if (error.name !== "AbortError") address.replaceChildren(new Option("Не удалось загрузить адреса", ""));
      }
    };
    input.addEventListener("input", () => {
      id.value = "";
      addressRequest?.abort();
      address.replaceChildren(new Option("Выберите контрагента", ""));
      selected.textContent = "Выберите контрагента из списка.";
      matches.replaceChildren();
      clearTimeout(timer);
      request?.abort();
      const q = input.value.trim();
      if (q.length < 2) return;
      timer = setTimeout(async () => {
        request = new AbortController();
        const url = new URL(input.dataset.url, location.href);
        url.searchParams.set("q", q);
        try {
          const response = await fetch(url, {signal: request.signal});
          if (!response.ok || response.redirected) throw Error();
          const {items} = await response.json();
          if (!items.length) matches.textContent = "Совпадений нет.";
          for (const item of items) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "list-group-item list-group-item-action";
            button.textContent = item.name + (item.inn ? " · ИНН " + item.inn : "");
            button.addEventListener("click", () => {
              id.value = item.id;
              input.value = item.name;
              selected.textContent = "Выбран: " + item.name;
              matches.replaceChildren();
              loadAddresses(item.id);
            });
            matches.append(button);
          }
        } catch (error) {
          if (error.name !== "AbortError") matches.textContent = "Не удалось загрузить список.";
        }
      }, 300);
    });
    form.querySelector("[data-all-months]").addEventListener("click", () => {
      for (const checkbox of form.querySelectorAll('input[name="months"]')) checkbox.checked = true;
    });
    const toggle = () => { form.querySelector("[data-manual-boundaries]").hidden = form.elements.grouping.value !== "manual"; };
    form.elements.grouping.addEventListener("change", toggle);
    toggle();
  }
  const search = document.querySelector("[data-agreement-search]");
  if (search) {
    let timer, request;
    const input = search.querySelector('input[type="search"]');
    search.addEventListener("submit", (event) => event.preventDefault());
    input.addEventListener("input", () => {
      clearTimeout(timer);
      request?.abort();
      timer = setTimeout(async () => {
        request = new AbortController();
        const url = new URL(location.href);
        url.searchParams.delete("page");
        const q = input.value.trim();
        if (q) url.searchParams.set("q", q);
        else url.searchParams.delete("q");
        try {
          const response = await fetch(url, {signal: request.signal});
          if (!response.ok || response.redirected) return;
          const html = await response.text();
          const list = new DOMParser().parseFromString(html, "text/html").querySelector("#agreement-list");
          if (list) {
            document.querySelector("#agreement-list").replaceWith(list);
            history.replaceState(null, "", url);
          }
        } catch { /* Leave the last successful list visible. */ }
      }, 300);
    });
  }
})();
