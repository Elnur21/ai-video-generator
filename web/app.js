const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

// Build elements without innerHTML, so text from models and file names can never run as code.
function el(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes)) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node && typeof value !== "string") node[key] = value;
    else node.setAttribute(key === "className" ? "class" : key, value);
  }
  node.append(...children.flat().filter(child => child !== null && child !== undefined && child !== false));
  return node;
}

async function api(path, options = {}) {
  const headers = { "X-Studio": "1", ...options.headers };
  let body = options.body;
  if (options.json !== undefined) {
    body = JSON.stringify(options.json);
    headers["Content-Type"] = "application/json";
  }
  const response = await fetch(path, { method: options.method || (body ? "POST" : "GET"), headers, body });
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) location.reload();  // the sign-in has ended: the same address shows the sign-in page
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}

function banner(message) {
  const box = $("#banner");
  box.textContent = message || "";
  box.hidden = !message;
  if (message) box.scrollIntoView({ block: "nearest" });
}

const guard = work => async event => {
  event?.preventDefault();
  banner("");
  try { await work(event); } catch (error) { banner(error.message); }
};

const state = { overview: null, kind: "audios", dataset: null, watched: {}, offline: false };
const duration = seconds => seconds == null ? "–" : seconds < 90 ? `${Math.round(seconds)} s` : seconds < 5400 ? `${(seconds / 60).toFixed(1)} min` : `${(seconds / 3600).toFixed(1)} h`;

// ---------------------------------------------------------------- navigation
function showPage() {
  const page = location.hash.slice(1) || "dashboard";
  $$("[data-page]").forEach(section => section.hidden = section.dataset.page !== page);
  $$("#nav a").forEach(link => link.classList.toggle("on", link.hash === `#${page}`));
  if (page === "library") guard(loadLibrary)();
  if (page === "autopilot") guard(loadAutopilot)();
  if (page === "management") guard(loadManagement)();
}
addEventListener("hashchange", showPage);

$$("[data-tabs]").forEach(bar => bar.addEventListener("click", guard(async event => {
  const tab = event.target.dataset.tab;
  if (!tab) return;
  if (bar.dataset.tabs === "train") await saveItems();
  $$("button", bar).forEach(button => button.classList.toggle("on", button.dataset.tab === tab));
  if (bar.dataset.tabs === "gen") $$("[data-pane]").forEach(pane => pane.hidden = pane.dataset.pane !== `gen:${tab}`);
  else await setKind(tab);
})));

// ---------------------------------------------------------------- overview
function fill(select, options) {
  const signature = JSON.stringify(options);
  if (select.dataset.signature === signature) return;
  const previous = select.value;
  select.replaceChildren(...options.map(([value, label]) => el("option", { value }, label)));
  select.dataset.signature = signature;
  if (options.some(([value]) => value === previous)) select.value = previous;
}

