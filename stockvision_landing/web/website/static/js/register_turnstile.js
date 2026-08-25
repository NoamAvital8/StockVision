(() => {
  "use strict";

  let verificationState = "pending";

  const messages = {
    pending: "בדיקת האבטחה מתבצעת...",
    ready: "בדיקת האבטחה הושלמה.",
    error: "בדיקת האבטחה נכשלה. המתינו מעט ונסו שוב.",
    expired: "תוקף בדיקת האבטחה פג. יש להשלים אותה מחדש.",
    timeout: "בדיקת האבטחה לא הושלמה בזמן. יש לנסות שוב.",
  };

  function updateVerificationState(nextState) {
    verificationState = nextState;
    const status = document.getElementById("human-check-status");
    const submit = document.getElementById("registration-submit");
    const ready = nextState === "ready";

    if (status) {
      status.dataset.state = nextState;
      status.textContent = messages[nextState] || messages.error;
      status.setAttribute("role", ready || nextState === "pending" ? "status" : "alert");
    }
    if (submit) {
      submit.disabled = !ready;
      submit.setAttribute("aria-disabled", ready ? "false" : "true");
    }
  }

  window.stockvisionTurnstileSuccess = (token) => {
    updateVerificationState(
      typeof token === "string" && token.trim() ? "ready" : "error"
    );
  };
  window.stockvisionTurnstileError = () => updateVerificationState("error");
  window.stockvisionTurnstileExpired = () => updateVerificationState("expired");
  window.stockvisionTurnstileTimeout = () => updateVerificationState("timeout");

  document.addEventListener("DOMContentLoaded", () => {
    const form = document.getElementById("registration-form");
    const providerScript = document.getElementById("turnstile-api");
    updateVerificationState(verificationState);

    if (providerScript) {
      providerScript.addEventListener("error", () => {
        updateVerificationState("error");
      });
    }

    if (form) {
      form.addEventListener("submit", (event) => {
        const response = form.querySelector(
          'input[name="cf-turnstile-response"]'
        );
        if (
          verificationState !== "ready" ||
          !response ||
          !response.value.trim()
        ) {
          event.preventDefault();
          updateVerificationState("error");
        }
      });
    }

    window.setTimeout(() => {
      if (verificationState === "pending") {
        updateVerificationState("error");
      }
    }, 12000);
  });
})();
