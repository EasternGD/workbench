// Runs before anything is shown. A link of the workbench clicked while page.js is still on its way is
// remembered, not followed; page.js opens it once the page is ready.
"use strict";
// Links that open where they are: ours without a target, and those written in a reply
const inPlace = link => !link.target || link.matches("#log article a[rel='noopener noreferrer']");
let clicked = null;
function hold(event) {
  const link = event.target.closest("a[href]");
  if (!(link instanceof HTMLAnchorElement) || link.download || link.origin !== location.origin || !inPlace(link)) return;
  if (event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  clicked = link;
}
addEventListener("click", hold);