function render(overview) {
  state.overview = overview;
  const { services, gpu, llms, models, jobs, autopilot, training_ready: ready } = overview;
  $("#services").replaceChildren(
    ...[["Ollama", services.ollama], ["ComfyUI", services.comfyui], ["MongoDB", services.mongodb]].map(([name, up]) =>
      el("div", {}, el("span", { className: up ? "dot up" : "dot" }), `${name} ${up ? "online" : "offline"}`)));

  const writers = llms.map(name => [name, name]);
  $$(".llm-select").forEach(select => {
    const first = !select.value;
    fill(select, writers);
    if (first) select.value = ["gemma4:latest", "qwen3.5:4b"].find(name => llms.includes(name)) || llms[0] || "";
  });
  $$(".vision-select").forEach(select => fill(select, llms.filter(n => /qwen3\.5|gemma[34]|llava|vision|-vl/i.test(n))
    .sort((a, b) => b.startsWith("qwen") - a.startsWith("qwen")).map(n => [n, n])));
  const choices = (kind, none) => [["", none], ...models[kind].flatMap(model =>
    [...model.versions].reverse().map(v => [`${model.name}/${v.version}`, `${model.name} ${v.version}`]))];
  $$(".voice-select").forEach(select => fill(select, choices("audios", "Standard Azerbaijani voice")));
  $$(".video-select").forEach(select => fill(select, choices("videos", "Base video model")));

  const count = kind => models[kind].reduce((sum, model) => sum + model.versions.length, 0);
  const card = (label, value, note) => el("div", { className: "card" }, el("small", {}, label), el("strong", {}, value), el("small", {}, note));
  const running = jobs.find(job => job.state === "running");
  $("#stats").replaceChildren(
    card("GPU memory", gpu ? `${(gpu.used_mb / 1024).toFixed(1)} / ${(gpu.total_mb / 1024).toFixed(1)} GB` : "no GPU", gpu ? `${gpu.load}% busy, ${gpu.temperature} °C` : ""),
    card("Voice versions", count("audios"), `${models.audios.length} voice(s)`),
    card("Video style versions", count("videos"), `${models.videos.length} style(s)`),
    card("Next daily film", autopilot.enabled && autopilot.next ? when(autopilot.next) : "off", "Autopilot"),
    card("Running jobs", `${jobs.filter(j => j.state === "running").length} of 5`, `${jobs.filter(j => j.state === "queued").length} queued${running ? ` · ${running.message}` : ""}`));

  const rows = jobs.filter(job => job.state === "done").slice(0, 12).map(job => {
    const m = job.metrics;
    const speed = [m.speed_x_realtime && `${m.speed_x_realtime}× real time`, m.seconds_per_step && `${m.seconds_per_step} s/step`,
      m.realtime_factor && `voice ${m.realtime_factor} s per 1 s`].filter(Boolean).join(", ");
    return el("tr", {}, el("td", {}, job.kind), el("td", {}, job.title), el("td", {}, duration(job.seconds)), el("td", {}, speed || "–"));
  });
  $("#speed").replaceChildren(el("tr", {}, ...["Job", "What", "Took", "Speed"].map(t => el("th", {}, t))), ...rows);

  const missing = Object.entries(ready).filter(([, ok]) => !ok).map(([name]) => name.replaceAll("_", " "));
  $("#upload-status").dataset.missing = missing.join(", ");
  if (missing.length && location.hash === "#training") banner(`Not installed yet: ${missing.join(", ")}. Run setup_training.ps1.`);
  renderModels(models);
}

// ---------------------------------------------------------------- jobs
function jobCard(job) {
  const active = job.state === "running" || job.state === "queued";
  return el("div", { className: "panel" },
    el("div", {}, el("span", { className: `badge ${job.state}` }, job.state), ` ${job.kind}: ${job.title}`),
    el("p", { className: job.error ? "error" : "hint" }, job.error || job.message),
    active && el("progress", job.progress == null ? {} : { value: job.progress, max: 1 }),
    el("div", { className: "hint" }, job.seconds != null ? `Took ${duration(job.seconds)}. ` : "",
      Object.entries(job.metrics || {}).filter(([, v]) => v !== null).map(([k, v]) => `${k.replaceAll("_", " ")}: ${v}`).join(" · ")),
    active && el("button", { type: "button", onclick: guard(async () => { await api(`/api/jobs/${job.id}/cancel`, { method: "POST" }); refresh(); }) }, "Cancel"),
    el("button", { type: "button", className: "link", onclick: guard(async event => {
      const full = await api(`/api/jobs/${job.id}`);
      event.target.replaceWith(el("pre", {}, full.log.map(line => `${duration(line.at).padStart(8)}  ${line.text}`).join("\n")));
    }) }, "Show log"));
}

let jobSignature = "";
function renderJobs(jobs) {
  const signature = JSON.stringify(jobs.map(j => [j.id, j.state, j.message, j.progress]));
  if (signature === jobSignature) return;  // keeps an opened log on screen
  jobSignature = signature;
  $("#job-list").replaceChildren(...(jobs.length ? jobs.map(jobCard) : [el("p", { className: "hint" }, "No jobs yet.")]));
}

function watch(slot, jobId) {
  state.watched[slot] = jobId;
  refresh();
}

async function updateWatched() {
  for (const [slot, id] of Object.entries(state.watched)) {
    const job = await api(`/api/jobs/${id}`);
    const finished = !["running", "queued"].includes(job.state);
    if (slot === "train") $("#train-job").replaceChildren(jobCard(job));
    if (slot === "generate") showResult(job);
    if (slot === "post") $("#post-job").replaceChildren(jobCard(job));
    if (finished) {
      delete state.watched[slot];
      if (slot !== "train" && location.hash === "#library") await loadLibrary();
      // Reloading would throw away corrections that are being typed; saving them reloads the list.
      if (slot === "train" && state.dataset && !editedRows().length) await loadDataset(state.dataset);
    }
  }
}

