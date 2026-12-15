(function () {
  // Confirm dialogs and double-submit protection for forms.
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      var message = form.getAttribute("data-confirm");
      if (message && !window.confirm(message)) { event.preventDefault(); return; }
      if (form.hasAttribute("data-once")) {
        if (form.dataset.submitted === "1") { event.preventDefault(); return; }
        form.dataset.submitted = "1";
        form.querySelectorAll("button[type=submit]").forEach(function (b) { b.disabled = true; });
      }
    });
  });
  window.addEventListener("pageshow", function (event) {
    if (!event.persisted) { return; }
    document.querySelectorAll("form[data-once]").forEach(function (form) {
      form.dataset.submitted = "";
      form.querySelectorAll("button[type=submit]").forEach(function (b) { b.disabled = false; });
    });
  });

  // "Pay the full remaining amount" shortcut.
  document.querySelectorAll("[data-fill-target]").forEach(function (button) {
    button.addEventListener("click", function () {
      var input = document.getElementById(button.getAttribute("data-fill-target"));
      if (input) { input.value = button.getAttribute("data-fill-value"); input.focus(); }
    });
  });

  // Add / edit payment form: show only the fields that matter.
  var form = document.querySelector("[data-commitment-form]");
  if (!form) { return; }
  var category = form.querySelector("#id_category");
  var frequency = form.querySelector("#id_frequency");
  var amountType = form.querySelector("#id_amount_type");
  function show(selector, visible) {
    form.querySelectorAll(selector).forEach(function (el) { el.hidden = !visible; });
  }
  function update() {
    var loan = category.value === "LOAN_EMI";
    if (loan) {
      frequency.value = "MONTHLY";
      if (amountType.value === "UNKNOWN") { amountType.value = "FIXED"; }
    }
    Array.prototype.forEach.call(amountType.options, function (option) {
      if (option.value === "UNKNOWN") { option.disabled = loan; }
    });
    show("[data-hide-loan]", !loan);
    show("[data-recurring]", frequency.value !== "ONE_TIME");
    show("[data-amount]", amountType.value !== "UNKNOWN");
  }
  [category, frequency, amountType].forEach(function (el) { el.addEventListener("change", update); });
  update();
})();
