document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("checkoutForm");
  const addressModal = document.getElementById("addressModal");
  const deleteModal = document.getElementById("deleteModal");

  function openModal(m) { m.classList.remove("hidden"); m.classList.add("flex"); }
  function hideModal(m) { m.classList.add("hidden"); m.classList.remove("flex"); }
  function closeModal() { hideModal(addressModal); }
  function closeDeleteModal() { hideModal(deleteModal); }

  /* ---------- ADDRESS MODALS ---------- */
  document.getElementById("openAddressModal")?.addEventListener("click", () => {
    ["addressIdInput", "modalAddress", "modalCountry", "modalCity", "modalPostal"]
      .forEach((id) => (document.getElementById(id).value = ""));
    openModal(addressModal);
  });

  document.querySelectorAll(".editAddressBtn").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      document.getElementById("addressIdInput").value = btn.dataset.id;
      document.getElementById("modalAddress").value = btn.dataset.address;
      document.getElementById("modalCountry").value = btn.dataset.country;
      document.getElementById("modalCity").value = btn.dataset.city;
      document.getElementById("modalPostal").value = btn.dataset.postal;
      openModal(addressModal);
    });
  });

  document.querySelectorAll(".deleteAddressBtn").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      document.getElementById("deleteAddressId").value = btn.dataset.id;
      openModal(deleteModal);
    });
  });

  // close on backdrop click / Escape
  [addressModal, deleteModal].forEach((m) =>
    m.addEventListener("click", (e) => { if (e.target === m) hideModal(m); })
  );
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { closeModal(); closeDeleteModal(); }
  });

  /* ---------- ADDRESS SELECTION ---------- */
  const boxes = document.querySelectorAll(".address-box");
  const selectedAddressInput = document.getElementById("selectedAddressInput");
  const addressError = document.getElementById("addressError");

  boxes.forEach((box) => {
    box.addEventListener("click", () => {
      boxes.forEach((b) => b.classList.remove("ring-2", "ring-black"));
      box.classList.add("ring-2", "ring-black");
      selectedAddressInput.value = box.dataset.id;
      addressError?.classList.add("hidden");
    });
  });

  /* ---------- DELIVERY OPTIONS ---------- */
  const deliveryRadios = document.querySelectorAll('input[name="delivery_method"]');
  const panels = document.querySelectorAll(".delivery-panel");
  const codRadio = document.querySelector('input[name="payment_method"][value="cod"]');
  const cardRadio = document.querySelector('input[name="payment_method"][value="card"]');
  const codNote = document.getElementById("codNote");

  function selectedDelivery() {
    return document.querySelector('input[name="delivery_method"]:checked');
  }

  function updateDelivery() {
    const option = selectedDelivery();
    if (!option) return;

    // Inputs in hidden panels are disabled so the browser doesn't require or send them
    panels.forEach((panel) => {
      const active = panel.dataset.panel === option.dataset.panel;
      panel.classList.toggle("hidden", !active);
      panel.querySelectorAll("input").forEach((input) => (input.disabled = !active));
    });

    const codAllowed = option.dataset.cod === "true";
    codRadio.disabled = !codAllowed;
    codNote.classList.toggle("hidden", codAllowed);
    if (!codAllowed && codRadio.checked) cardRadio.checked = true;

    if (option.dataset.panel === "point") setupPointSearch(option);
    updatePayment();
  }

  /* ---------- OFFICE / LOCKER SEARCH ---------- */
  const pointInput = document.getElementById("pickupPointInput");
  const pointSearch = document.getElementById("pointSearch");
  const pointResults = document.getElementById("pointResults");
  const pointEmpty = document.getElementById("pointEmpty");
  const pointError = document.getElementById("pointError");
  const pointSelected = document.getElementById("pointSelected");
  const pointSearchBox = document.getElementById("pointSearchBox");
  let pointProvider = null;
  let searchTimer = null;
  let searchToken = 0;

  function setupPointSearch(option) {
    const isLocker = option.dataset.locker === "true";
    document.getElementById("pointSearchLabel").textContent = isLocker
      ? "Find a locker"
      : "Find an Econt office or Econtomat";
    // Switching between Econt and BOX NOW clears the previous choice
    if (pointProvider && pointProvider !== option.dataset.provider) clearPoint();
    pointProvider = option.dataset.provider;
  }

  function clearPoint() {
    pointInput.value = "";
    pointSelected.classList.add("hidden");
    pointSearchBox.classList.remove("hidden");
    pointResults.replaceChildren();
    pointEmpty.classList.add("hidden");
    pointSearch.value = "";
  }

  function choosePoint(point) {
    pointInput.value = point.id;
    document.getElementById("pointSelectedName").textContent = point.name;
    document.getElementById("pointSelectedAddress").textContent = point.address;
    pointSelected.classList.remove("hidden");
    pointSearchBox.classList.add("hidden");
    pointError.classList.add("hidden");
  }

  function renderResults(results) {
    pointResults.replaceChildren(
      ...results.map((point) => {
        const li = document.createElement("li");
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "w-full text-left px-4 py-3 hover:bg-gray-50 cursor-pointer";
        const name = document.createElement("span");
        name.className = "block text-sm font-medium";
        name.textContent = point.name;
        const address = document.createElement("span");
        address.className = "block text-xs text-gray-500";
        address.textContent = point.address;
        btn.append(name, address);
        btn.addEventListener("click", () => choosePoint(point));
        li.append(btn);
        return li;
      })
    );
    pointEmpty.classList.toggle("hidden", results.length > 0);
  }

  pointSearch.addEventListener("input", () => {
    clearTimeout(searchTimer);
    const q = pointSearch.value.trim();
    if (q.length < 2) {
      pointResults.replaceChildren();
      pointEmpty.classList.add("hidden");
      return;
    }
    searchTimer = setTimeout(async () => {
      const token = ++searchToken;
      try {
        const url = `${window.CHECKOUT_DATA.pointsUrl}?provider=${encodeURIComponent(pointProvider)}&q=${encodeURIComponent(q)}`;
        const resp = await fetch(url, { headers: { Accept: "application/json" } });
        const data = await resp.json();
        // Ignore answers to older searches that arrive late
        if (token === searchToken) renderResults(data.results || []);
      } catch {
        if (token === searchToken) renderResults([]);
      }
    }, 250);
  });

  // Enter in the search box shouldn't submit the whole checkout
  pointSearch.addEventListener("keydown", (e) => {
    if (e.key === "Enter") e.preventDefault();
  });

  // Keep what was typed and the earlier results, so picking a nearby office is one click
  document.getElementById("pointChange").addEventListener("click", () => {
    pointInput.value = "";
    pointSelected.classList.add("hidden");
    pointSearchBox.classList.remove("hidden");
    pointSearch.focus();
  });

  deliveryRadios.forEach((r) => r.addEventListener("change", updateDelivery));

  /* ---------- PAYMENT + TOTALS ---------- */
  const radios = document.querySelectorAll('input[name="payment_method"]');
  const codRow = document.getElementById("codRow");
  const submitLabel = document.getElementById("submitLabel");
  const submitTotal = document.getElementById("submitTotal");
  const submitBtn = document.getElementById("submitBtn");

  function updatePayment() {
    const val = document.querySelector('input[name="payment_method"]:checked').value;
    const subtotal = parseFloat(window.CHECKOUT_DATA.subtotal);
    const delivery = parseFloat(selectedDelivery()?.dataset.fee || "0");
    const codFee = val === "cod" ? Math.round(subtotal * 3) / 100 : 0;
    const total = "€" + (subtotal + delivery + codFee).toFixed(2);

    document.getElementById("deliveryValue").textContent = delivery === 0 ? "Free" : "€" + delivery.toFixed(2);
    codRow.classList.toggle("hidden", val !== "cod");
    document.getElementById("codFee").textContent = "€" + codFee.toFixed(2);
    document.getElementById("totalValue").textContent = total;

    submitLabel.textContent = val === "cod" ? "Place order" : "Pay now";
    submitTotal.textContent = " · " + total;
    submitTotal.classList.remove("hidden");
  }

  radios.forEach((r) => r.addEventListener("change", updatePayment));
  updateDelivery();

  /* ---------- SUBMIT ---------- */
  form.addEventListener("submit", (e) => {
    const panel = selectedDelivery()?.dataset.panel;

    if (panel === "address" && form.dataset.auth === "true" && !selectedAddressInput.value) {
      e.preventDefault();
      addressError?.classList.remove("hidden");
      document.getElementById("deliverySection").scrollIntoView({ behavior: "smooth", block: "center" });
      return;
    }

    if (panel === "point" && !pointInput.value) {
      e.preventDefault();
      pointError.textContent = "Please choose an option from the list.";
      pointError.classList.remove("hidden");
      document.getElementById("deliverySection").scrollIntoView({ behavior: "smooth", block: "center" });
      pointSearch.focus();
      return;
    }

    submitBtn.disabled = true;
    submitLabel.textContent = "Processing…";
    submitTotal.classList.add("hidden");
  });

  window.addEventListener("pageshow", () => {
    submitBtn.disabled = false;
    updateDelivery();
  });

  window.closeModal = closeModal;
  window.closeDeleteModal = closeDeleteModal;
});