function showResult(job) {
  const box = $("#output");
  if (job.state !== "done") { box.replaceChildren(el("h2", {}, "Result"), jobCard(job)); return; }
  box.replaceChildren(el("h2", {}, job.result.title), el("video", { controls: true, src: job.result.video_url }),
    el("p", {}, el("a", { href: job.result.video_url, download: "" }, "Download video"), " ",
      job.result.story_url && el("a", { href: job.result.story_url, download: "" }, "Download script")),
    el("p", { className: "hint" }, `Made in ${duration(job.seconds)}.`));
}

// ---------------------------------------------------------------- generator
const values = form => {
  const data = Object.fromEntries(new FormData(form));
  $$("input[type=number]", form).forEach(input => data[input.name] = Number(input.value));
  $$("input[type=checkbox]", form).forEach(input => data[input.name] = input.checked);
  return data;
};

$("#story-form").addEventListener("submit", guard(async event => {
  const data = values(event.target);
  data.shots = Number(data.shots);
  watch("generate", (await api("/api/generate/story", { json: data })).job_id);
}));

$("#clip-form").addEventListener("submit", guard(async event => {
  watch("generate", (await api("/api/generate/clip", { json: values(event.target) })).job_id);
}));

$("#speak-form").addEventListener("submit", guard(async event => {
  const button = $("button", event.target);
  button.disabled = true;
  try {
    const result = await api("/api/speak", { json: values(event.target) });
    $("#output").replaceChildren(el("h2", {}, "New voice line"), el("audio", { controls: true, src: result.audio_url }),
      el("p", {}, el("a", { href: result.audio_url, download: "" }, "Download audio")),
      el("p", { className: "hint" }, `${result.audio_seconds} s of speech made in ${result.took_seconds} s.`));
  } finally { button.disabled = false; }
}));

// ---------------------------------------------------------------- datasets
async function setKind(kind) {
  state.kind = kind;
  state.dataset = null;
  $$("[data-only]").forEach(node => node.hidden = node.dataset.only !== kind);
  $("#files").accept = kind === "audios" ? "audio/*,.opus,.wma,.flac,.m4a" : "video/*,.mkv";
  $("#upload-hint").textContent = kind === "audios"
    ? "One speaker, clean sound, no music. 5 minutes is the minimum for a noticeable change; 30 minutes or more is much better."
    : "Short videos of the look, person or product you want. 20–50 clips of 4 seconds work well. Long videos are cut automatically.";
  await loadDatasets();
}

async function loadDatasets(selected) {
  const all = await api("/api/datasets");
  const mine = all.filter(d => d.kind === state.kind);
  fill($("#dataset-select"), mine.map(d => [d.id, `${d.name} (${d.items} clips)`]));
  const id = selected || state.dataset || mine[0]?.id;
  if (id) $("#dataset-select").value = id;
  await loadDataset(mine.some(d => d.id === id) ? id : null);
}

async function loadDataset(id) {
  state.dataset = id;
  $("#items").replaceChildren();
  $("#dataset-tools").hidden = !id;
  $("#review").hidden = true;
  if (!id) return;
  const data = await api(`/api/datasets/${id}`);
  if (state.dataset !== id) return;
  $("#dataset-info").textContent = `${data.files} file(s), ${data.new_files} not processed yet. ${data.used} of ${data.items} clips selected (${duration(data.seconds)}).`;
  if (!data.item_list.length) return;
  $("#review").hidden = false;
  const media = item => `/media/datasets/${id}/${item.id}.${data.kind === "audios" ? "wav" : "mp4"}`;
  $("#items").replaceChildren(...data.item_list.map(item => el("div", { className: "item", "data-id": item.id },
    el("input", { type: "checkbox", checked: item.use, title: "Use for training", "aria-label": "Use for training" }),
    el("div", {},
      el(data.kind === "audios" ? "audio" : "video", { controls: true, preload: "none", src: media(item),
        poster: data.kind === "videos" ? `/media/datasets/${id}/${item.id}.jpg` : null }),
      el("div", { className: item.understood ? "meta" : "meta warn" },
        `${item.source} · ${item.seconds}s · ${item.understood ? "understood" : "please check"}`),
      item.speech ? el("div", { className: "meta" }, `Heard: ${item.speech}`) : null),
    el("textarea", { rows: 2, lang: data.kind === "audios" ? "az" : "en", "aria-label": "Text of this clip" }, item.text))));
}

