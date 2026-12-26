import { EDITION, SAYS, canSave, connect, save, undo } from "./edition.js";

const $ = (id) => document.getElementById(id);
const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
let saved = null;

function say(state) {
  $("note").textContent = SAYS[state] ?? "";
  $("note").className = ["saved", "waiting"].includes(state) ? "good" : ["undone", "unconnected"].includes(state) ? "" : "bad";
}

function askForKey(state) {
  $("article").hidden = true;
  $("setup").hidden = false;
  if (state !== "unconnected") say(state);
  $("key").focus();
}

function showArticle() {
  $("setup").hidden = true;
  $("article").hidden = false;
  const fine = canSave(tab?.url);
  $("title").textContent = tab?.title || "This page";
  $("site").textContent = fine ? new URL(tab.url).hostname.replace(/^www\./, "") : "";
  $("save").hidden = !fine;
  if (fine) $("save").focus();
  else say("invalid");
}

$("connect").href = `${EDITION}/connect`;
$("read").href = `${EDITION}/`;

$("save").onclick = async () => {
  $("save").disabled = true;
  say();
  const answer = await save(tab.url);
  $("save").disabled = false;
  if (["unconnected", "refused"].includes(answer.state)) return askForKey(answer.state);
  say(answer.state);
  $("save").hidden = ["saved", "waiting", "invalid"].includes(answer.state);
  saved = answer.id;
  $("undo").hidden = !saved;
  if ($("save").hidden) (saved ? $("undo") : $("read")).focus({ focusVisible: false });
  else $("save").focus();
};

$("undo").onclick = async () => {
  $("undo").disabled = true;
  const { state } = await undo(saved);
  $("undo").disabled = false;
  say(state);
  $("undo").hidden = ["undone", "taken"].includes(state);
  if (state === "undone") {
    $("save").hidden = false;
    $("save").focus();
  }
};

$("setup").onsubmit = async (event) => {
  event.preventDefault();
  const { state } = await connect($("key").value.trim());
  if (state !== "connected") return askForKey(state);
  $("key").value = "";
  say();
  showArticle();
};

(await chrome.storage.local.get("key")).key ? showArticle() : askForKey("unconnected");
