(() => {
  "use strict";

  const BASE_RANGES = {
    child: {
      invisalign: { low: 3400, high: 4600, duration: "9–14 months" },
      braces: { low: 3100, high: 4300, duration: "9–14 months" },
      compare: { low: 3100, high: 4600, duration: "9–14 months" },
    },
    teen: {
      invisalign: { low: 4500, high: 6000, duration: "12–18 months" },
      braces: { low: 4200, high: 5600, duration: "15–22 months" },
      compare: { low: 4200, high: 6000, duration: "12–22 months" },
    },
    adult: {
      invisalign: { low: 4600, high: 6200, duration: "12–18 months" },
      braces: { low: 4300, high: 5800, duration: "14–22 months" },
      compare: { low: 4300, high: 6200, duration: "12–22 months" },
    },
  };

  const AGE_LABELS = {
    child: "Child (7–11)",
    teen: "Teen (12–17)",
    adult: "Adult (18+)",
  };

  const TX_LABELS = {
    invisalign: "Invisalign",
    braces: "Modern Braces",
    compare: "Compare Both",
  };

  const VISIT_LABELS = {
    office: "In-Office (Des Peres)",
    virtual: "Virtual Smile Consult",
  };

  const SLOT_LABELS = {
    monThu: {
      morning: "Morning (9–11 AM)",
      midday: "Midday (11 AM–2 PM)",
      afternoon: "Afternoon (2–4:45 PM)",
    },
    friday: {
      morning: "Morning (8–10:30 AM)",
      midday: "Midday (10:30 AM–1 PM)",
      afternoon: "Afternoon (1–3:45 PM)",
    },
  };

  const INSURANCE_ADJUST = {
    yes: { lowOff: 1500, highOff: 2000, note: "Reflects an illustrative $1,500–$2,000 orthodontic insurance benefit spread over 24 months at 0% APR." },
    no: { lowOff: 0, highOff: 0, note: "Based on 24-month 0% in-office financing with no insurance applied. Exact fees are confirmed during your $0 exam." },
    check: { lowOff: 600, highOff: 900, note: "Includes a conservative benefit allowance; our team verifies your exact coverage before any commitment." },
  };

  function roundTo5(value) {
    return Math.round(value / 5) * 5;
  }

  function formatUsd(value) {
    return "$" + value.toLocaleString("en-US");
  }

  function computeEstimate({ age, treatment, insurance }) {
    const base = (BASE_RANGES[age] || BASE_RANGES.teen)[treatment] || BASE_RANGES.teen.invisalign;
    const adj = INSURANCE_ADJUST[insurance] || INSURANCE_ADJUST.check;
    const adjLow = Math.max(1800, base.low - adj.highOff);
    const adjHigh = Math.max(adjLow + 600, base.high - adj.lowOff);
    const moLow = roundTo5(adjLow / 24);
    const moHigh = roundTo5(adjHigh / 24);
    return {
      monthlyText: `${formatUsd(moLow)}–${formatUsd(moHigh)}/mo`,
      totalText: `${formatUsd(adjLow)}–${formatUsd(adjHigh)}`,
      duration: base.duration,
      note: adj.note,
    };
  }

  function buildUpcomingWeekdays(count = 5) {
    const days = [];
    const cursor = new Date();
    cursor.setHours(12, 0, 0, 0);
    const formatter = new Intl.DateTimeFormat("en-US", {
      weekday: "short",
      month: "short",
      day: "numeric",
    });

    while (days.length < count) {
      cursor.setDate(cursor.getDate() + 1);
      const dow = cursor.getDay();
      if (dow === 0 || dow === 6) continue;
      days.push({
        label: formatter.format(cursor),
        isFriday: dow === 5,
      });
    }
    return days;
  }

  function init() {
    const form = document.getElementById("consult-form");
    if (!form) return;

    const originalTitle = document.title;
    const stepNodes = Array.from(form.querySelectorAll(".form-step"));
    const trackerItems = Array.from(document.querySelectorAll(".step-tracker li"));

    const estMonthly = document.getElementById("est-monthly");
    const estDuration = document.getElementById("est-duration");
    const estTotal = document.getElementById("est-total");
    const estNote = document.getElementById("est-note");
    const recapPrimary = document.getElementById("recap-primary");
    const recapSchedule = document.getElementById("recap-schedule");

    const dayGrid = document.getElementById("day-options-grid");
    const labelMorning = document.getElementById("label-morning");
    const labelMidday = document.getElementById("label-midday");
    const labelAfternoon = document.getElementById("label-afternoon");

    const errorSummary = document.getElementById("form-error-summary");
    const nameInput = document.getElementById("patient-name");
    const phoneInput = document.getElementById("patient-phone");
    const emailInput = document.getElementById("patient-email");
    const notesInput = document.getElementById("patient-notes");
    const honeypotInput = document.getElementById("company-website");
    const submitBtn = document.getElementById("submit-consult");

    const dialog = document.getElementById("confirm-dialog");
    const confirmRef = document.getElementById("confirm-ref");
    const confirmName = document.getElementById("confirm-name");
    const confirmContact = document.getElementById("confirm-contact");
    const confirmPlan = document.getElementById("confirm-plan");
    const confirmVisit = document.getElementById("confirm-visit");
    const resetDemoBtn = document.getElementById("reset-demo-btn");

    const touched = new WeakSet();
    let currentStep = 1;

    function getCheckedValue(name, fallback = "") {
      const checked = form.querySelector(`input[name="${name}"]:checked`);
      return checked ? checked.value : fallback;
    }

    function populateDays() {
      if (!dayGrid) return;
      const upcoming = buildUpcomingWeekdays(5);
      dayGrid.textContent = "";
      upcoming.forEach((day, idx) => {
        const wrapper = document.createElement("div");
        wrapper.className = "choice-option";

        const input = document.createElement("input");
        input.type = "radio";
        input.id = `day-opt-${idx + 1}`;
        input.name = "preferred_day";
        input.value = day.label;
        input.dataset.friday = day.isFriday ? "true" : "false";
        if (idx === 0) input.checked = true;

        const label = document.createElement("label");
        label.htmlFor = input.id;
        label.textContent = day.isFriday ? `${day.label} (Fri)` : day.label;

        wrapper.append(input, label);
        dayGrid.append(wrapper);
      });
    }

    function updateSlotLabels() {
      const dayRadio = form.querySelector('input[name="preferred_day"]:checked');
      const isFriday = Boolean(dayRadio && dayRadio.dataset.friday === "true");
      const set = isFriday ? SLOT_LABELS.friday : SLOT_LABELS.monThu;
      if (labelMorning) labelMorning.textContent = set.morning;
      if (labelMidday) labelMidday.textContent = set.midday;
      if (labelAfternoon) labelAfternoon.textContent = set.afternoon;
    }

    function getCurrentSlotText() {
      const dayRadio = form.querySelector('input[name="preferred_day"]:checked');
      const isFriday = Boolean(dayRadio && dayRadio.dataset.friday === "true");
      const set = isFriday ? SLOT_LABELS.friday : SLOT_LABELS.monThu;
      const slotKey = getCheckedValue("time_window", "morning");
      return set[slotKey] || set.morning;
    }

    function updateEstimateAndRecap() {
      const age = getCheckedValue("age", "teen");
      const treatment = getCheckedValue("treatment", "invisalign");
      const insurance = getCheckedValue("insurance", "check");
      const visitFormat = getCheckedValue("visit_format", "office");
      const preferredDay = getCheckedValue("preferred_day", "Next weekday");
      const est = computeEstimate({ age, treatment, insurance });

      if (estMonthly) estMonthly.textContent = est.monthlyText;
      if (estDuration) estDuration.textContent = est.duration;
      if (estTotal) estTotal.textContent = est.totalText;
      if (estNote) estNote.textContent = est.note;

      if (recapPrimary) {
        recapPrimary.textContent = `${AGE_LABELS[age]} · ${TX_LABELS[treatment]} · ${est.monthlyText} est.`;
      }
      if (recapSchedule) {
        recapSchedule.textContent = `${VISIT_LABELS[visitFormat]} · ${preferredDay}, ${getCurrentSlotText()}`;
      }
      return est;
    }

    function goToStep(stepNumber, moveFocus = true) {
      currentStep = stepNumber;
      stepNodes.forEach((node) => {
        const isActive = Number(node.dataset.step) === stepNumber;
        node.hidden = !isActive;
      });

      trackerItems.forEach((item) => {
        const idx = Number(item.dataset.tracker);
        if (idx === stepNumber) {
          item.setAttribute("aria-current", "step");
          item.dataset.complete = "false";
        } else {
          item.removeAttribute("aria-current");
          item.dataset.complete = idx < stepNumber ? "true" : "false";
        }
      });

      updateSlotLabels();
      updateEstimateAndRecap();

      if (moveFocus) {
        const heading = document.getElementById(`step-${stepNumber}-heading`);
        if (heading) heading.focus();
      }
    }

    function setFieldError(input, errId, message) {
      const errNode = document.getElementById(errId);
      if (message) {
        input.setCustomValidity(message);
        input.setAttribute("aria-invalid", "true");
        if (errNode) errNode.textContent = message;
        return false;
      }
      input.setCustomValidity("");
      input.removeAttribute("aria-invalid");
      if (errNode) errNode.textContent = "";
      return true;
    }

    function validateField(input) {
      if (input === nameInput) {
        const val = nameInput.value.trim();
        if (val.length < 2) {
          return setFieldError(nameInput, "err-name", "Please enter your full name.");
        }
        return setFieldError(nameInput, "err-name", "");
      }

      if (input === phoneInput) {
        const digits = phoneInput.value.replace(/\D/g, "");
        if (digits.length < 10) {
          return setFieldError(phoneInput, "err-phone", "Please enter a 10-digit mobile phone number.");
        }
        return setFieldError(phoneInput, "err-phone", "");
      }

      if (input === emailInput) {
        const val = emailInput.value.trim();
        emailInput.setCustomValidity("");
        if (!val || emailInput.validity.typeMismatch || !val.includes(".")) {
          return setFieldError(emailInput, "err-email", "Please enter a valid email address (e.g., name@example.com).");
        }
        return setFieldError(emailInput, "err-email", "");
      }
      return true;
    }

    function bindFieldValidation(input) {
      input.addEventListener("blur", () => {
        touched.add(input);
        validateField(input);
      });
      input.addEventListener("input", () => {
        if (touched.has(input) || input.getAttribute("aria-invalid") === "true") {
          validateField(input);
        }
        if (!errorSummary.hidden && [nameInput, phoneInput, emailInput].every((el) => el.getAttribute("aria-invalid") !== "true")) {
          errorSummary.hidden = true;
          errorSummary.textContent = "";
        }
      });
    }

    populateDays();
    updateSlotLabels();
    updateEstimateAndRecap();

    form.addEventListener("change", (event) => {
      if (event.target && event.target.name === "preferred_day") {
        updateSlotLabels();
      }
      updateEstimateAndRecap();
    });

    document.getElementById("to-step-2").addEventListener("click", () => goToStep(2));
    document.getElementById("back-to-1").addEventListener("click", () => goToStep(1));
    document.getElementById("to-step-3").addEventListener("click", () => goToStep(3));
    document.getElementById("back-to-2").addEventListener("click", () => goToStep(2));

    document.querySelectorAll("[data-select-treatment]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const choice = btn.dataset.selectTreatment;
        const radio = form.querySelector(`input[name="treatment"][value="${choice}"]`);
        if (radio) radio.checked = true;
        goToStep(1, false);
        const section = document.getElementById("consult-flow");
        if (section) section.scrollIntoView({ behavior: "smooth", block: "start" });
        const heading = document.getElementById("step-1-heading");
        if (heading) setTimeout(() => heading.focus({ preventScroll: true }), 260);
      });
    });

    [nameInput, phoneInput, emailInput].forEach(bindFieldValidation);

    form.addEventListener("submit", (event) => {
      event.preventDefault();

      if (currentStep !== 3) {
        goToStep(currentStep + 1);
        return;
      }

      if (honeypotInput && honeypotInput.value.trim() !== "") {
        return;
      }

      const fields = [nameInput, phoneInput, emailInput];
      fields.forEach((f) => touched.add(f));
      const results = fields.map((f) => validateField(f));
      const firstInvalidIdx = results.indexOf(false);

      if (firstInvalidIdx !== -1) {
        const invalidCount = results.filter((ok) => !ok).length;
        errorSummary.textContent = `Please fix ${invalidCount} required ${invalidCount === 1 ? "field" : "fields"} below before submitting.`;
        errorSummary.hidden = false;
        fields[firstInvalidIdx].focus();
        return;
      }

      errorSummary.hidden = true;
      errorSummary.textContent = "";

      submitBtn.disabled = true;
      const age = getCheckedValue("age", "teen");
      const treatment = getCheckedValue("treatment", "invisalign");
      const visitFormat = getCheckedValue("visit_format", "office");
      const preferredDay = getCheckedValue("preferred_day", "Next weekday");
      const est = updateEstimateAndRecap();

      const refNum = String(Math.floor(1000 + Math.random() * 9000));
      confirmRef.textContent = `OTTO-${refNum}`;
      confirmName.textContent = nameInput.value.trim();
      confirmContact.textContent = `${phoneInput.value.trim()} · ${emailInput.value.trim()}`;
      confirmPlan.textContent = `${AGE_LABELS[age]} — ${TX_LABELS[treatment]} (${est.monthlyText} est., ${est.duration})`;
      const noteSuffix = notesInput.value.trim() ? ` · Note: ${notesInput.value.trim()}` : "";
      confirmVisit.textContent = `${VISIT_LABELS[visitFormat]} — ${preferredDay}, ${getCurrentSlotText()}${noteSuffix}`;

      document.title = "Consultation Preview Ready | Otto Orthodontics";
      if (typeof dialog.showModal === "function") {
        dialog.showModal();
      } else {
        dialog.setAttribute("open", "");
      }
      submitBtn.disabled = false;
    });

    if (dialog) {
      dialog.addEventListener("close", () => {
        document.title = originalTitle;
      });

      // Fallback light-dismiss for browsers without closedby="any" support.
      dialog.addEventListener("click", (event) => {
        if (event.target === dialog && !("closedBy" in HTMLDialogElement.prototype)) {
          dialog.close();
        }
      });
    }

    if (resetDemoBtn) {
      resetDemoBtn.addEventListener("click", () => {
        form.reset();
        [nameInput, phoneInput, emailInput].forEach((input) => {
          touched.delete(input);
          input.setCustomValidity("");
          input.removeAttribute("aria-invalid");
        });
        ["err-name", "err-phone", "err-email"].forEach((id) => {
          const el = document.getElementById(id);
          if (el) el.textContent = "";
        });
        errorSummary.hidden = true;
        errorSummary.textContent = "";
        populateDays();
        if (dialog && dialog.open) dialog.close();
        goToStep(1, true);
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