for (const type of ["input", "change"]) {
  $("#items").addEventListener(type, event => { event.target.closest(".item").dataset.edited = "1"; });
}
const editedRows = () => $$("#items .item[data-edited]");

async function saveItems() {
  // Only changed rows are sent, so a list loaded before a job finished cannot overwrite its results.
  const rows = editedRows();
  if (!state.dataset || !rows.length) return;
  const items = rows.map(row => ({ id: row.dataset.id, text: $("textarea", row).value, use: $("input", row).checked }));
  await api(`/api/datasets/${state.dataset}/items`, { json: { items } });
  rows.forEach(row => delete row.dataset.edited);
}

$("#dataset-select").addEventListener("change", guard(async event => {
  const id = event.target.value;
  try { await saveItems(); } catch (error) { event.target.value = state.dataset; throw error; }
  await loadDataset(id);
}));
$("#save-items").addEventListener("click", guard(async () => { await saveItems(); await loadDatasets(); }));

$("#dataset-form").addEventListener("submit", guard(async event => {
  await saveItems();
  const created = await api("/api/datasets", { json: { kind: state.kind, ...values(event.target) } });
  event.target.reset();
  await loadDatasets(created.id);
}));

$("#delete-dataset").addEventListener("click", guard(async () => {
  if (!confirm("Delete this dataset and its recordings? Trained model versions are kept.")) return;
  await api(`/api/datasets/${state.dataset}`, { method: "DELETE" });
  state.dataset = null;
  await loadDatasets();
}));

async function upload(files) {
  await saveItems();
  const id = state.dataset;
  const failed = [];
  for (const [index, file] of [...files].entries()) {
    $("#upload-status").textContent = `Uploading ${index + 1}/${files.length}: ${file.name}`;
    try {
      await api(`/api/datasets/${id}/files?name=${encodeURIComponent(file.name)}`,
        { body: file, headers: { "Content-Type": "application/octet-stream" } });
    } catch (error) { failed.push(`${file.name}: ${error.message}`); }
  }
  $("#upload-status").textContent = failed.length ? failed.join(" | ") : "Uploaded. Now press “Cut and transcribe”.";
  await loadDatasets(id);
}
$("#files").addEventListener("change", guard(async event => { await upload(event.target.files); event.target.value = ""; }));
const drop = $("#drop");
drop.addEventListener("dragover", event => { event.preventDefault(); drop.classList.add("over"); });
drop.addEventListener("dragleave", () => drop.classList.remove("over"));
drop.addEventListener("drop", guard(async event => { drop.classList.remove("over"); await upload(event.dataTransfer.files); }));
// A file dropped outside the box must not replace the page.
addEventListener("dragover", event => event.preventDefault());
addEventListener("drop", event => event.preventDefault());

$("#prepare").addEventListener("click", guard(async () => {
  if (!state.dataset) throw new Error("Create a dataset and upload files first.");
  await saveItems();
  watch("train", (await api(`/api/datasets/${state.dataset}/prepare`,
    { json: { whisper: $("#whisper").value, vision_model: $("#vision").value } })).job_id);
}));

for (const kind of ["audio", "video"]) {
  $(`#train-${kind}`).addEventListener("submit", guard(async event => {
    if (!state.dataset) throw new Error("Create a dataset and upload files first.");
    await saveItems();
    const data = { ...values(event.target), dataset: state.dataset };
    if (kind === "video") { data.frames = Number(data.frames); data.vision_model = $("#vision").value; }
    watch("train", (await api(`/api/train/${kind}`, { json: data })).job_id);
  }));
}

