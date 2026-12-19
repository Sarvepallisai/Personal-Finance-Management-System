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

  // Keep the ordinary form short. Existing custom values remain editable.
  var form = document.querySelector("[data-commitment-form]");
  if (!form) { return; }
  var isNew = form.getAttribute("data-new") === "1";
  var category = form.querySelector("#id_category");
  var frequency = form.querySelector("#id_frequency");
  var amountType = form.querySelector("#id_amount_type");
  var amount = form.querySelector("#id_amount");
  var start = form.querySelector("#id_start_date");
  var due = form.querySelector("#id_due_day");
  var count = form.querySelector("#id_installment_count");
  var end = form.querySelector("#id_end_date");
  var more = form.querySelector("[data-more]");
  var installments = form.querySelector("[data-installments]");
  var typeField = form.querySelector("[data-amount-type]");
  var notes = form.querySelector("[data-notes]");
  var amountTypeOriginalParent = typeField.parentNode;
  var lastCategory = category.value;
  var amountLabel = form.querySelector('label[for="id_amount"]');
  var countLabel = form.querySelector('label[for="id_installment_count"]');
  var originalAmountLabel = amountLabel.textContent;
  var originalCountLabel = countLabel.textContent;
  var customDue = !!due.value && (!start.value || Number(due.value) !== Number(start.value.slice(-2)));
  var method = form.querySelector("#id_payment_method_nickname");
  var debit = form.querySelector("#id_debit_time");
  function bad(el) { return !!(el && el.classList.contains("is-invalid")); }
  function show(selector, visible) {
    form.querySelectorAll(selector).forEach(function (el) { el.hidden = !visible; });
  }
  function move(el, target) {
    if (el.parentNode !== target) { target.appendChild(el); }
  }
  function preview(loan) {
    var box = form.querySelector("[data-loan-preview]");
    // Preview only standard new monthly EMI schedules; legacy custom dates are shown on the saved loan.
    var parts = start.value.split("-");
    var n = Number(count.value), a = Number(amount.value);
    var valid = loan && isNew && !customDue && !end.value && amount.value !== "" && a > 0 &&
      Number.isInteger(n) && n >= 1 && n <= 600 && parts.length === 3 &&
      Number.isFinite(a) && a <= 9999999999.99 && !bad(start) && !bad(amount) && !bad(count);
    box.hidden = !valid;
    if (!valid) { return; }
    var y = Number(parts[0]), m = Number(parts[1])-1, day = Number(parts[2]);
    var lastMonth = new Date(Date.UTC(y, m + n - 1, 1));
    var maxDay = new Date(Date.UTC(lastMonth.getUTCFullYear(), lastMonth.getUTCMonth()+1, 0)).getUTCDate();
    var last = new Date(Date.UTC(lastMonth.getUTCFullYear(), lastMonth.getUTCMonth(), Math.min(day,maxDay)));
    var lang = document.documentElement.lang || "en";
    box.querySelector("[data-preview-total]").textContent = "₹" + new Intl.NumberFormat("en-IN", {maximumFractionDigits: 2}).format(Math.round(a * 100) * n / 100);
    box.querySelector("[data-preview-date]").textContent = new Intl.DateTimeFormat(lang, {day:"numeric",month:"long",year:"numeric",timeZone:"UTC"}).format(last);
  }
  function update() {
    var loan = category.value === "LOAN_EMI";
    if (isNew && category.value !== lastCategory) {
      amountType.value = category.value === "CREDIT_CARD" ? "UNKNOWN" : (category.value === "UTILITY" ? "ESTIMATED" : "FIXED");
      if (loan) { due.value = ""; end.value = ""; count.value = ""; customDue = false; }
    }
    if (loan) {
      frequency.value = "MONTHLY";
      if (amountType.value === "UNKNOWN" && !bad(amountType)) { amountType.value = "FIXED"; }
    }
    lastCategory = category.value;
    Array.prototype.forEach.call(amountType.options, function (option) {
      if (option.value === "UNKNOWN") { option.disabled = loan; }
    });
    amountLabel.textContent = loan ? form.dataset.loanAmountLabel : originalAmountLabel;
    countLabel.textContent = loan ? form.dataset.loanCountLabel : originalCountLabel;
    var recurring = frequency.value !== "ONE_TIME" || loan;
    var typeVisible = !loan && (category.value !== "RENT" || amountType.value !== "FIXED" || bad(amountType));
    var legacyType = loan && (amountType.value !== "FIXED" || bad(amountType));
    move(typeField, typeVisible ? form.querySelector("[data-amount-type-slot]") : amountTypeOriginalParent);
    typeField.hidden = !(typeVisible || legacyType);
    move(installments, form.querySelector(loan ? '[data-slot="primary"]' : '[data-slot="more"]'));
    move(notes, form.querySelector("[data-notes-slot]"));
    show("[data-hide-loan]", !loan);
    show("[data-recurring]", recurring);
    show("[data-amount]", amountType.value !== "UNKNOWN");
    var showDue = recurring && (customDue || bad(due));
    var showEnd = recurring && (!loan || !!end.value || bad(end));
    var showMethod = !!method.value || bad(method);
    var showDebit = !!debit.value || bad(debit);
    show("[data-due-day]", showDue);
    show("[data-end-date]", showEnd);
    show("[data-method]", showMethod);
    show("[data-debit]", showDebit);
    if (recurring && !customDue && !bad(due)) { due.value = ""; } // server derives it from the first date
    var hasAdvanced = legacyType || showDue || showEnd || showMethod || showDebit || (!loan && recurring);
    more.hidden = !hasAdvanced;
    var error = more.querySelector(".is-invalid");
    if (error && hasAdvanced) { more.open = true; }
    preview(loan);
  }
  [category, frequency, amountType, start, amount, count, end].forEach(function (el) {
    el.addEventListener("change", update);
  });
  [start, amount, count].forEach(function (el) { el.addEventListener("input", update); });
  due.addEventListener("change", function () { customDue = !!due.value; update(); });
  update();
})();
