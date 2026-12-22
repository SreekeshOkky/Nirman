// "2026-12-22" for the user's own calendar day. toISOString() would give the
// UTC day, which in India is still yesterday until 5:30 in the morning.
export function localDate(date = new Date()) {
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}