// ---------------------------------------------------------------- models
let modelSignature = "";
function renderModels(models) {
  const signature = JSON.stringify(models);
  if (signature === modelSignature) return;
  modelSignature = signature;
  for (const kind of ["audios", "videos"]) {
    const box = $(`#models-${kind}`);
    if (!models[kind].length) { box.replaceChildren(el("p", { className: "hint" }, "Nothing trained yet.")); continue; }
    box.replaceChildren(...models[kind].map(model => el("div", { className: "panel" },
      el("h2", {}, model.name),
      ...[...model.versions].reverse().map(v => {
        const m = v.metrics || {};
        const folder = `/media/models/${kind}/${model.name}/${v.version}`;
        const summary = kind === "audios"
          ? `score ${m.score} (before ${v.previous_score}) · text errors ${(m.cer * 100).toFixed(1)}% · voice similarity ${(m.similarity * 100).toFixed(0)}% · speed ${m.realtime_factor}`
          : `test error ${m.val_loss} (before ${v.previous_loss}) · understanding ${m.understanding ?? "?"}/10 · ${m.seconds_per_step} s/step · trigger “${v.trigger}”`;
        return el("div", {},
          el("p", {}, el("b", {}, v.version), ` · ${new Date(v.created_at).toLocaleString()} · ${v.steps} steps`),
          el("p", { className: "hint" }, summary),
          kind === "audios"
            ? el("audio", { controls: true, preload: "none", src: `${folder}/samples/sample-1.wav` })
            : el("video", { controls: true, preload: "none", src: `${folder}/preview.mp4`, style: "max-width:380px" }),
          el("div", {}, el("button", { type: "button", className: "link danger", onclick: guard(async () => {
            if (!confirm(`Delete ${model.name} ${v.version}? This cannot be undone.`)) return;
            await api(`/api/models/${kind}/${model.name}/${v.version}`, { method: "DELETE" });
            refresh();
          }) }, "Delete version")));
      }))));
  }
}

// ---------------------------------------------------------------- library and channels
const when = iso => new Date(iso).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const AUDIENCES = { PUBLIC_TO_EVERYONE: "Everyone", MUTUAL_FOLLOW_FRIENDS: "Friends", FOLLOWER_OF_CREATOR: "Followers", SELF_ONLY: "Only me" };
const MUSIC = "https://www.tiktok.com/legal/page/global/music-usage-confirmation/en";

// Nothing is preselected: TikTok requires the person to choose the audience and interactions.
function directOptions(creator, chosen = {}) {
  const box = (name, label, off) => el("label", { className: "check" },
    el("input", { type: "checkbox", name, checked: Boolean(chosen[name]) && !off, disabled: Boolean(off) }), off ? `${label} (off in your TikTok settings)` : label);
  const audience = el("select", { name: "privacy", required: true }, el("option", { value: "" }, "Choose…"),
    (creator.privacy_level_options || []).map(value => el("option", { value }, AUDIENCES[value] || value)));
  audience.value = chosen.privacy || "";
  if (audience.selectedIndex < 0) audience.value = "";
  return el("div", {}, el("p", { className: "hint" }, `Posting as ${creator.creator_nickname} (@${creator.creator_username}). The video is labelled as AI-generated.`),
    el("label", {}, "Who can see it", audience),
    box("comments", "Allow comments", creator.comment_disabled), box("duet", "Allow Duet", creator.duet_disabled), box("stitch", "Allow Stitch", creator.stitch_disabled),
    el("p", { className: "hint" }, "By posting, you agree to TikTok's ", el("a", { href: MUSIC, target: "_blank", rel: "noreferrer" }, "Music Usage Confirmation"), "."));
}

async function loadLibrary() {
  if ($("#films form")) return;  // a post is being written; do not throw it away
  const films = await api("/api/library");
  $("#films").replaceChildren(...(films.length ? films.map(filmCard) : [el("p", { className: "hint" }, "No films yet.")]));
}

