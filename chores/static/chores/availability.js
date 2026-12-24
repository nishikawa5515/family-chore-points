// Refresh the list when the first waiting chore becomes available.
const waiting = Array.from(document.querySelectorAll(".next-time time"), (time) => Date.parse(time.dateTime));
if (waiting.length) {
  const delay = Math.max(1000, Math.min(...waiting) - Date.now() + 1000);
  window.setTimeout(() => window.location.reload(), Math.min(delay, 86400000));
}
