// Read-only fields remain selectable even without clipboard permission.
for (const button of document.querySelectorAll("[data-copy-target]")) {
  const target = document.getElementById(button.dataset.copyTarget);
  if (!target) {
    continue;
  }
  button.hidden = false;
  button.addEventListener("click", async () => {
    const feedback = button.dataset.copyResult ? document.getElementById(button.dataset.copyResult) : null;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try {
        await navigator.clipboard.writeText(target.value);
        if (feedback) {
          feedback.textContent = button.dataset.copied || "";
        }
        return;
      } catch {
        // Fall back to selecting the field for manual copy.
      }
    }
    target.focus();
    target.select();
    if (feedback) {
      feedback.textContent = button.dataset.manual || "";
    }
  });
}