function filmCard(film) {
  const area = el("div");
  const text = el("textarea", { rows: 4, maxlength: 2000, "aria-label": "Post text" });
  text.value = film.caption;
  const sendAgain = platform => !film.posts.some(p => p.platform === platform && p.status !== "failed")
    || confirm(`This film was already sent to ${platform}. Send it again?`);
  const post = async (platform, json) => {
    const { job_id } = await api(`/api/library/${film.id}/${platform}`, { json: { ...json, caption: text.value } });
    area.replaceChildren();
    watch("post", job_id);
    $("#post-job").scrollIntoView({ block: "nearest" });
  };
  const sendYouTube = guard(async () => {
    const { switches } = await api("/api/autopilot");
    if (!switches.youtube) throw new Error("YouTube is switched off. Switch it on on the Management page.");
    const pick = (label, name, options) => el("label", {}, label, el("select", { name, required: true },
      [["", "Choose…"], ...options].map(([value, title]) => el("option", { value }, title))));
    area.replaceChildren(el("form", { onsubmit: guard(async event => {
      if (sendAgain("YouTube")) await post("youtube", { mode: "upload", ...values(event.target) });
    }) }, el("p", { className: "hint" }, `Title: “${film.title.slice(0, 100)}”. The text above becomes the description. The video is marked as AI-made.`),
      pick("Who can see it", "privacy", [["private", "Only me (private)"], ["unlisted", "Anyone with the link"], ["public", "Everyone"]]),
      pick("Made for kids?", "kids", [["no", "No"], ["yes", "Yes"]]),
      el("button", { className: "primary" }, "Upload"), " ", el("button", { type: "button", onclick: () => area.replaceChildren() }, "Close")));
  });
  const send = guard(async () => {
    const { switches, tiktok } = await api("/api/autopilot");
    if (!switches.tiktok) throw new Error("TikTok is switched off. Switch it on on the Management page.");
    const open = async mode => {
      const options = mode === "direct" ? directOptions(await api("/api/tiktok/creator")) : el("p", { className: "hint" },
        "The video goes to your TikTok inbox. TikTok does not accept text with drafts, so copy the text above, and switch on “AI-generated content” when you post.");
      area.replaceChildren(el("form", { onsubmit: guard(async event => {
        if (!sendAgain("TikTok")) return;
        await post("tiktok", { privacy: "", ...values(event.target), mode });
      }) }, options, el("button", { className: "primary" }, mode === "direct" ? "Post now" : "Send draft"),
        " ", el("button", { type: "button", onclick: () => area.replaceChildren() }, "Close")));
    };
    if (!tiktok.can.direct) return open("draft");
    area.replaceChildren(el("button", { type: "button", onclick: guard(() => open("draft")) }, "As a draft"), " ",
      el("button", { type: "button", onclick: guard(() => open("direct")) }, "Post directly"));
  });
  return el("div", { className: "panel film" },
    el("video", { controls: true, preload: "metadata", src: film.video_url }),
    el("div", {}, el("h2", {}, film.title), el("p", { className: "hint" }, `${when(film.created_at)} · ${film.size_mb} MB`),
      film.posts.map(p => el("p", { className: p.status === "failed" ? "error" : "good" }, 
        `${p.platform} (${[p.mode, p.privacy].filter(Boolean).join(", ").toLowerCase().replaceAll("_", " ")}): ${p.status} · ${when(p.at)} `,
        p.url && el("a", { href: p.url, target: "_blank", rel: "noreferrer" }, "Open"))),
      el("label", {}, "Post text", text),
      el("button", { type: "button", className: "primary", onclick: send }, "Send to TikTok"), " ",
      el("button", { type: "button", className: "primary", onclick: sendYouTube }, "Send to YouTube"), " ",
      el("button", { type: "button", onclick: guard(async event => {
        await api(`/api/library/${film.id}/caption`, { json: { caption: text.value } });
        event.target.textContent = "Saved";
      }) }, "Save text"), " ",
      el("a", { href: film.video_url, download: `${film.id}.mp4` }, "Download"), " ",
      el("button", { type: "button", className: "link danger", onclick: guard(async event => {
        if (!confirm(`Delete “${film.title}” and all its files? This cannot be undone.`)) return;
        await api(`/api/library/${film.id}`, { method: "DELETE" });
        event.target.closest(".panel").remove();
      }) }, "Delete"), area));
}

// ---------------------------------------------------------------- autopilot
let plan = null;
function showPlan() {
  const { switches, next } = plan;
  $("#autopilot-next").textContent = switches.autopilot && next ? `Next film starts ${when(next)}.` : "The daily film is switched off. Switch it on on the Management page.";
  const sends = [switches.tiktok_auto && "TikTok", switches.youtube_auto && "YouTube"].filter(Boolean);
  $("#autopilot-sends").textContent = sends.length ? `The finished film is sent to ${sends.join(" and ")} as chosen here.`
    : "Automatic sending is switched off: the film waits in the Library. These choices apply once you switch sending on on the Management page.";
}

async function showDirect() {
  const box = $("#autopilot-direct");
  box.hidden = $("#autopilot-form").elements.delivery.value !== "direct";
  box.replaceChildren();
  if (box.hidden) return;
  if (!plan.tiktok.connected || !plan.tiktok.can.direct) throw new Error("Connect TikTok with direct posting first, on the Management page.");
  box.replaceChildren(directOptions(await api("/api/tiktok/creator"), plan.settings));
}

async function loadAutopilot() {
  // Locked until the saved settings are in, or saving early would replace them with the defaults.
  const fields = $("#autopilot-form fieldset");
  fields.disabled = true;
  if (!state.overview) await refresh();  // fills the model and voice lists
  plan = await api("/api/autopilot");
  const form = $("#autopilot-form");
  for (const [name, value] of Object.entries(plan.settings)) {
    const field = form.elements[name];
    if (!field || (name === "model" && !value)) continue;
    if (field.type === "checkbox") field.checked = value; else field.value = value;
  }
  fields.disabled = false;
  showPlan();
  await showDirect();
}

