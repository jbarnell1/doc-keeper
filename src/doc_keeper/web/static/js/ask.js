/* Ask page (ADR-048): sends a question, reads the answer as server-sent events, shows each
 * lookup as a chip, the documents used as links, the pages it quoted as pictures, and a
 * Confirm card for any proposed change.
 * Model text is inserted as text (never HTML). On the conversation list, the first question
 * turns the page into the new conversation and the address follows it. */
(function () {
  "use strict";
  var base = window.DK.base;
  var form = document.getElementById("ask-form");
  var input = document.getElementById("ask-input");
  var log = document.getElementById("ask-log");
  var banner = document.getElementById("ask-banner");
  if (!form || !log) return;
  var busy = false;

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function scrollDown() { window.scrollTo(0, document.body.scrollHeight); }

  /* Small models write **bold**, "- " bullets and "## headings" whatever the prompt says. Show
   * them as bold text and bullets, building DOM nodes from the text so nothing becomes HTML. */
  function renderRich(node, raw) {
    node.textContent = "";
    raw.split("\n").forEach(function (line, i) {
      if (i) node.appendChild(document.createTextNode("\n"));
      var host = node;
      if (/^#{1,6}\s+/.test(line)) {
        host = el("strong");
        node.appendChild(host);
        line = line.replace(/^#{1,6}\s+/, "");
      }
      line = line.replace(/^(\s*)[-*]\s+/, "$1• ");
      line.split(/\*\*(.+?)\*\*/g).forEach(function (part, j) {
        if (!part) return;
        if (j % 2) host.appendChild(el("strong", "", part));
        else host.appendChild(document.createTextNode(part));
      });
    });
  }
  Array.prototype.forEach.call(document.querySelectorAll("[data-rich]"), function (node) {
    renderRich(node, node.textContent.trim());
  });

  /* Banner: can the 4070 answer right now? */
  fetch(base + "/ask/status").then(function (r) { return r.json(); }).then(function (s) {
    if (!banner || s.state === "ok") return;
    banner.querySelector("span").textContent = s.message;
    banner.classList.toggle("down", s.state === "down");
    banner.hidden = false;
  }).catch(function () {});
  // Start loading the model while the person types (it unloads after two idle minutes).
  fetch(base + "/ask/warm", { method: "POST" }).catch(function () {});

  function actionCard(id, summary) {
    var card = el("div", "ask-action");
    card.dataset.action = id;
    card.dataset.status = "pending";
    card.appendChild(el("div", "ask-action-hd", "Change to make"));
    card.appendChild(el("div", "ask-action-what", summary));
    var row = el("div", "ask-action-row");
    var yes = el("button", "btn small", "Confirm");
    yes.type = "button"; yes.dataset.decide = "confirm";
    var no = el("button", "btn small ghost", "Cancel");
    no.type = "button"; no.dataset.decide = "cancel";
    row.appendChild(yes); row.appendChild(no);
    card.appendChild(row);
    return card;
  }

  var STATUS = { done: ["good", "Done"], cancelled: ["muted", "Cancelled"], failed: ["bad", "Did not work"] };
  function settle(card, status, text) {
    var row = card.querySelector(".ask-action-row");
    var look = STATUS[status] || ["muted", status];
    if (row) row.replaceWith(el("div", "chip " + look[0], look[1]));
    card.dataset.status = status;
    if (text) card.after(el("div", "cm bot result", text));
  }

  log.addEventListener("click", function (event) {
    var button = event.target.closest("button[data-decide]");
    if (!button) return;
    var card = button.closest(".ask-action");
    Array.prototype.forEach.call(card.querySelectorAll("button"), function (b) { b.disabled = true; });
    fetch(base + "/ask/actions/" + card.dataset.action, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision: button.dataset.decide })
    }).then(function (r) { return r.json(); }).then(function (reply) {
      settle(card, reply.status, reply.text);
    }).catch(function () {
      Array.prototype.forEach.call(card.querySelectorAll("button"), function (b) { b.disabled = false; });
      card.appendChild(el("div", "muted", "Could not reach Keeper. Try again."));
    });
  });

  function showConversation() {
    var home = document.getElementById("ask-home");
    var list = document.getElementById("ask-list");
    if (home) home.hidden = true;
    if (list) list.hidden = true;
    log.hidden = false;
  }

  function ask(question) {
    if (busy || !question.trim()) return;
    busy = true;
    showConversation();
    form.querySelector("button[type=submit]").disabled = true;
    log.appendChild(el("div", "cm user", question));
    var tools = null, bot = null, raw = "";
    var status = el("div", "cm think", "Thinking…");
    log.appendChild(status);
    scrollDown();

    function handle(e) {
      if (e.type === "conversation") {
        if (!form.dataset.conversation) {
          form.dataset.conversation = e.id;
          history.replaceState(null, "", base + "/ask/c/" + e.id);
        }
      } else if (e.type === "model") {
        status.textContent = e.deep
          ? "Thinking harder with " + e.model + ". This one takes longer…"
          : "Looking it up…";
      } else if (e.type === "tool") {
        if (!tools) { tools = el("div", "ask-tools"); status.before(tools); }
        tools.appendChild(el("span", "chip muted", e.label || e.name));
      } else if (e.type === "token") {
        if (!bot) { bot = el("div", "cm bot"); status.before(bot); }
        raw += e.text;
        renderRich(bot, raw);
      } else if (e.type === "confirm") {
        status.before(actionCard(e.id, e.summary));
      } else if (e.type === "sources") {
        var row = el("div", "sources");
        e.items.forEach(function (s) {
          var link = el("a", "source", s.title + (s.pages && s.pages.length ? ", page " + s.pages.join(", ") : ""));
          link.href = base + "/d/" + s.id;
          row.appendChild(link);
        });
        status.before(row);
        // The pages the answer quoted, as small pictures that open full screen (ADR-049).
        var strip = el("div", "source-pages");
        e.items.forEach(function (s) {
          (s.pages || []).slice(0, 4).forEach(function (p) {
            var pick = el("button", "page-pick");
            pick.type = "button";
            pick.dataset.viewDoc = s.id;
            pick.dataset.viewPage = p;
            pick.dataset.viewTitle = s.title;
            pick.setAttribute("aria-label", "View page " + p + " of " + s.title + " full screen");
            var picture = el("img");
            picture.src = base + "/d/" + s.id + "/page/" + p + "?thumb=1";
            picture.alt = "";
            pick.appendChild(picture);
            pick.appendChild(el("span", "", "Page " + p));
            strip.appendChild(pick);
          });
        });
        if (strip.children.length) status.before(strip);
      } else if (e.type === "error") {
        status.before(el("div", "cm bot error", e.message));
      }
      scrollDown();
    }

    fetch(base + "/ask/messages", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ q: question, conversation_id: form.dataset.conversation || null })
    }).then(function (response) {
      if (!response.ok || !response.body) throw new Error("HTTP " + response.status);
      var reader = response.body.getReader();
      var decoder = new TextDecoder();
      var buffer = "";
      function pump() {
        return reader.read().then(function (part) {
          if (part.done) return;
          buffer += decoder.decode(part.value, { stream: true });
          var frames = buffer.split("\n\n");
          buffer = frames.pop();
          frames.forEach(function (frame) {
            if (frame.indexOf("data: ") === 0) handle(JSON.parse(frame.slice(6)));
          });
          return pump();
        });
      }
      return pump();
    }).catch(function () {
      status.before(el("div", "cm bot error", "Could not reach Keeper. Check the connection and try again."));
    }).then(function () {
      status.remove();
      busy = false;
      form.querySelector("button[type=submit]").disabled = false;
      scrollDown();
    });
  }

  function grow() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 180) + "px";
  }
  input.addEventListener("input", grow);
  input.addEventListener("keydown", function (event) {
    // Enter sends on a keyboard; Shift+Enter makes a new line.
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  form.addEventListener("submit", function (event) {
    event.preventDefault();
    var question = input.value;
    input.value = "";
    grow();
    ask(question);
  });
  Array.prototype.forEach.call(document.querySelectorAll("[data-ask]"), function (button) {
    button.addEventListener("click", function () { ask(button.dataset.ask); });
  });
  if (log.children.length) scrollDown();
})();
