import assert from "node:assert/strict";
import { test } from "node:test";

// India, where the UTC day lags the local one until 5:30 in the morning.
process.env.TZ = "Asia/Kolkata";

const { localDate } = await import("../../src/lib/dates.js");
const { MAX_RECEIPT_BYTES, fitWithin, needsConversion, prepareReceipt } =
  await import("../../src/lib/receipt.js");
const { parseUpiReceipt } = await import("../../src/lib/upiScan.js");

const file = (type, size) => ({ type, size, name: "r" });

test("the default date is the local day, not the UTC one", () => {
  assert.equal(localDate(new Date("2026-12-22T02:00:00+05:30")), "2026-12-22");
  assert.equal(localDate(new Date("2027-01-01T00:10:00+05:30")), "2027-01-01");
});

test("small JPG, PNG and PDF receipts are uploaded untouched", async () => {
  for (const type of ["image/jpeg", "image/png", "application/pdf"]) {
    const original = file(type, 1000);
    assert.equal(await prepareReceipt(original), original);
  }
});

test("other image formats and large photos are converted", () => {
  assert.equal(needsConversion(file("image/webp", 1000)), true);
  assert.equal(needsConversion(file("image/jpeg", 3 * 1024 * 1024)), true);
  assert.deepEqual(fitWithin(5200, 2600), { width: 2600, height: 1300 });
  assert.deepEqual(fitWithin(800, 600), { width: 800, height: 600 });
});

test("receipts the API would refuse are rejected with a reason", async () => {
  await assert.rejects(
    prepareReceipt(file("application/pdf", MAX_RECEIPT_BYTES + 1)),
    /under 4 MB/,
  );
  await assert.rejects(prepareReceipt(file("text/plain", 10)), /photos or PDF/);
});

test("a UPI receipt is read into an expense", () => {
  const entry = parseUpiReceipt(
    "Payment Successful\n₹1,250\n2 September 2026\nTo: TEST PAYEE\nUPI reference ID: 123456789012",
    [{ id: "c-1", name: "Labour", type: "expense" }],
  );
  assert.equal(entry.entry_type, "expense");
  assert.equal(entry.amount, 1250);
  assert.equal(entry.entry_date, "2026-09-02");
  assert.equal(entry.paid_to, "TEST PAYEE");
});
