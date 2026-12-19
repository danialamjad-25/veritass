// Veritas — Screen 2 inline examination, drawers, dossier tabs and actions.
(function () {
  "use strict";
  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));

  // password visibility
  $$("[data-show-password]").forEach(btn => btn.addEventListener("click", () => {
    const input = document.getElementById(btn.dataset.showPassword);
    if (input) input.type = input.type === "password" ? "text" : "password";
  }));

  // ---- drawers (cases / settings) ----
  const scrim = $(".drawer-scrim");
  function syncScrim() {
    if (scrim) scrim.hidden = !$(".drawer.open");
  }
  $$("[data-close-drawer]").forEach(el => el.addEventListener("click", () => {
    $$(".drawer").forEach(d => d.classList.remove("open"));
    syncScrim();
  }));
  syncScrim();
  const filter = $("#case-filter");
  if (filter) filter.addEventListener("input", () => {
    const q = filter.value.toLowerCase();
    $$(".case-row").forEach(row => {
      row.style.display = row.dataset.search.includes(q) ? "" : "none";
    });
  });
  const purgeBtn = $("#purge-expired");
  if (purgeBtn) purgeBtn.addEventListener("click", async () => {
    const resp = await fetch("/api/settings/purge", { method: "POST" });
    const data = await resp.json().catch(() => ({}));
    $("#purge-note").textContent = data.ok
      ? `Purged ${data.purged} expired case(s).` : "Purge failed.";
  });

  // ---- intake tabs + dropzone + enable SEARCH ----
  const form = $("#search-form");
  if (form) {
    const fileInput = $("#cv-file"), textInput = $("#cv-text"),
          purpose = $("#purpose-confirmed"), submit = $("#intake-submit"),
          label = $("#file-label"), drop = $("#drop-slab");
    let mode = "upload";
    function refresh() {
      const hasDoc = mode === "upload"
        ? fileInput.files.length > 0
        : textInput.value.trim().length > 40;
      submit.disabled = !(hasDoc && purpose.checked);
    }
    $$("[data-intake-tab]").forEach(tab => tab.addEventListener("click", () => {
      mode = tab.dataset.intakeTab;
      $$("[data-intake-tab]").forEach(t => t.classList.toggle("active", t === tab));
      $$("[data-intake-panel]").forEach(p => p.hidden = p.dataset.intakePanel !== mode);
      refresh();
    }));
    fileInput.addEventListener("change", () => {
      label.textContent = fileInput.files.length ? fileInput.files[0].name : "";
      refresh();
    });
    textInput.addEventListener("input", refresh);
    purpose.addEventListener("change", refresh);
    ["dragover", "dragenter"].forEach(ev => drop.addEventListener(ev, e => {
      e.preventDefault(); drop.classList.add("drag");
    }));
    ["dragleave", "drop"].forEach(ev => drop.addEventListener(ev, e => {
      e.preventDefault(); drop.classList.remove("drag");
    }));
    drop.addEventListener("drop", e => {
      if (e.dataTransfer.files.length) {
        fileInput.files = e.dataTransfer.files;
        label.textContent = fileInput.files[0].name;
        refresh();
      }
    });

    // SEARCH -> examination starts immediately, ledger streams inline (SSE)
    form.addEventListener("submit", async e => {
      e.preventDefault();
      submit.disabled = true;
      submit.textContent = "SEARCHING…";
      const ledger = $("#ledger"), rows = $("#ledger-rows"), note = $("#ledger-note");
      ledger.hidden = false; rows.innerHTML = "";
      note.textContent = "Depositing document and opening the examination…";
      try {
        const resp = await fetch("/search", {
          method: "POST", body: new FormData(form),
          headers: { "X-Requested-With": "fetch" }
        });
        const data = await resp.json();
        if (!data.ok) throw new Error(data.error || "Search could not start.");
        note.textContent = "Examination running — each check resolves below.";
        const source = new EventSource(data.events_url);
        source.onmessage = ev => {
          const msg = JSON.parse(ev.data);
          if (msg.type === "step") {
            const li = document.createElement("li");
            li.innerHTML = `<span class="pill pill-${msg.status.toLowerCase()}">${msg.status}</span>` +
              `<span><strong></strong> <span class="muted"></span></span>`;
            li.querySelector("strong").textContent = msg.adapter;
            li.querySelector(".muted").textContent = msg.reason || msg.query || "";
            rows.appendChild(li);
          } else if (msg.type === "done") {
            source.close();
            note.textContent = "Examination complete. Opening the dossier…";
            window.location.href = msg.redirect;
          }
        };
        source.onerror = () => { source.close(); window.location.href = data.report_url; };
      } catch (err) {
        note.textContent = err.message;
        submit.disabled = false;
        submit.textContent = "SEARCH";
      }
    });
  }

  // ---- dossier tabs (hash-aware) ----
  const dtabs = $$("[data-dtab]");
  function showTab(name) {
    dtabs.forEach(t => t.classList.toggle("active", t.dataset.dtab === name));
    $$(".dtab-panel").forEach(p => p.hidden = p.id !== "tab-" + name);
  }
  if (dtabs.length) {
    dtabs.forEach(t => t.addEventListener("click", () => {
      showTab(t.dataset.dtab);
      history.replaceState(null, "", "#tab-" + t.dataset.dtab);
    }));
    const fromHash = (location.hash || "").replace("#tab-", "");
    if (["identity", "accounts", "claims", "contacts"].includes(fromHash)) showTab(fromHash);
  }

  // dossier still running: stream ledger then reload
  const running = $("#dossier-ledger");
  if (running) {
    const source = new EventSource(`/api/cases/${running.dataset.case}/events`);
    const rows = $("#ledger-rows");
    source.onmessage = ev => {
      const msg = JSON.parse(ev.data);
      if (msg.type === "step" && rows) {
        const li = document.createElement("li");
        li.innerHTML = `<span class="pill pill-${msg.status.toLowerCase()}">${msg.status}</span><span></span>`;
        li.querySelector("span:last-child").textContent =
          `${msg.adapter} ${msg.reason || ""}`;
        rows.appendChild(li);
      } else if (msg.type === "done") {
        source.close(); window.location.reload();
      }
    };
    source.onerror = () => source.close();
  }

  // ---- dossier actions ----
  async function postJSON(url, body) {
    const resp = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {})
    });
    return resp.json().catch(() => ({}));
  }
  $$("[data-adjudicate]").forEach(btn => btn.addEventListener("click", async () => {
    const data = await postJSON(
      `/api/cases/${btn.dataset.case}/claims/${btn.dataset.adjudicate}/adjudicate`,
      { decision: btn.dataset.decision });
    if (data.ok) $("#claim-adjudication-" + btn.dataset.adjudicate).textContent =
      data.claim.adjudication;
  }));
  $$("[data-photo-adjudicate]").forEach(btn => btn.addEventListener("click", async () => {
    const data = await postJSON(
      `/api/cases/${btn.dataset.case}/photos/${btn.dataset.photoAdjudicate}/adjudicate`,
      { human_verdict: btn.dataset.verdict });
    if (data.ok) $("#photo-verdict-" + btn.dataset.photoAdjudicate).textContent =
      data.photo_check.human_verdict;
  }));
  $$("[data-reply-toggle]").forEach(box => box.addEventListener("change", () => {
    postJSON(`/api/cases/${box.dataset.case}/contradictions/${box.dataset.replyToggle}/reply`,
             { include_in_reply: box.checked });
  }));
  $$("[data-emp-mode]").forEach(btn => btn.addEventListener("click", async () => {
    const data = await postJSON(
      `/api/cases/${btn.dataset.case}/employers/${btn.dataset.empIndex}/mode`,
      { mode: btn.dataset.empMode });
    const note = $("#mode-note");
    if (data.ok) {
      note.textContent = `Role marked ${data.mode}. Contradictions recalculated: ` +
        `${data.hard_flags} hard flag(s); verdict ${data.verdict}. Reloading…`;
      setTimeout(() => window.location.reload(), 700);
    } else if (note) note.textContent = "Could not recalculate.";
  }));
  const rerun = $("#rerun-unchecked");
  if (rerun) rerun.addEventListener("click", async () => {
    rerun.disabled = true;
    await postJSON(`/api/cases/${rerun.dataset.case}/rerun-unchecked`, {});
    window.location.reload();
  });
  const editToggle = $("[data-toggle-edit]");
  if (editToggle) editToggle.addEventListener("click", () => {
    const panel = $("#edit-identity");
    panel.hidden = !panel.hidden;
  });
  const photoForm = $("#photo-upload");
  if (photoForm) photoForm.addEventListener("submit", async e => {
    e.preventDefault();
    const resp = await fetch(`/api/cases/${photoForm.dataset.case}/photo`,
                             { method: "POST", body: new FormData(photoForm) });
    const data = await resp.json().catch(() => ({}));
    $("#photo-upload-note").textContent = data.ok
      ? (data.stamp ? `Comparison complete: ${data.stamp}. Reloading…`
                    : "CV portrait saved. Reloading…")
      : (data.error || "Upload failed.");
    if (data.ok) setTimeout(() => window.location.reload(), 800);
  });
  const verifyBtn = $("#issue-verify-code");
  if (verifyBtn) verifyBtn.addEventListener("click", async () => {
    const data = await postJSON(`/api/cases/${verifyBtn.dataset.case}/verify-code`, {});
    if (!data.ok) return;
    $("#verify-code-out").hidden = false;
    $("#verify-code").textContent = data.code;
    $("#verify-email-note").textContent = data.email_note;
    const wa = $("#verify-whatsapp");
    if (data.whatsapp_url) wa.href = data.whatsapp_url; else wa.hidden = true;
    $("#verify-link").href = data.verify_url;
  });
  const copyReply = $("#copy-reply");
  if (copyReply) copyReply.addEventListener("click", () => {
    const area = $("#reply-packet");
    area.select();
    if (navigator.clipboard) navigator.clipboard.writeText(area.value);
    copyReply.textContent = "Copied";
  });
  const noteForm = $("#note-form");
  if (noteForm) noteForm.addEventListener("submit", async e => {
    e.preventDefault();
    const input = $("#note-input");
    const data = await postJSON(`/api/cases/${noteForm.dataset.case}/notes`,
                                { note: input.value });
    if (data.ok) window.location.reload();
  });
})();
