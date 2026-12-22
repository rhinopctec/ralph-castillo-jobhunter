// Runs only when the owner clicks the icon or presses its shortcut. It reads the page in front of them once, and hands it to the panel.
// It has no standing access to any job site: the browser grants the open tab for that click.
function readPage() {
  const picked = String(getSelection()).trim();
  return {text: (picked.length > 300 ? picked : document.body.innerText).slice(0, 100000), url: location.href};
}

chrome.action.onClicked.addListener(async (tab) => {
  chrome.sidePanel.open({windowId: tab.windowId});  // must come first: it is allowed only straight after the click
  let page;
  try {
    const [found] = await chrome.scripting.executeScript({target: {tabId: tab.id}, func: readPage});
    page = found.result;
  } catch {
    page = {unreadable: true};
  }
  await chrome.storage.session.set({page: {...page, at: Date.now()}});  // kept in memory only
});
