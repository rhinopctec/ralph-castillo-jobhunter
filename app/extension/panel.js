import {SITE, KEY} from "./config.js";

const main = document.querySelector("main");
const status = document.getElementById("status");
let turn = 0;  // a newer click cancels whatever the panel was waiting for
let last;      // the page most recently sent, for Try again

class Problem extends Error {}

// Everything shown is added as text, never as HTML, because it comes from job pages.
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c));
  return node;
}
const section = (kind, title, ...children) => el("section", {className: kind}, title && el("h2", {}, title), ...children);
const list = (items) => el("ul", {}, ...items.map((x) => el("li", {}, x)));
const link = (path, words) => el("a", {href: SITE + path, target: "_blank", rel: "noopener"}, words);

function button(words, run, className = "") {
  const node = el("button", {className}, words);
  node.onclick = async () => {
    node.disabled = true;
    try { await run(node); } catch (error) { failed(error); }
    node.disabled = false;
  };
  return node;
}

function show(announce, ...nodes) {
  main.replaceChildren(...nodes.filter((n) => n));
  status.textContent = announce;
}

async function call(path, body) {
  const headers = {Authorization: `Bearer ${KEY}`};
  if (body) headers["Content-Type"] = "application/json";
  let reply;
  try {
    reply = await fetch(`${SITE}/ext${path}`, {method: body ? "POST" : "GET", headers, body: body && JSON.stringify(body), credentials: "omit", cache: "no-store"});
  } catch {
    throw new Problem("unreachable");
  }
  if (reply.status === 401) throw new Problem("disconnected");
  if (!reply.ok) throw new Problem((await reply.json().catch(() => ({}))).problem || `JobHunter answered with an error (${reply.status}).`);
  return reply;
}
const ask = async (path, body) => (await call(path, body)).json();

function failed(error) {
  const retry = button("Try again", () => last ? send(last) : resume(), "primary");
  if (error.message === "unreachable") {
    show("Cannot reach JobHunter", section("bad", "Cannot reach JobHunter", el("p", {}, "Open it once in this browser. If you see a certificate warning, continue past it. Then try again."),
      el("p", {}, link("/", "Open JobHunter")), retry));
  } else if (error.message === "disconnected") {
    show("Not connected", section("bad", "This copy is no longer connected", el("p", {}, "A newer copy was downloaded, or the extension was turned off."), el("p", {}, link("/extension", "Get a new copy"))));
  } else {
    show("Problem", section("bad", "That did not work", el("p", {}, error instanceof Problem ? error.message : "Something unexpected went wrong."), retry));
  }
}

function welcome() {
  show("", section("", "Tailor your application", el("ol", {}, el("li", {}, "Open a job on Indeed, LinkedIn or any other site, so that its full description shows."),
    el("li", {}, "Click the JobHunter icon in the toolbar, or press Alt+J.")), el("p", {className: "muted"}, "It reads only the page you click it on. It never applies for you.")));
}

function waiting(words) {
  show(words, section("", "", el("p", {className: "busy"}, words), el("p", {className: "muted"}, "This usually takes a minute or two. You can keep browsing.")));
}

