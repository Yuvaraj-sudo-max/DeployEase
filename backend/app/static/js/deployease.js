/* DeployEase Shared Frontend API Client, Theme Toggle, Toasts, and UI Helpers */

const DeployEase = (() => {
  const getCsrfToken = () => {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
  };

  const escapeHtml = (str) => {
    if (str === null || str === undefined) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  };

  const toast = (message, type = "info") => {
    const container = document.getElementById("deToastContainer");
    if (!container) return;
    const colorMap = {
      success: "text-bg-success",
      error: "text-bg-danger",
      warning: "text-bg-warning",
      info: "text-bg-primary",
    };
    const el = document.createElement("div");
    el.className = `toast align-items-center ${colorMap[type] || "text-bg-primary"} border-0`;
    el.setAttribute("role", "alert");
    el.innerHTML = `
      <div class="d-flex">
        <div class="toast-body">${escapeHtml(message)}</div>
        <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button>
      </div>`;
    container.appendChild(el);
    const bsToast = new bootstrap.Toast(el, { delay: 4500 });
    el.addEventListener("hidden.bs.toast", () => el.remove());
    bsToast.show();
  };

  const api = async (url, options = {}) => {
    const method = (options.method || "GET").toUpperCase();
    const headers = {
      Accept: "application/json",
      ...(options.headers || {}),
    };
    if (options.body && !(options.body instanceof FormData)) {
      headers["Content-Type"] = "application/json";
    }
    if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
      const csrf = getCsrfToken();
      if (csrf) headers["X-CSRFToken"] = csrf;
    }

    const resp = await fetch(url, {
      credentials: "same-origin",
      ...options,
      method,
      headers,
      body:
        options.body && typeof options.body === "object" && !(options.body instanceof FormData)
          ? JSON.stringify(options.body)
          : options.body,
    });

    const json = await resp.json().catch(() => ({}));
    if (!resp.ok || json.status === "error") {
      const msg = json?.error?.message || `Request failed (${resp.status})`;
      const err = new Error(msg);
      err.status = resp.status;
      err.payload = json;
      throw err;
    }
    return json;
  };

  const statusBadge = (status) => {
    const s = String(status || "Unknown");
    const map = {
      RUNNING: "bg-success",
      Running: "bg-success",
      Healthy: "bg-success",
      PASSED: "bg-success",
      SUCCESS: "bg-success",
      "Rollback Successful": "bg-success",
      FAILED: "bg-danger",
      Failed: "bg-danger",
      Unhealthy: "bg-danger",
      DENIED: "bg-danger",
      "Rollback Failed": "bg-danger",
      Stopped: "bg-secondary",
      stopped: "bg-secondary",
      Destroyed: "bg-dark",
      terminated: "bg-dark",
      PENDING: "bg-warning text-dark",
      VALIDATING: "bg-info text-dark",
      AUTHORIZING: "bg-info text-dark",
      UPLOADING: "bg-info text-dark",
      PROVISIONING: "bg-info text-dark",
      INITIALIZING: "bg-info text-dark",
      INSTALLING: "bg-primary",
      TRANSFERRING: "bg-primary",
      CONFIGURING: "bg-primary",
      STARTING: "bg-primary",
      DEPLOYING: "bg-primary",
      HEALTH_CHECKING: "bg-info text-dark",
      CANCELLED: "bg-secondary",
      COMPLETE: "bg-success",
      IN_PROGRESS: "bg-primary",
      Degraded: "bg-warning text-dark",
      DEGRADED: "bg-warning text-dark",
      HEALTHY: "bg-success",
      UNHEALTHY: "bg-danger",
      UNKNOWN: "bg-secondary",
      Deploying: "bg-primary",
      WARNING: "bg-warning text-dark",
      ROLLED_BACK: "bg-info text-dark",
      ROLLING_BACK: "bg-warning text-dark",
    };
    return `<span class="badge ${map[s] || "bg-secondary"}">${escapeHtml(s)}</span>`;
  };

  const formatDate = (iso) => {
    if (!iso) return "—";
    try {
      return new Date(iso).toLocaleString();
    } catch {
      return iso;
    }
  };

  const initTheme = () => {
    const saved = localStorage.getItem("deployease_theme") || "light";
    document.documentElement.setAttribute("data-theme", saved);
    const btn = document.getElementById("deThemeToggle");
    if (btn) {
      btn.addEventListener("click", () => {
        const cur = document.documentElement.getAttribute("data-theme") || "light";
        const next = cur === "dark" ? "light" : "dark";
        document.documentElement.setAttribute("data-theme", next);
        localStorage.setItem("deployease_theme", next);
      });
    }
  };

  const initSidebar = () => {
    const sidebar = document.getElementById("deSidebar");
    const toggle = document.getElementById("deSidebarToggle");
    if (!sidebar || !toggle) return;
    toggle.addEventListener("click", () => {
      if (window.innerWidth < 992) {
        sidebar.classList.toggle("mobile-open");
      } else {
        sidebar.classList.toggle("collapsed");
      }
    });
  };

  const initNotificationBadge = async () => {
    const badge = document.getElementById("deNotifBadge");
    if (!badge) return;
    try {
      const res = await api("/api/v1/notifications?unread_only=true&per_page=5");
      const count = res.data.unread_count || 0;
      badge.textContent = count;
      badge.classList.toggle("d-none", count === 0);
    } catch {
      // Ignore if unauthenticated
    }
  };

  const initLogout = () => {
    const btn = document.getElementById("deLogoutBtn");
    if (!btn) return;
    btn.addEventListener("click", async () => {
      try {
        await api("/api/v1/auth/logout", { method: "POST" });
        window.location.href = "/login";
      } catch (err) {
        toast(err.message, "error");
      }
    });
  };

  document.addEventListener("DOMContentLoaded", () => {
    initTheme();
    initSidebar();
    initLogout();
    initNotificationBadge();
  });

  return { api, toast, escapeHtml, statusBadge, formatDate };
})();
