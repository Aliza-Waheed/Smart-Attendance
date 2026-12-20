document.addEventListener("DOMContentLoaded", () => {
    // Mobile sidebar toggle
    const sidebar = document.getElementById("appSidebar");
    const backdrop = document.getElementById("sidebarBackdrop");
    const toggleBtn = document.getElementById("sidebarToggle");

    function closeSidebar() {
        if (sidebar) sidebar.classList.remove("open");
        if (backdrop) backdrop.classList.remove("show");
    }

    if (toggleBtn && sidebar) {
        toggleBtn.addEventListener("click", () => {
            sidebar.classList.toggle("open");
            if (backdrop) backdrop.classList.toggle("show");
        });
    }
    if (backdrop) {
        backdrop.addEventListener("click", closeSidebar);
    }

    // Copy-to-clipboard buttons
    document.querySelectorAll("[data-copy-text]").forEach((btn) => {
        btn.addEventListener("click", async () => {
            const text = btn.getAttribute("data-copy-text") || "";
            try {
                await navigator.clipboard.writeText(text);
                const original = btn.innerHTML;
                btn.innerHTML = '<i class="bi bi-check2 me-1"></i>Copied';
                setTimeout(() => {
                    btn.innerHTML = original;
                }, 1800);
            } catch (e) {
                window.prompt("Copy session code:", text);
            }
        });
    });

    // Auto-dismiss info/success flash alerts after 6 seconds
    document.querySelectorAll(".alert-auto-dismiss").forEach((alertEl) => {
        setTimeout(() => {
            const bsAlert = bootstrap.Alert.getOrCreateInstance(alertEl);
            bsAlert.close();
        }, 6000);
    });

    // Apply dynamic progress bar widths from data-progress attributes
    document.querySelectorAll("[data-progress]").forEach((bar) => {
        const val = parseFloat(bar.getAttribute("data-progress") || "0");
        if (!Number.isNaN(val)) {
            bar.style.width = `${Math.max(0, Math.min(100, val))}%`;
        }
    });

    // Confirmation dialog handler for forms using data-confirm
    document.querySelectorAll("form[data-confirm]").forEach((formEl) => {
        formEl.addEventListener("submit", (event) => {
            const msg = formEl.getAttribute("data-confirm");
            if (msg && !window.confirm(msg)) {
                event.preventDefault();
            }
        });
    });
});

function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
}

function escapeHtml(value) {
    return String(value ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}
