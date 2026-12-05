// Sticky header scroll elevation
const header = document.getElementById("site-header");
if (header) {
  const syncHeader = () => header.classList.toggle("scrolled", window.scrollY > 8);
  syncHeader();
  window.addEventListener("scroll", syncHeader, { passive: true });
}

// Mobile slide-out navigation toggle
const toggle = document.querySelector(".nav-toggle");
const links = document.getElementById("nav-links");
if (toggle && links) {
  const closeMenu = () => {
    links.classList.remove("open");
    toggle.setAttribute("aria-expanded", "false");
  };
  toggle.addEventListener("click", () => {
    const open = links.classList.toggle("open");
    toggle.setAttribute("aria-expanded", String(open));
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && links.classList.contains("open")) closeMenu();
  });
  document.addEventListener("click", (e) => {
    if (links.classList.contains("open") && !links.contains(e.target) && !toggle.contains(e.target)) {
      closeMenu();
    }
  });
}

// Confirmation dialogs: data-confirm on a <form> or on the submit <button>.
document.addEventListener("submit", (e) => {
  const msg = e.target.dataset.confirm || (e.submitter && e.submitter.dataset.confirm);
  if (msg && !window.confirm(msg)) e.preventDefault();
});

// Password show/hide toggle
document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-toggle-password]");
  if (!btn) return;
  const input = document.getElementById(btn.dataset.togglePassword);
  if (!input) return;
  const show = input.type === "password";
  input.type = show ? "text" : "password";
  btn.setAttribute("aria-pressed", String(show));
  btn.setAttribute("aria-label", show ? "Hide password" : "Show password");
  const openIcon = btn.querySelector(".eye-open");
  const closedIcon = btn.querySelector(".eye-closed");
  if (openIcon && closedIcon) {
    openIcon.hidden = show;
    closedIcon.hidden = !show;
  }
});

// Dismissible toast alerts
document.addEventListener("click", (e) => {
  const close = e.target.closest("[data-dismiss-toast]");
  if (!close) return;
  const toast = close.closest(".toast");
  if (toast) {
    toast.classList.add("toast-leaving");
    setTimeout(() => toast.remove(), 220);
  }
});

// Scroll-triggered fade-up animations (respects prefers-reduced-motion)
const revealEls = document.querySelectorAll("[data-reveal]");
const reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
if (revealEls.length) {
  if (reducedMotion || !("IntersectionObserver" in window)) {
    revealEls.forEach((el) => el.classList.add("revealed"));
  } else {
    document.body.classList.add("has-reveal");
    const observer = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) {
            entry.target.classList.add("revealed");
            observer.unobserve(entry.target);
          }
        });
      },
      { threshold: 0.08, rootMargin: "0px 0px -24px 0px" }
    );
    revealEls.forEach((el) => observer.observe(el));
  }
}

// Floating Back to Top button
const backToTop = document.getElementById("back-to-top");
if (backToTop) {
  const syncTopBtn = () => {
    const show = window.scrollY > 360;
    backToTop.hidden = !show;
  };
  syncTopBtn();
  window.addEventListener("scroll", syncTopBtn, { passive: true });
  backToTop.addEventListener("click", () => {
    window.scrollTo({ top: 0, behavior: reducedMotion ? "auto" : "smooth" });
  });
}

// Drag-and-drop highlight for file dropzones
document.querySelectorAll(".upload-dropzone").forEach((zone) => {
  const input = zone.querySelector("input[type='file']");
  const nameEl = zone.querySelector("[data-file-name]");
  if (!input) return;

  const updateName = () => {
    if (!nameEl) return;
    if (input.files && input.files.length) {
      nameEl.textContent = input.files.length > 1
        ? `${input.files.length} files selected`
        : input.files[0].name;
    }
  };
  input.addEventListener("change", updateName);
  ["dragenter", "dragover"].forEach((ev) =>
    zone.addEventListener(ev, (e) => {
      e.preventDefault();
      zone.classList.add("is-dragover");
    })
  );
  ["dragleave", "drop"].forEach((ev) =>
    zone.addEventListener(ev, () => zone.classList.remove("is-dragover"))
  );
  zone.addEventListener("drop", (e) => {
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
      e.preventDefault();
      input.files = e.dataTransfer.files;
      updateName();
    }
  });
});
