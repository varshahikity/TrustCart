// Mobile navigation toggle
const toggle = document.querySelector(".nav-toggle");
const links = document.getElementById("nav-links");
if (toggle && links) {
  toggle.addEventListener("click", () => {
    const open = links.classList.toggle("open");
    toggle.setAttribute("aria-expanded", String(open));
  });
}

// Confirmation dialogs: data-confirm on a <form> or on the submit <button>.
document.addEventListener("submit", (e) => {
  const msg = e.target.dataset.confirm || (e.submitter && e.submitter.dataset.confirm);
  if (msg && !window.confirm(msg)) e.preventDefault();
});