async function saveAutopilot() {
  const data = values($("#autopilot-form"));
  plan = { ...plan, ...await api("/api/autopilot", { json: { ...data, shots: Number(data.shots) } }) };
  showPlan();
  refresh();
}
$("#autopilot-form").elements.delivery.addEventListener("change", guard(showDirect));
$("#autopilot-form").addEventListener("submit", guard(saveAutopilot));
$("#autopilot-run").addEventListener("click", guard(async () => {
  if (!$("#autopilot-form").reportValidity()) return;
  await saveAutopilot();
  const { settings: { delivery, youtube }, switches } = plan;
  const sends = [switches.tiktok_auto && { draft: "send it to your TikTok inbox", direct: "post it on TikTok" }[delivery], switches.youtube_auto && `upload it to YouTube (${youtube})`].filter(Boolean);
  if (sends.length && !confirm(`Make a film now and, when it is ready, ${sends.join(" and ")}?`)) return;
  watch("generate", (await api("/api/autopilot/run", { json: { now: true } })).job_id);
  location.hash = "#generator";
}));

// ---------------------------------------------------------------- management
const FEATURES = {
  autopilot: ["Daily film", "Makes one film a day at a random time. The studio must be running."],
  tiktok: ["TikTok", "Lets you send films from the Library to TikTok."],
  tiktok_auto: ["Send every daily film to TikTok", "Without asking you. How it is sent is chosen on the Autopilot page."],
  youtube: ["YouTube", "Lets you upload films from the Library to YouTube."],
  youtube_auto: ["Upload every daily film to YouTube", "Without asking you. Who can see it is chosen on the Autopilot page."],
};

const LOGS = {
  info: ["Info", "info.log: what happened, such as sign-ins, changes, and jobs that started or finished."],
  warning: ["Warnings", "warning.log: refused requests, wrong passwords, a database that is away."],
  error: ["Errors", "error.log: failed jobs and unexpected faults, with technical details."],
};

function toggle(name, title, on, path) {
  const box = el("input", { type: "checkbox", role: "switch", "aria-label": title, checked: on, onchange: guard(async () => {
    try { showManagement(await api(path, { json: { name, on: box.checked } })); }
    catch (error) { box.checked = on; throw error; }
    refresh();
  }) });
  return box;
}

function showManagement({ switches, database, tiktok, youtube, logging }) {
  $("#database-state").textContent = database.online ? `Online: ${database.local ? "on this computer" : database.address}` : database.error;
  $("#database-state").className = database.online ? "good" : "error";
  $("#channels").hidden = $("#logging").hidden = !switches;
  if (!switches) { $("#switches").replaceChildren(el("p", { className: "error" }, "The features need the database, see below.")); return; }
  $("#switches").replaceChildren(...Object.entries(FEATURES).map(([name, [title, about]]) => {
    const { on, problem } = switches[name];
    return el("div", { className: `feature${name.endsWith("_auto") ? " sub" : ""}` }, toggle(name, title, on, "/api/management/switch"),
      el("div", {}, el("b", {}, title), el("div", { className: "hint" }, about)),
      el("span", { className: on ? (problem ? "error" : "good") : problem ? "warn" : "hint" },
        on ? (problem ? `On, but not working: ${problem}` : "On and ready") : problem ? `Off. Needs: ${problem}` : "Off, ready to switch on"));
  }));
  $("#log-switches").replaceChildren(...Object.entries(LOGS).map(([name, [title, about]]) =>
    el("div", { className: "feature" }, toggle(name, title, logging[name], "/api/management/logging"),
      el("div", {}, el("b", {}, title), el("div", { className: "hint" }, about)),
      el("span", { className: logging[name] ? "good" : "hint" }, logging[name] ? "On" : "Off"))));
  $("#tiktok-redirect").textContent = tiktok.redirect_uri;
  if (tiktok.connected) $("#tiktok-form").elements.direct.checked = tiktok.can.direct;
  for (const [name, status, key] of [["tiktok", tiktok, "client_key"], ["youtube", youtube, "client_id"]]) {
    const form = $(`#${name}-form`), text = $(`#${name}-state`);
    if (!form.dataset.edited) {  // keys being typed must survive switching something on
      form.elements[key].value = status[key];
      form.elements.client_secret.value = "";
    }
    form.elements.client_secret.placeholder = status.configured ? "(saved, leave empty to keep)" : "";
    $("[data-do=connect]", form).disabled = !status.configured;
    $("[data-do=connect]", form).textContent = status.connected ? "Connect again" : "Connect";
    $("[data-do=disconnect]", form).hidden = $("[data-do=test]", form).hidden = !status.connected;
    $("[data-do=forget]", form).hidden = !status.configured;
    text.textContent = status.connected ? `Connected.${name === "tiktok" ? ` Allowed: ${[status.can.draft && "drafts", status.can.direct && "direct posts"].filter(Boolean).join(" and ")}.` : ""}`
      : status.configured ? "Keys saved, not connected yet." : "No keys saved.";
    text.className = status.connected ? "good" : "warn";
  }
}

