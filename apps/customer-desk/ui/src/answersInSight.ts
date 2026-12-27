// What a button answers may stand at the top of a long page. When it comes right after a press and out of sight, the
// page goes to it.
const SOON_MS = 6000;
let pressed = 0;

function toIt(answer: Element): void {
  const { top, bottom } = answer.getBoundingClientRect();
  if (bottom <= top || (top >= 60 && bottom <= window.innerHeight)) return; // not shown at all, or seen already
  const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  answer.scrollIntoView({ block: "center", behavior: still ? "auto" : "smooth" });
}

export function keepAnswersInSight(): void {
  document.addEventListener("click", () => (pressed = Date.now()), true);
  new MutationObserver((changes) => {
    if (Date.now() - pressed > SOON_MS) return;
    for (const { addedNodes } of changes) {
      for (const node of addedNodes) {
        if (!(node instanceof Element)) continue;
        const answer = node.matches('[role="alert"]') ? node : node.querySelector('[role="alert"]');
        if (answer?.closest("main") != null) toIt(answer);
      }
    }
  }).observe(document.body, { childList: true, subtree: true });
}
