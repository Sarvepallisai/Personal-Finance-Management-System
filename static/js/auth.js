(function () {
  document.querySelectorAll("[data-pw-toggle]").forEach(function (button) {
    var wrap = button.closest(".pf-pw");
    var input = wrap.querySelector("input");
    var eye = button.querySelector(".pf-eye");
    var eyeOff = button.querySelector(".pf-eye-off");
    button.addEventListener("click", function () {
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      eye.classList.toggle("pf-hide", show);
      eyeOff.classList.toggle("pf-hide", !show);
      button.setAttribute("aria-pressed", show ? "true" : "false");
      button.setAttribute("aria-label", show ? button.dataset.hideLabel : button.dataset.showLabel);
    });
  });

  // Stop double submissions (the server also protects against duplicates).
  document.querySelectorAll("form[data-once]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (form.dataset.submitted === "1") { event.preventDefault(); return; }
      form.dataset.submitted = "1";
      var submit = form.querySelector("button[type=submit]");
      if (submit) { submit.disabled = true; }
    });
  });
  window.addEventListener("pageshow", function (event) {
    if (!event.persisted) { return; }
    document.querySelectorAll("form[data-once]").forEach(function (form) {
      form.dataset.submitted = "";
      var submit = form.querySelector("button[type=submit]");
      if (submit) { submit.disabled = false; }
    });
  });
})();
