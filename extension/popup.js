import { EDITION, SAYS, canSave, connect, dayName, onList, refresh, remove, save, undoRemove, undoSave } from "./edition.js";

const $ = (id) => document.getElementById(id);
const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
const fine = canSave(tab?.url);
let undo = null, touched = false;             // touched: a button was used, so a late list must not change the popup

function say(state, text = SAYS[state] ?? "") {
  $("note").textContent = text;
  $("note").className = ["saved", "waiting", "restored"].includes(state) ? "good"
    : ["undone", "removed", "gone", "unconnected"].includes(state) ? "" : "bad";
}
const saidDay = (state, day) => say(state, `Saved for ${dayName(day)}`);

/** Show one of the two buttons, or neither, and Undo when there is something to undo. */
function offer(button, undoing = null) {
  for (const id of ["save", "remove"]) $(id).hidden = id !== button;
  undo = undoing;
  $("undo").hidden = !undo;
  (button ? $(button) : undo ? $("undo") : $("list")).focus({ focusVisible: Boolean(button) });
}

function askForKey(state) {
  $("article").hidden = true;
  $("undo").hidden = true;
  $("setup").hidden = false;
  if (state !== "unconnected") say(state);
  $("key").focus();
}

async function showArticle() {
  $("setup").hidden = true;
  $("article").hidden = false;
  $("title").textContent = tab?.title || "This page";
  $("site").textContent = fine ? new URL(tab.url).hostname.replace(/^www\./, "") : "";
  if (!fine) {
    say("invalid");
    return offer(null);
  }
  const there = await onList(tab.url);
  if (touched) return;
  if (there) saidDay("waiting", there.day);
  else say();
  offer(there ? "remove" : "save");
}

/** Do one thing at a time, and ask for the key again if it isn't accepted. */
async function act(button, does, then) {
  touched = true;
  $(button).disabled = true;
  if (button !== "remove") say();
  const answer = await does();
  $(button).disabled = false;
  if (["unconnected", "refused"].includes(answer.state)) return askForKey(answer.state);
  then(answer);
}

$("connect").href = `${EDITION}/connect`;
$("read").href = `${EDITION}/`;
$("list").href = `${EDITION}/saved`;

$("save").onclick = () => act("save", () => save(tab.url, tab.title), ({ state, id, day }) => {
  if (state === "waiting" && day) {
    saidDay(state, day);
    return offer("remove");
  }
  if (state === "saved" && day) saidDay(state, day);
  else say(state);
  if (state === "saved") offer(null, () => undoSave(tab.url, id));
  else offer(state === "invalid" ? null : "save");
});

$("remove").onclick = () => act("remove", () => remove(tab.url), ({ state }) => {
  say(state);
  if (state === "removed") offer(null, () => undoRemove(tab.url));
  else offer(state === "gone" ? "save" : "remove");
});

$("undo").onclick = () => act("undo", undo, ({ state, day }) => {
  if (state === "restored") {
    saidDay(state, day);
    return offer("remove");
  }
  say(state);
  if (state === "undone") offer("save");
  else if (state === "taken") offer(null);
  else $("undo").focus();
});

$("setup").onsubmit = async (event) => {
  event.preventDefault();
  const { state } = await connect($("key").value.trim());
  if (state !== "connected") return askForKey(state);
  $("key").value = "";
  touched = false;
  await showArticle();
};

if ((await chrome.storage.local.get("key")).key) {
  const before = JSON.stringify(await onList(tab?.url));
  await showArticle();
  const state = await refresh(true);
  if (state === "refused" && !touched) askForKey(state);
  else if (!touched && JSON.stringify(await onList(tab?.url)) !== before) await showArticle();
} else askForKey("unconnected");