async function loadManagement() {
  const page = await api("/api/management");
  showManagement(page);
  if (page.notice) banner(page.notice);
}

for (const [name, title] of [["tiktok", "TikTok"], ["youtube", "YouTube"]]) {
  const form = $(`#${name}-form`);
  form.addEventListener("input", () => { form.dataset.edited = "1"; });
  form.addEventListener("submit", guard(async () => {
    await api(`/api/${name}/app`, { json: values(form) });
    delete form.dataset.edited;
    await loadManagement();
  }));
  $$("[data-do]", form).forEach(button => button.addEventListener("click", guard(async () => {
    const action = button.dataset.do;
    if (action === "connect") {
      if (form.elements.client_secret.value) throw new Error("Save the keys first.");
      location.href = (await api(`/api/${name}/connect`, { json: { direct: Boolean(form.elements.direct?.checked) } })).url;
      return;
    }
    if (action === "test") {
      const text = $(`#${name}-state`);
      text.textContent = "Testing…";
      try { text.textContent = (await api(`/api/${name}/test`, { method: "POST" })).message; }
      catch (error) { await loadManagement(); throw error; }
      return;
    }
    if (!confirm(action === "forget" ? `Remove the ${title} keys and the connection?` : `Disconnect ${title} from this studio?`)) return;
    await api(`/api/${name}${action === "forget" ? "/app" : ""}`, { method: "DELETE" });
    delete form.dataset.edited;
    await loadManagement();
  })));
}

$("#database-form").addEventListener("submit", guard(async event => {
  const { url } = values(event.target);
  if (!confirm(url ? "Store settings and credentials in this database from now on?" : "Use the database on this computer?")) return;
  showManagement(await api("/api/management/database", { json: { url } }));
  event.target.reset();
  refresh();
}));

$("#password-form").addEventListener("submit", guard(async event => {
  const form = event.target, { current, password, repeat } = Object.fromEntries(new FormData(form));
  $("#password-state").textContent = "";
  if (password !== repeat) throw new Error("The two new passwords are different.");
  await api("/api/session/password", { json: { current, password } });
  form.reset();
  $("#password-state").textContent = "Password changed.";
}));

$("#sign-out").addEventListener("click", guard(async () => {
  await api("/api/session", { method: "DELETE" });
  location.reload();
}));

$("#suggest").addEventListener("click", guard(async event => {
  const form = $("#story-form"), data = values(form);
  event.target.disabled = true;
  try {
    form.elements.title.value = (await api("/api/topic", { json: { ...data, shots: Number(data.shots) } })).title;
  } finally { event.target.disabled = false; }
}));

// ---------------------------------------------------------------- polling
let timer;
async function refresh() {
  clearTimeout(timer);
  try {
    const overview = await api("/api/overview");
    render(overview);
    renderJobs(overview.jobs);
    // After a page reload, pick up whatever is still running.
    const active = overview.jobs.find(j => ["running", "queued"].includes(j.state));
    if (active && !Object.values(state.watched).includes(active.id)) {
      const slot = { story: "generate", clip: "generate", autopilot: "generate", publish: "post" }[active.kind] || "train";
      state.watched[slot] ??= active.id;
    }
    await updateWatched();
    if (state.offline) banner("");
    state.offline = false;
  } catch (error) {
    state.offline = true;
    banner(`Cannot reach the studio: ${error.message}`);
  }
  timer = setTimeout(refresh, 3000);
}

showPage();
setKind("audios").catch(error => banner(error.message));
refresh();
