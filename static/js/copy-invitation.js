// The read-only address remains selectable even without clipboard permission.
const link = document.getElementById("invite-link");
const button = document.getElementById("copy-invitation");
if (button && link && navigator.clipboard) {
  button.hidden = false;
  button.addEventListener("click", async () => {
    const feedback = document.getElementById("copy-result");
    try {
      await navigator.clipboard.writeText(link.value);
      feedback.textContent = button.dataset.copied;
    } catch {
      link.focus();
      link.select();
      feedback.textContent = button.dataset.manual;
    }
  });
}
