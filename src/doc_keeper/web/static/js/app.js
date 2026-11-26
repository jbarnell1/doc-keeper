/* Page-wide behavior: service worker registration, toasts, and the "waiting on this phone"
 * queue summary with automatic upload retries. */
(function () {
  "use strict";
  var base = window.DK.base;

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register(base + "/sw.js?v=" + window.DK.v, { scope: base + "/" })
      .catch(function () { /* the app still works without offline support */ });
  }
  if (navigator.storage && navigator.storage.persist) {
    navigator.storage.persist().catch(function () {});
  }

  var toastTimer = null;
  window.DK.toast = function (message, ms) {
    var el = document.getElementById("toast");
    if (!el) return;
    el.textContent = message;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.hidden = true; }, ms || 3600);
  };

  function plural(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }

  async function renderQueue() {
    if (!window.DKQueue) return;
    var all = await DKQueue.list();
    var drafts = all.filter(function (c) { return c.status === "draft"; });
    var draftLink = document.getElementById("phone-drafts");
    if (draftLink) {
      draftLink.hidden = !drafts.length;
      if (drafts.length) {
        draftLink.href = base + "/capture?draft=" + drafts[drafts.length - 1].id;
        draftLink.querySelector("[data-drafts-summary]").textContent =
          plural(drafts.length, "shared file") + " not saved yet";
      }
    }
    var box = document.getElementById("phone-queue");
    if (!box) return;
    var waiting = all.filter(function (c) { return c.status === "queued" || c.status === "sending"; });
    var rejected = all.filter(function (c) { return c.status === "rejected"; });
    box.hidden = !(waiting.length || rejected.length);
    var summary = box.querySelector("[data-queue-summary]");
    if (summary) {
      var parts = [];
      if (waiting.length) parts.push(plural(waiting.length, "document") + " waiting to upload");
      if (rejected.length) parts.push(plural(rejected.length, "document") + " refused");
      summary.textContent = parts.join(" · ");
    }
    var errors = document.getElementById("queue-errors");
    if (errors) {
      errors.innerHTML = "";
      rejected.forEach(function (c) {
        var row = document.createElement("div");
        row.className = "queue-item";
        var text = document.createElement("span");
        text.className = "grow err";
        text.textContent = c.error || "Refused";
        var discard = document.createElement("button");
        discard.className = "btn small ghost";
        discard.type = "button";
        discard.textContent = "Discard";
        discard.addEventListener("click", function () { DKQueue.remove(c.id).then(renderQueue); });
        row.appendChild(text);
        row.appendChild(discard);
        errors.appendChild(row);
      });
    }
  }

  window.DK.flush = async function () {
    if (!window.DKQueue) return { sent: 0, pending: 0, rejected: 0 };
    var result = await DKQueue.flush(base);
    if (result.sent) document.body.dispatchEvent(new Event("captures-changed"));
    renderQueue();
    return result;
  };

  window.DK.requestBackgroundSync = function () {
    if (!("serviceWorker" in navigator)) return;
    navigator.serviceWorker.ready.then(function (reg) {
      if (reg.sync) return reg.sync.register("dk-upload");
    }).catch(function () {});
  };

  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-queue-flush]")) {
      window.DK.flush().then(function (r) {
        if (r.pending) window.DK.toast("Still can't reach the homelab. Will keep trying.");
        else if (r.sent) window.DK.toast("Uploaded " + plural(r.sent, "document") + ".");
      });
    }
  });

  document.addEventListener("submit", function (event) {
    var source = event.submitter && event.submitter.dataset.confirm ? event.submitter : event.target;
    var question = source.dataset ? source.dataset.confirm : null;
    if (question && !window.confirm(question)) event.preventDefault();
  });
  document.addEventListener("click", function (event) {
    var button = event.target.closest("button[data-confirm]");
    if (button && button.form && !window.confirm(button.dataset.confirm)) event.preventDefault();
  }, true);

  if (window.DKQueue) DKQueue.onChange(renderQueue);
  window.addEventListener("online", function () { window.DK.flush(); });
  setInterval(function () { window.DK.flush(); }, 30000);
  renderQueue();
  window.DK.flush();

  var params = new URLSearchParams(location.search);
  if (params.has("shared")) window.DK.toast("Shared document saved. Keeper is filing it.");
  if (params.has("error") && document.body.dataset.page !== "capture") window.DK.toast(params.get("error"), 6000);
})();
