document.addEventListener("DOMContentLoaded", () => {
  const codeInput = document.getElementById("id_code");
  const generateBtn = document.getElementById("generate-code");

  // no 0/O and 1/I so codes are easy to read and type
  const chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";

  generateBtn?.addEventListener("click", () => {
    const values = crypto.getRandomValues(new Uint32Array(8));
    codeInput.value = Array.from(values, (v) => chars[v % chars.length]).join("");
    codeInput.focus();
  });

  codeInput?.addEventListener("input", () => {
    codeInput.value = codeInput.value.toUpperCase();
  });

  /* ---------- DELETE MODAL ---------- */
  const modal = document.getElementById("deletePromoModal");

  function openModal() { modal.classList.remove("hidden"); modal.classList.add("flex"); }
  function closeModal() { modal.classList.add("hidden"); modal.classList.remove("flex"); }

  document.querySelectorAll(".js-delete-promo").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("deletePromoId").value = btn.dataset.id;
      document.getElementById("deletePromoCode").textContent = btn.dataset.code;
      openModal();
    });
  });

  document.getElementById("cancelDeletePromo").addEventListener("click", closeModal);
  modal.addEventListener("click", (e) => { if (e.target === modal) closeModal(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });
});
