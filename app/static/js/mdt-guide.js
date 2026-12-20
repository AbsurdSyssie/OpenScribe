(() => {
  const guide = document.getElementById("mdt-guide");
  for (const trigger of document.querySelectorAll(".mdt-guide-trigger")) {
    trigger.addEventListener("click", () => guide.showModal());
  }
  document.getElementById("mdt-guide-close").addEventListener("click", () => guide.close());
})();
