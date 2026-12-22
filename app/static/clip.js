// Fills in the form with the page that the "Send to JobHunter" bookmark puts after the # of the address. That part never reaches a server log.
// It only fills in. Starting is always the owner's click, because any site can open this address.
const sent = new URLSearchParams(location.hash.slice(1));
if (sent.get("t")) {
  const link = sent.get("u") || "";
  document.getElementById("text").value = sent.get("t");
  document.getElementById("url").value = /^https?:/.test(link) ? link : "";
  document.getElementById("setup").hidden = true;
  document.getElementById("got").hidden = false;
  history.replaceState(null, "", location.pathname);
  document.querySelector("form[action='/paste'] button").focus();
}
