// The claim page: the sign-in to the provider, and a note while the connector works. No inline scripts.
document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("form[data-claim-wait]").forEach((form) =>
    form.addEventListener("submit", () => {
      const note = form.querySelector(".claim-wait") || document.querySelector(".claim-wait");
      if (note) note.hidden = false;
      // After the browser has taken the form's values, so a disabled button can't stop the submit.
      setTimeout(() => form.querySelectorAll("button[type=submit]").forEach((b) => (b.disabled = true)), 0);
    }));

  // A sync running in the background: look every few seconds, and reload the page when it has finished.
  const running = document.getElementById("sync-running");
  if (running) {
    const look = async () => {
      try {
        const state = await (await fetch(running.dataset.statusUrl)).json();
        if (!state.running) { window.location.assign(window.location.pathname); return; }
      } catch (e) { /* try again */ }
      setTimeout(look, 4000);
    };
    setTimeout(look, 4000);
  }

  // A new expense: have the provider signed in by the time it is saved. The answer changes nothing on this page.
  const check = document.querySelector("[data-claim-session]");
  if (check) fetch(check.dataset.claimSession, { method: "POST" }).catch(() => {});

  const box = document.getElementById("claim-signin");
  if (!box) return;
  const message = box.querySelector("[data-signin-message]");
  const failure = box.querySelector("[data-signin-error]");
  const start = box.querySelector("[data-signin-start]");
  const codeForm = box.querySelector("[data-signin-code]");
  const show = (el, text) => { el.textContent = text || ""; el.hidden = !text; };
  const send = async (url, body) => {
    try {
      const resp = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
      return await resp.json();
    } catch (e) {
      return { ok: false, error: "The connector can't be reached." };
    }
  };
  const channelBox = box.querySelector("[name=channel]");
  const showFrom = () => box.querySelectorAll("[data-signin-from], [data-signin-from-hint]").forEach((el) => { el.hidden = channelBox.value !== "email"; });
  channelBox.addEventListener("change", showFrom);
  // The mailbox is linked in another tab: on coming back, ask once and update the hint. No reload, which would
  // lose a sign-in under way.
  const mailHint = box.querySelector("[data-connected-text]");
  const checkMailbox = async () => {
    if (document.visibilityState !== "visible") return;
    try {
      const state = await (await fetch(box.dataset.statusUrl)).json();
      if (!state.mail_connected) return;
      mailHint.textContent = mailHint.dataset.connectedText;
      document.removeEventListener("visibilitychange", checkMailbox);
    } catch (e) { /* ask again next time */ }
  };
  if (mailHint) document.addEventListener("visibilitychange", checkMailbox);
  let timer = null;
  let giveUp = 0;
  let fromMailbox = false;      // the code was read from the mailbox and sent: later checks still say so
  const poll = async () => {
    let state = null;
    try {
      state = await (await fetch(box.dataset.statusUrl)).json();
    } catch (e) { /* try again on the next tick */ }
    const signin = (state && state.signin) || {};
    if (signin.state === "signed_in") {
      clearInterval(timer);
      window.location.assign(box.dataset.retryUrl);
      return;
    }
    if (signin.state === "failed") {
      clearInterval(timer);
      show(failure, signin.error || "Signing in failed.");
      show(message, "");
      codeForm.hidden = true;
      start.disabled = false;
      return;
    }
    if (state && state.from_mailbox) fromMailbox = true;
    if (signin.state === "code_needed") {
      const reading = channelBox.value === "email" && state && state.mail_connected;
      show(message, reading
        ? "Waiting for the provider's email. When it arrives, its code is read from your Inbox and sent for you. You can also type it below."
        : signin.message || "Enter the code the provider sent you.");
      codeForm.hidden = false;
    } else if (signin.state === "starting") {
      show(message, signin.message || "Starting the sign-in. The provider is checking the password and sending the code.");
    } else if (signin.state === "checking") {
      show(message, fromMailbox
        ? "Found the provider's email and sent its code. Waiting for the provider to accept it."
        : signin.message || "Code sent. Waiting for the provider to accept it.");
    }
    if (Date.now() > giveUp) {
      clearInterval(timer);
      show(failure, "That took too long. Try signing in again.");
      start.disabled = false;
    }
  };
  const watch = () => {
    clearInterval(timer);
    giveUp = Date.now() + 10 * 60 * 1000;   // the connector itself waits for the code that long
    timer = setInterval(poll, 2000);
  };
  start.addEventListener("click", async () => {
    show(failure, "");
    start.disabled = true;
    const channel = box.querySelector("[name=channel]");
    const from = box.querySelector("[name=mail_from]");
    const out = await send(box.dataset.startUrl, { channel: channel.value, mail_from: from.value });
    if (!out.ok) { show(failure, out.error || "Signing in couldn't be started."); start.disabled = false; return; }
    fromMailbox = false;
    show(message, "Signing in. Asking the provider to send the code…");
    watch();
  });
  codeForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    show(failure, "");
    const out = await send(box.dataset.codeUrl, { code: codeForm.elements.code.value });
    if (!out.ok) { show(failure, out.error || "The code couldn't be sent."); return; }
    codeForm.hidden = true;
    show(message, "Code sent. Waiting for the provider to accept it.");
    watch();
  });
});