async function save(app, which) {
  const reply = await call(`/application/${app.id}/${which}.pdf`);
  const name = decodeURIComponent((reply.headers.get("Content-Disposition") || "").split("''")[1] || `${which}.pdf`);
  const url = URL.createObjectURL(await reply.blob());
  el("a", {href: url, download: name}).click();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

const act = (app, action) => async () => follow(await ask(`/application/${app.id}/${action}`, {}), ++turn);

function result(app) {
  const heading = app.read && el("div", {}, el("h1", {}, app.title), el("p", {className: "muted"}, [app.company, app.place, app.pay].filter(Boolean).join(" · ")));
  const problem = app.problem && section("bad", "", el("p", {}, app.problem));
  const again = last && button("Read this page again", () => send(last, true));
  const before = app.applied_before && app.stage !== "applied" && section("warn", "", el("p", {}, "You already applied to this opening through another ad."));

  if (app.stage === "not_remote") {
    return show("This job may not be remote", heading, problem, section("warn", "Stopped: this job may not be remote", el("p", {}, app.note),
      el("div", {className: "row"}, button("Skip this job", act(app, "skip"), "primary"), button("Tailor it anyway", act(app, "tailor")))));
  }
  if (app.stage === "error" || app.stage === "draft") {
    return show("Not tailored", heading, problem, section(app.note ? "bad" : "", "Not tailored yet", app.note && el("p", {}, app.note),
      el("div", {className: "row"}, button(app.read ? "Tailor with AI" : "Try again", act(app, "tailor"), "primary"), again)));
  }
  const files = el("div", {className: "row"}, button("Resume (PDF)", () => save(app, "resume"), "primary"), button("Cover letter (PDF)", () => save(app, "cover"), "primary"),
    button("Copy letter", async (b) => { await navigator.clipboard.writeText(app.letter); b.textContent = "Copied"; status.textContent = "Letter copied"; }));
  if (app.stage === "applied") {
    return show("You applied to this job", heading, problem, section("good", "You applied to this job", el("p", {}, link(`/job/${app.job}`, "Record what happens next")), files));
  }
  show("Your application is ready", heading, problem, before,
    app.employer.length > 0 && section("", "What this employer asks for", list(app.employer)),
    app.matches.length > 0 && section("", "How you match", list(app.matches)),
    app.gaps.length > 0 && section("warn", "Gaps to prepare for", list(app.gaps)),
    app.warnings.length > 0 && section("warn", "Check before you send", list(app.warnings)),
    app.changes.length > 0 && section("", "Reworded resume bullets", el("ul", {}, ...app.changes.map((c) => el("li", {}, c.to, el("br"), el("span", {className: "old"}, `Was: ${c.from}`))))),
    section("", "Resume summary", el("p", {}, app.summary)),
    section("", "Cover letter", el("p", {className: "letter"}, app.letter)),
    section("", "Use it", files, el("p", {}, link(`/job/${app.job}`, "Change the wording in JobHunter")), el("p", {className: "muted"}, "Apply on the site yourself, then record it:"),
      el("div", {className: "row"}, button("I applied", act(app, "applied")), again)));
}

async function follow(app, mine) {
  const started = Date.now();
  let misses = 0;
  while (mine === turn) {
    if (app.stage === "skipped") {
      await chrome.storage.session.remove("app");
      return show("Skipped", section("good", "Skipped", el("p", {}, "Open another job and click the JobHunter icon.")));
    }
    if (!app.stage) throw new Problem(app.problem);
    await chrome.storage.session.set({app: app.id});
    if (app.stage !== "reading" && app.stage !== "writing") return result(app);
    waiting(Date.now() - started > 300000 ? "This is taking longer than usual. The worker on your server may be stopped" : app.stage === "reading" ? "Reading the job" : `Writing for ${app.company}`);
    await new Promise((done) => setTimeout(done, 2500));
    if (mine !== turn) return;
    try {
      app = await ask(`/application/${app.id}`);
      misses = 0;
    } catch (error) {
      if (error.message !== "unreachable" || ++misses > 4) throw error;  // a short network drop is not a failure
    }
  }
}

async function send(page, again = false) {
  const mine = ++turn;
  last = page;
  if (page.unreadable) return show("This page cannot be read", section("bad", "This page cannot be read", el("p", {}, "The browser does not let extensions read this page. Open the job on its own site and click the icon again.")));
  waiting("Sending the job to JobHunter");
  try {
    await follow(await ask("/page", {text: page.text, url: page.url, again}), mine);
  } catch (error) {
    if (mine === turn) failed(error);
  }
}

async function resume() {
  const {app} = await chrome.storage.session.get("app");
  if (!app) return welcome();
  const mine = ++turn;
  try {
    await follow(await ask(`/application/${app}`), mine);
  } catch (error) {
    if (mine === turn) failed(error);
  }
}

async function take(page) {
  await chrome.storage.session.remove("page");
  await send(page);
}

chrome.storage.session.onChanged.addListener((changes) => { if (changes.page?.newValue) take(changes.page.newValue); });
const {page} = await chrome.storage.session.get("page");
if (page) take(page); else resume();
