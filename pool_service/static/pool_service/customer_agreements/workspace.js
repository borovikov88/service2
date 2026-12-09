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
    const stale = document.querySelector("[data-preview-stale]");
    const previewActions = document.querySelector("[data-preview-actions]");
    const markStale = () => {
      if (!previewActions || !stale) return;
      for (const button of previewActions.querySelectorAll("button")) button.disabled = true;
      stale.hidden = false;
    };
    form.addEventListener("change", markStale);
    form.addEventListener("input", markStale);
    const purpose = form.elements.purpose;
    const template = form.elements.template;
    const categories = JSON.parse(document.getElementById("agreement-template-purposes").textContent);
    let defaults = JSON.parse(document.getElementById("agreement-customer-defaults").textContent);
    const options = Array.from(template.options, option => ({id: option.value, label: option.text}));
    const annual = options.find(option => option.id === "pool-maintenance-annual-v3");
    function refreshFields() {
      const maintenance = purpose.value === "maintenance";
      const chosen = template.value === "auto" ? defaults[purpose.value] || (maintenance && annual.id) : template.value;
      const periodic = ["months", "year", "monthly", "grouping", "object_address"];
      const single = ["from_date", "to_date", "description", "price"];
      for (const wrapper of form.querySelectorAll("[data-field]")) {
        const name = wrapper.dataset.field;
        const visible = (!periodic.includes(name) || maintenance) && (!single.includes(name) || !maintenance)
          && (name !== "split_before" || (maintenance && form.elements.grouping.value === "manual"))
          && (name !== "first_date" || (maintenance && chosen && chosen !== annual.id))
          && (name !== "extra_details" || chosen !== annual.id);
        wrapper.hidden = !visible;
        for (const field of wrapper.querySelectorAll("input, select, textarea")) field.disabled = !visible;
      }
    }
    function refreshTemplates(selection) {
      const fallback = defaults[purpose.value] || (purpose.value === "maintenance" && annual.id);
      const effective = options.find(option => option.id === fallback);
      template.replaceChildren(new Option(effective ? "По умолчанию: " + effective.label : "По умолчанию: не задан", "auto"));
      for (const option of options) {
        if (categories[option.id] === purpose.value) template.add(new Option(option.label, option.id));
      }
      template.value = Array.from(template.options).some(option => option.value === selection) ? selection : "auto";
      refreshFields();
    }
    purpose.addEventListener("change", () => refreshTemplates("auto"));
    template.addEventListener("change", refreshFields);
    form.elements.grouping.addEventListener("change", refreshFields);
    refreshTemplates(template.value);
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
        const result = await response.json();
        const addresses = result.addresses;
        if (controller.signal.aborted) return;
        defaults = result.defaults;
        if (!form.elements.procurement_basis.value) form.elements.procurement_basis.value = result.procurement_basis;
        if (!form.elements.extra_details.value) form.elements.extra_details.value = result.extra_details;
        refreshTemplates(template.value);
        address.replaceChildren(new Option(addresses.length ? "Выберите адрес" : "В карточке нет адреса бассейна", ""));
        for (const value of addresses) address.add(new Option(value, value));
        if (addresses.length === 1) address.value = addresses[0];
      } catch (error) {
        if (error.name !== "AbortError") address.replaceChildren(new Option("Не удалось загрузить адреса", ""));
      }
    };
    input.addEventListener("input", () => {
      id.value = "";
      defaults = {};
      form.elements.extra_details.value = "";
      form.elements.procurement_basis.value = "";
      refreshTemplates("auto");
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
      markStale();
      for (const checkbox of form.querySelectorAll('input[name="months"]')) checkbox.checked = true;
    });
  }
})();
