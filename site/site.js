"use strict";
// The page works without this: then it shows the explanation of one number, and no copy button.

const numbers = document.querySelectorAll("[data-why]");
for (const number of numbers) {
  number.addEventListener("click", () => {
    for (const other of numbers) {
      const chosen = other === number;
      other.setAttribute("aria-pressed", String(chosen));
      document.getElementById(`why-${other.dataset.why}`).hidden = !chosen;
    }
  });
}

const copy = document.getElementById("copy");
if (navigator.clipboard) {
  copy.hidden = false;
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(document.getElementById("commands").textContent);
      copy.textContent = "Copied";
    } catch {
      copy.textContent = "Couldn't copy";
    }
    setTimeout(() => { copy.textContent = "Copy"; }, 1800);
  });
}
