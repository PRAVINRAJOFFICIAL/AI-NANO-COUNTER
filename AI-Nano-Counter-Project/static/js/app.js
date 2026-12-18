document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".nav-toggle").forEach((toggle) => {
        toggle.addEventListener("click", () => {
            const links = toggle.parentElement.querySelector(".nav-links");
            const open = links.classList.toggle("is-open");
            toggle.setAttribute("aria-expanded", String(open));
            toggle.innerHTML = open ? '<i class="fa-solid fa-xmark"></i>' : '<i class="fa-solid fa-bars"></i>';
        });
    });

    const year = new Date().getFullYear();
    document.querySelectorAll(".current-year").forEach((element) => { element.textContent = year; });

    const revealItems = document.querySelectorAll(".home-section, .panel, .dashboard-metric");
    const observer = new IntersectionObserver((entries) => {
        entries.forEach((entry) => {
            if (entry.isIntersecting) {
                entry.target.classList.add("is-revealed");
                observer.unobserve(entry.target);
            }
        });
    }, { threshold: .08 });
    revealItems.forEach((item) => item.classList.add("reveal-item"));
    revealItems.forEach((item) => observer.observe(item));
});
